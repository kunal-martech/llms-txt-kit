from __future__ import annotations

import socket
import time
import unittest

from llms_txt_kit.net import (BlockedAddressError, FetchError, RobotsBlockedError,
                              RobotsRules, SafeFetcher, gunzip_capped, ip_is_blocked)

from .fake_site import FakeSite


class LoopbackOnly(SafeFetcher):
    """Allows 127.0.0.1 but applies the real private-address check to everything else."""

    def _resolve(self, host, port):
        if host == "127.0.0.1":
            return ["127.0.0.1"]
        return super()._resolve(host, port)


class SsrfTests(unittest.TestCase):
    def test_default_refuses_private_targets(self):
        f = SafeFetcher(respect_robots=False, delay=0)
        for url in ("http://127.0.0.1:9/", "http://10.1.2.3/", "http://169.254.169.254/latest/meta-data/",
                    "http://[::1]:9/", "http://localhost:9/", "http://0.0.0.0/",
                    "http://[::ffff:127.0.0.1]/", "http://192.168.0.1/", "http://100.64.0.1/"):
            with self.subTest(url=url):
                with self.assertRaises(BlockedAddressError):
                    f.fetch(url)

    def test_refuses_bad_urls(self):
        f = SafeFetcher(respect_robots=False, delay=0)
        for url in ("ftp://example.com/x", "file:///etc/passwd", "http://user:pw@example.com/",
                    "http://", "javascript:alert(1)"):
            with self.subTest(url=url):
                with self.assertRaises(FetchError):
                    f.fetch(url)

    def test_ip_is_blocked(self):
        for ip in ("127.0.0.1", "::1", "10.0.0.5", "172.16.0.1", "169.254.1.1", "224.0.0.1",
                   "0.0.0.0", "::ffff:10.0.0.1", "fe80::1", "fc00::1"):
            self.assertTrue(ip_is_blocked(ip), ip)
        for ip in ("192.0.0.8", "192.88.99.1", "fec0::1", "100.127.255.254"):
            self.assertTrue(ip_is_blocked(ip), ip)
        for ip in ("93.184.216.34", "8.8.8.8", "2606:4700:4700::1111"):
            self.assertFalse(ip_is_blocked(ip), ip)

    def test_redirect_to_private_is_blocked_on_every_hop(self):
        with FakeSite() as site:
            f = LoopbackOnly(respect_robots=False, delay=0)
            for path in ("/to-private", "/to-localhost"):
                with self.subTest(path=path):
                    with self.assertRaises(BlockedAddressError):
                        f.fetch(site.base + path)


class RobotsRulesTests(unittest.TestCase):
    def ok(self, text, path, **kw):
        return RobotsRules.parse(text).can_fetch("http://h" + path)

    def test_wildcards_and_end_anchor(self):
        t = "User-agent: *\nDisallow: /secret*\nDisallow: /*.pdf$\n"
        self.assertFalse(self.ok(t, "/secret-plans"))
        self.assertFalse(self.ok(t, "/a/b.pdf"))
        self.assertTrue(self.ok(t, "/a.pdfx"))
        self.assertTrue(self.ok(t, "/a.pdf/more"))
        self.assertTrue(self.ok(t, "/open"))

    def test_longest_match_and_allow_wins_ties(self):
        t = "User-agent: *\nDisallow: /\nAllow: /public\n"
        self.assertTrue(self.ok(t, "/public/a"))
        self.assertFalse(self.ok(t, "/other"))
        self.assertTrue(self.ok("User-agent: *\nDisallow: /x\nAllow: /x\n", "/x"))

    def test_empty_disallow_and_no_rules_allow(self):
        self.assertTrue(self.ok("User-agent: *\nDisallow:\n", "/anything"))
        self.assertTrue(self.ok("", "/a"))

    def test_agent_specific_group_overrides_star_and_groups_merge(self):
        t = ("User-agent: *\nDisallow: /\n\nUser-agent: LLMS-TXT-KIT\nDisallow: /a\n\n"
             "User-agent: llms-txt-kit\nDisallow: /b\n")
        self.assertTrue(self.ok(t, "/open"))
        self.assertFalse(self.ok(t, "/a/x"))
        self.assertFalse(self.ok(t, "/b"))
        multi = "User-agent: other\nUser-agent: llms-txt-kit\nDisallow: /m\n"
        self.assertFalse(self.ok(multi, "/m"))

    def test_percent_encoding_normalised_and_crawl_delay(self):
        self.assertFalse(self.ok("User-agent: *\nDisallow: /a b\n", "/a%20b"))
        self.assertFalse(self.ok("User-agent: *\nDisallow: /%7Euser\n", "/~user"))
        self.assertFalse(self.ok("User-agent: *\nDisallow: /q?x=1\n", "/q?x=1&y=2"))
        r = RobotsRules.parse("User-agent: *\nCrawl-delay: 3\n# c\nDisallow: /z # note\n")
        self.assertEqual(r.crawl_delay, 3.0)
        self.assertFalse(r.can_fetch("http://h/z"))


class FetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = FakeSite()
        cls.site.__enter__()
        cls.base = cls.site.base

    @classmethod
    def tearDownClass(cls):
        cls.site.__exit__()

    def fetcher(self, **kw):
        kw.setdefault("allow_private", True)
        kw.setdefault("delay", 0)
        return SafeFetcher(**kw)

    def test_basic_get_head_and_redirect(self):
        f = self.fetcher()
        r = f.fetch(self.base + "/about")
        self.assertEqual((r.status, r.content_type), (200, "text/html"))
        self.assertIn(b"About Us", r.body)
        h = f.fetch(self.base + "/about", "HEAD")
        self.assertEqual((h.status, h.body), (200, b""))
        red = f.fetch(self.base + "/redirect")
        self.assertTrue(red.final_url.endswith("/about"))
        self.assertEqual(f.fetch(self.base + "/nothing").status, 404)

    def test_redirect_loop_stops(self):
        with self.assertRaises(FetchError):
            self.fetcher(max_redirects=3).fetch(self.base + "/loop")

    def test_size_cap_truncates(self):
        r = self.fetcher(max_bytes=10_000).fetch(self.base + "/huge")
        self.assertTrue(r.truncated)
        self.assertEqual(len(r.body), 10_000)
        self.assertFalse(self.fetcher().fetch(self.base + "/about").truncated)

    def test_gzip_decoded_and_decompressed_size_capped(self):
        self.assertEqual(self.fetcher().fetch(self.base + "/gz").body, b"hello " * 100)
        r = self.fetcher(max_bytes=10_000).fetch(self.base + "/bomb")
        self.assertTrue(r.truncated)
        self.assertEqual(len(r.body), 10_000)
        data, trunc = gunzip_capped(__import__("gzip").compress(b"a" * 5000), 100)
        self.assertEqual((len(data), trunc), (100, True))

    def test_timeout(self):
        t0 = time.monotonic()
        with self.assertRaises(FetchError) as cm:
            self.fetcher(timeout=0.4).fetch(self.base + "/slow")
        self.assertIn("timed out", str(cm.exception))
        self.assertLess(time.monotonic() - t0, 1.8)

    def test_connection_refused_is_fetch_error(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(FetchError):
            self.fetcher(timeout=2).fetch("http://127.0.0.1:%d/" % port)

    def test_robots_disallow_and_cache(self):
        f = self.fetcher()
        self.assertFalse(f.allowed_by_robots(self.base + "/private/secret"))
        self.assertTrue(f.allowed_by_robots(self.base + "/about"))
        with self.assertRaises(RobotsBlockedError):
            f.fetch(self.base + "/private/secret")
        n = [h for h in self.site.hits if h[1] == "/robots.txt"]
        f.allowed_by_robots(self.base + "/blog/post-1")
        self.assertEqual(len([h for h in self.site.hits if h[1] == "/robots.txt"]), len(n))
        # opting out of robots only exists as a constructor flag used for robots-free tests
        self.assertEqual(self.fetcher(respect_robots=False).fetch(self.base + "/private/secret").status, 200)

    def test_robots_404_allows_all_and_5xx_disallows_all(self):
        with FakeSite(robots="404") as s404:
            self.assertTrue(self.fetcher().allowed_by_robots(s404.base + "/private/secret"))
        with FakeSite(robots="500") as s500:
            f = self.fetcher()
            self.assertFalse(f.allowed_by_robots(s500.base + "/about"))
            with self.assertRaises(FetchError):
                f.fetch(s500.base + "/about")

    def test_unreadable_robots_has_distinct_error(self):
        from llms_txt_kit.net import RobotsUnreadableError
        with FakeSite(robots="500") as s500:
            f = self.fetcher()
            with self.assertRaises(RobotsUnreadableError) as cm:
                f.fetch(s500.base + "/about")
            self.assertNotIsInstance(cm.exception, RobotsBlockedError)
            self.assertIn("could not be read", str(cm.exception))
            self.assertIn("HTTP 500", str(cm.exception))
            self.assertNotIn("disallows", str(cm.exception))
            self.assertIn("HTTP 500", f.robots_unreadable_reason(s500.base + "/x"))

    def test_robots_fetch_error_and_certificate_hint(self):
        from llms_txt_kit.net import RobotsUnreadableError

        class Boom(SafeFetcher):
            def _fetch_plain(self, url):
                raise FetchError("could not connect: [SSL: CERTIFICATE_VERIFY_FAILED] bad")

        f = Boom(allow_private=True, delay=0)
        with self.assertRaises(RobotsUnreadableError) as cm:
            f.fetch("http://127.0.0.1:9/a")
        msg = str(cm.exception)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", msg)
        self.assertIn("Install Certificates.command", msg)
        self.assertFalse(f.allowed_by_robots("http://127.0.0.1:9/a"))

    def test_per_host_delay(self):
        f = self.fetcher(delay=0.25, respect_robots=False)
        t0 = time.monotonic()
        for _ in range(3):
            f.fetch(self.base + "/doc.md")
        self.assertGreaterEqual(time.monotonic() - t0, 0.45)

    def test_user_agent_is_plain(self):
        self.assertIn("llms-txt-kit", SafeFetcher().user_agent)
        self.assertNotIn("@", SafeFetcher().user_agent)


if __name__ == "__main__":
    unittest.main()
