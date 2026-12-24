from __future__ import annotations

import threading
import unittest

from unittest import mock

from llms_txt_kit.generator import (GeneratorError, _clean_site_title, _section_name, _trim, generate, generate_full,
                                    parse_section_map)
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


class SectionNameTests(unittest.TestCase):
    def test_locale_and_noise_segments_skipped(self):
        cases = {
            "/en/about": "Main pages", "/en/": "Main pages", "/en-us/blog/post": "Blog",
            "/pt_BR/docs/x": "Docs", "/www/blog/x": "Blog", "/index/blog/x": "Blog",
            "/page/2/blog/x": "Blog", "/blog/page/2": "Blog", "/blog/index.html": "Blog",
            "/en/case-studies/acme": "Case studies", "/fr/services/web": "Services",
        }
        for path, want in cases.items():
            self.assertEqual(_section_name(path), want, path)

    def test_slugs_become_readable_titles(self):
        self.assertEqual(_section_name("/case-studies/a"), "Case studies")
        self.assertEqual(_section_name("/how_to-guides/a"), "How to guides")

    def test_section_map_override(self):
        m = parse_section_map(["blog=Articles", "/en/docs/=Documentation"])
        self.assertEqual(_section_name("/blog/post", m), "Articles")
        self.assertEqual(_section_name("/Blog/2024/post", m), "Articles")
        self.assertEqual(_section_name("/en/docs/api/x", m), "Documentation")
        self.assertEqual(_section_name("/blogging/x", m), "Blogging")  # prefix is per path segment
        self.assertEqual(_section_name("/services/x", m), "Services")

    def test_section_map_rejects_bad_input(self):
        for bad in ("blog", "=Name", "blog=", "  =  "):
            with self.assertRaises(GeneratorError):
                parse_section_map([bad])

    def test_generate_uses_section_map_and_locale_skip(self):
        with FakeSite() as site:
            text = generate(urls=[site.base + "/blog/post-1", site.base + "/services/web-design"],
                            fetcher=fetcher(), site_name="S", summary="Sum", section_map={"/blog": "Articles"})
        self.assertIn("## Articles", text)
        self.assertIn("## Services", text)
        self.assertNotIn("## Blog", text)


class JsPageTests(unittest.TestCase):
    def test_page_without_title_or_description_gets_todo(self):
        with FakeSite() as site:
            r = generate_full(urls=[site.base + "/about", site.base + "/spa/app", site.base + "/bare"],
                              fetcher=fetcher(), site_name="S", summary="Sum")
        lines = {l for l in r.text.splitlines() if l.startswith("- ")}
        spa = [l for l in lines if "/spa/app" in l]
        self.assertEqual(len(spa), 1)
        self.assertTrue(spa[0].endswith(": TODO: add description"), spa[0])
        self.assertTrue(any("/bare" in l and l.endswith("TODO: add description") for l in lines))
        self.assertFalse(any("/about" in l and "TODO" in l for l in lines))
        self.assertCountEqual(r.todo_urls, [site.base + "/spa/app", site.base + "/bare"])
        review = "\n".join(r.review)
        self.assertIn("2 page(s) have no meta description", review)
        self.assertIn("  " + site.base + "/spa/app", review)
        self.assertIn("1 page(s) have no title", review)  # /spa/app has no title at all
        # the validator flags the placeholder (W117) and the draft has no errors
        rep = validate_text(r.text)
        self.assertEqual(rep.errors(), [])
        self.assertEqual(len([f for f in rep.findings if f.rule == "W117"]), 2)


class DnsTimeoutTests(unittest.TestCase):
    def test_hung_lookup_times_out_and_url_is_skipped(self):
        release = threading.Event()

        def hang(*a, **k):
            release.wait(5)
            return []

        f = SafeFetcher(timeout=0.3, delay=0)
        try:
            with mock.patch("llms_txt_kit.net.socket.getaddrinfo", hang):
                with self.assertRaises(GeneratorError) as cm:
                    generate_full(urls=["http://slow.example/a"], fetcher=f)
                self.assertIn("DNS lookup timed out", str(cm.exception))
                t0 = __import__("time").monotonic()
                with self.assertRaises(Exception) as cm2:
                    f.fetch("http://slow.example/a")
                self.assertIn("DNS lookup timed out", str(cm2.exception))
                self.assertLess(__import__("time").monotonic() - t0, 2)
        finally:
            release.set()

    def test_only_the_slow_host_is_skipped(self):
        import socket as _s
        real = _s.getaddrinfo
        release = threading.Event()

        def fake(host, *a, **k):
            if host == "slow.example":
                release.wait(5)
            return real("127.0.0.1" if host == "slow.example" else host, *a, **k)

        with FakeSite() as site:
            f = SafeFetcher(timeout=0.4, delay=0, allow_private=True)
            try:
                with mock.patch("llms_txt_kit.net.socket.getaddrinfo", fake):
                    r = generate_full(urls=[site.base + "/about"], fetcher=f, site_name="S", summary="x")
                    with self.assertRaises(Exception) as cm:
                        f.fetch("http://slow.example/")
            finally:
                release.set()
        self.assertIn("[About Us", r.text)
        self.assertIn("DNS lookup timed out", str(cm.exception))

    def test_cli_timeout_flag_reaches_fetcher(self):
        from llms_txt_kit.cli import main as cli_main
        import contextlib, io
        release = threading.Event()
        with mock.patch("llms_txt_kit.net.socket.getaddrinfo", lambda *a, **k: release.wait(5)):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = cli_main(["generate", "--sitemap", "http://slow.example/sitemap.xml", "--timeout", "0.3"])
            release.set()
        self.assertEqual(code, 2)
        self.assertIn("DNS lookup timed out", err.getvalue())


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
