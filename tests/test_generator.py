from __future__ import annotations

import threading
import unittest

from llms_txt_kit.generator import (GeneratorError, _clean_site_title, _section_name, _trim, generate, generate_full)
from llms_txt_kit.linkcheck import check_links
from llms_txt_kit.net import SafeFetcher
from llms_txt_kit.validator import validate_text

from .fake_site import FakeSite


def fetcher(**kw):
    kw.setdefault("allow_private", True)
    kw.setdefault("delay", 0)
    return SafeFetcher(**kw)


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = FakeSite()
        cls.site.__enter__()
        cls.base = cls.site.base
        cls.res = generate_full(sitemap_url=cls.base + "/sitemap.xml", fetcher=fetcher())

    @classmethod
    def tearDownClass(cls):
        cls.site.__exit__()

    def test_output_validates_with_zero_errors(self):
        rep = validate_text(self.res.text)
        self.assertEqual([f.rule for f in rep.errors()], [])

    def test_content_from_sitemap_index(self):
        t = self.res.text
        self.assertTrue(t.startswith("# Fake Site\n\n> A fake site for tests.\n"))
        self.assertIn("## Blog", t)
        self.assertIn("## Main pages", t)
        self.assertIn("## Services", t)
        self.assertIn("[About Us](%s/about): Who we are and what we do." % self.base, t)
        self.assertIn("[Post 1](%s/blog/post-1): Description of post 1." % self.base, t)
        # blog (3 pages) sorts before the smaller sections
        self.assertLess(t.index("## Blog"), t.index("## Services"))
        self.assertEqual(t.count("/about)"), 1)  # /about, /about/ and /redirect deduped

    def test_skips_and_review_checklist(self):
        t = self.res.text
        for bad in ("/private/secret", "/missing", "/noindex", "/file.pdf", "other.example"):
            self.assertNotIn(bad, t)
        review = "\n".join(self.res.review)
        self.assertIn("/private/secret - blocked by robots.txt", review)
        self.assertIn("/missing - HTTP 404", review)
        self.assertIn("/noindex - noindex", review)
        self.assertIn("/file.pdf - not HTML", review)
        self.assertIn("no meta description", review)
        self.assertIn("/bare", review)
        self.assertNotIn("Skipped", self.res.text)

    def test_huge_page_still_listed_from_its_head(self):
        self.assertIn("[Huge Page](%s/huge): A very large page." % self.base, self.res.text)

    def test_max_pages_cap(self):
        r = generate_full(sitemap_url=self.base + "/sitemap.xml", fetcher=fetcher(), max_pages=3)
        self.assertLessEqual(len(r.pages), 3)
        self.assertTrue(any("--max-pages" in x for x in r.review))

    def test_urls_mode_and_overrides(self):
        text = generate(urls=[self.base + "/about", self.base + "/blog/post-2", "http://other.example/z", "ftp://x/y"],
                        fetcher=fetcher(), site_name="Custom", summary="My summary.")
        self.assertTrue(text.startswith("# Custom\n\n> My summary.\n"))
        self.assertNotIn("other.example", text)
        self.assertEqual(validate_text(text).errors(), [])

    def test_placeholder_summary_when_homepage_missing_description(self):
        with FakeSite(home_meta=False) as site:
            text = generate(urls=[site.base + "/bare"], fetcher=fetcher())
        self.assertTrue(text.startswith("# Plain Home\n\n> TODO: one-sentence summary"))
        self.assertEqual(validate_text(text).errors(), [])

    def test_gz_sitemap(self):
        text = generate(sitemap_url=self.base + "/sitemap.xml.gz", fetcher=fetcher())
        self.assertIn("[About Us]", text)

    def test_doctype_and_entity_sitemaps_rejected(self):
        for p in ("/evil-doctype.xml", "/evil-entity.xml"):
            with self.subTest(p=p):
                with self.assertRaises(GeneratorError) as cm:
                    generate(sitemap_url=self.base + p, fetcher=fetcher())
                self.assertIn("DOCTYPE/ENTITY", str(cm.exception))

    def test_missing_sitemap_is_clean_error(self):
        with self.assertRaises(GeneratorError):
            generate(sitemap_url=self.base + "/nope.xml", fetcher=fetcher())

    def test_page_fetch_concurrency_is_at_most_two(self):
        with FakeSite() as site:
            urls = [site.base + "/inflight?n=%d" % i for i in range(8)]
            generate(urls=urls, fetcher=fetcher(), site_name="C")
            self.assertGreaterEqual(site.max_inflight, 1)
            self.assertLessEqual(site.max_inflight, 2)

    def test_utf16_entity_payload_rejected(self):
        for p in ("/utf16.xml", "/utf16-undeclared.xml"):
            with self.subTest(p=p):
                with self.assertRaises(GeneratorError) as cm:
                    generate(sitemap_url=self.base + p, fetcher=fetcher())
                self.assertIn("encoding", str(cm.exception))

    def test_wildcard_robots_skips_sitemap_urls(self):
        robots = "User-agent: *\nDisallow: /p/*.pdf$\nDisallow: /p/secret*\n"
        with FakeSite(robots_text=robots) as site:
            r = generate_full(sitemap_url=site.base + "/wild-sitemap.xml", fetcher=fetcher(), site_name="W")
            self.assertIn("/p/ok)", r.text)
            self.assertIn("/p/file.pdfx)", r.text)
            self.assertNotIn("/p/file.pdf)", r.text)
            self.assertNotIn("secret", r.text)
            self.assertNotIn("/p/file.pdf", [h[1] for h in site.hits])
            self.assertTrue(any("blocked by robots.txt" in x for x in r.review))

    def test_section_name_sanitised_and_injection_neutralised(self):
        evil = "/evil%0A%0A%23%23%20Injected%0A%0A-%20%5Bx%5D(https:%2F%2Fevil.example%2F)/page.html"
        name = _section_name(evil)
        self.assertRegex(name, r"^[\w -]+$")
        self.assertEqual(_section_name("/%0A%23%23/x"), "Other pages")
        with FakeSite() as site:
            text = generate(urls=[site.base + evil, site.base + "/evil-page"], fetcher=fetcher(), site_name="S",
                            summary="Sum")
            heads = [l for l in text.splitlines() if l.startswith("#")]
            self.assertEqual(sorted(heads), sorted(["# S", "## " + name, "## Main pages"]))
            self.assertEqual(len([h for h in heads if h.startswith("## ")]), 2)
            self.assertNotIn("\n## Injected", text)
            self.assertFalse([l for l in text.splitlines() if l.startswith(("# Heading", "## Injected"))])
            self.assertEqual(validate_text(text).errors(), [])
            self.assertEqual(len([l for l in text.splitlines() if l.startswith("- ")]), 2)

    def test_charset_sniffing(self):
        with FakeSite() as site:
            t = generate(urls=[site.base + "/latin", site.base + "/koi"], fetcher=fetcher(), site_name="C",
                         summary="s")
            self.assertIn("[Caf\u00e9 menu]", t)
            self.assertIn("[\u041f\u0440\u0438\u0432\u0435\u0442]", t)

    def test_site_title_cleaning(self):
        for title, want in (("Acme Widgets | Home", "Acme Widgets"), ("Home - Acme", "Acme"),
                            ("Buy Shoes Online - Acme Shoes", "Acme Shoes"), ("Acme", "Acme"),
                            ("Home", "Home")):
            self.assertEqual(_clean_site_title(title), want, title)

    def test_trim_on_word_boundary(self):
        s = "word " * 60
        out = _trim(s)
        self.assertLessEqual(len(out), 161)
        self.assertTrue(out.endswith("…"))
        self.assertNotIn("wor…", out)
        self.assertEqual(_trim("  a \n b  "), "a b")


class LinkcheckTests(unittest.TestCase):
    def test_findings(self):
        with FakeSite() as site:
            b = site.base
            text = ("# T\n\n> s\n\n## Docs\n\n"
                    "- [ok](%s/doc.md): fine\n- [gone](%s/missing): x\n- [moved](%s/redirect): x\n"
                    "- [html](%s/about): x\n- [nohead](%s/nohead): x\n- [priv](%s/private/secret): x\n"
                    "- [slow](%s/slow): x\n- [dup](%s/doc.md): x\n" % ((b,) * 8))
            rep = validate_text(text)
            checked, rest = check_links(rep.document, rep, fetcher(timeout=0.4))
            self.assertEqual((checked, rest), (7, 0))  # duplicate URL checked once
            by = {}
            for f in rep.findings:
                if f.rule.startswith("N"):
                    by.setdefault(f.rule, []).append(f)
            self.assertEqual(len(by["N201"]), 1)
            self.assertIn("404", by["N201"][0].message)
            self.assertEqual(by["N201"][0].severity, "error")
            self.assertEqual(len(by["N203"]), 1)
            self.assertEqual(len(by["N204"]), 1)
            self.assertEqual(len(by["N202"]), 1)  # slow endpoint times out
            self.assertEqual(len(by["N205"]), 2)  # /about and the redirect target
            self.assertFalse(any("nohead" in f.message for f in rep.findings))  # HEAD 405 -> GET ok

    def test_unreadable_robots_is_n202_with_reason(self):
        with FakeSite(robots="500") as site:
            rep = validate_text("# T\n\n> s\n\n## D\n\n- [a](%s/doc.md): n\n" % site.base)
            check_links(rep.document, rep, fetcher())
            n = [f for f in rep.findings if f.rule.startswith("N")]
            self.assertEqual([f.rule for f in n], ["N202"])
            self.assertIn("could not be read", n[0].message)

    def test_private_link_is_n202(self):
        text = "# T\n\n> s\n\n## D\n\n- [x](http://10.0.0.1/a): n\n"
        rep = validate_text(text)
        check_links(rep.document, rep, SafeFetcher(delay=0, respect_robots=False))
        self.assertEqual([f.rule for f in rep.findings if f.rule.startswith("N")], ["N202"])


if __name__ == "__main__":
    unittest.main()
