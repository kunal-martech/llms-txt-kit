"""Local fake site used by the offline tests (127.0.0.1, random port)."""
from __future__ import annotations

import gzip
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = ("<!doctype html><html><head><title>%(title)s</title>%(meta)s</head>"
        "<body><h1>%(h1)s</h1><p>text</p></body></html>")


def page(title, desc=None, h1=None, extra_meta=""):
    meta = extra_meta
    if desc:
        meta += '<meta name="description" content="%s">' % desc
    return (PAGE % {"title": title, "meta": meta, "h1": h1 or title}).encode()


class FakeSite:
    def __init__(self, robots="normal", home_meta=True, robots_text=None):
        self.robots_text = robots_text
        self.home_meta = home_meta
        self.robots_mode = robots
        self.inflight = 0
        self.max_inflight = 0
        self.hits = []
        self._lock = threading.Lock()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._serve(True)

            def do_HEAD(self):
                self._serve(False)

            def _send(self, code, body=b"", ctype="text/html; charset=utf-8", headers=None, send_body=True):
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    for k, v in (headers or {}).items():
                        self.send_header(k, v)
                    self.end_headers()
                    if send_body:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _serve(self, send_body):
                path = self.path.split("?", 1)[0]
                base = "http://%s" % self.headers["Host"]
                with site._lock:
                    site.hits.append((self.command, self.path))
                s = send_body
                if path == "/robots.txt":
                    if site.robots_mode == "404":
                        return self._send(404, b"nf", send_body=s)
                    if site.robots_mode == "500":
                        return self._send(500, b"err", send_body=s)
                    txt = site.robots_text or "User-agent: *\nDisallow: /private/\n"
                    return self._send(200, txt.encode(), "text/plain", send_body=s)
                if path == "/sitemap.xml":
                    xml = ('<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                           "<sitemap><loc>%s/sitemap-1.xml</loc></sitemap>"
                           "<sitemap><loc>%s/sitemap-2.xml</loc></sitemap>"
                           "<sitemap><loc>http://other.example/sitemap.xml</loc></sitemap></sitemapindex>" % (base, base))
                    return self._send(200, xml.encode(), "application/xml", send_body=s)
                if path == "/sitemap-1.xml":
                    locs = ["/", "/about", "/blog/post-1", "/private/secret", "/missing", "/noindex",
                            "/redirect", "/huge", "/file.pdf", "/bare", "/about/"]
                    return self._send(200, self._urlset(base, locs), "application/xml", send_body=s)
                if path == "/sitemap-2.xml":
                    xml = self._urlset(base, ["/blog/post-2", "/services/web-design", "/blog/post-3"],
                                       extra=["http://other.example/x"])
                    return self._send(200, xml, "application/xml", send_body=s)
                if path == "/wild-sitemap.xml":
                    return self._send(200, self._urlset(base, ["/p/ok", "/p/file.pdf", "/p/file.pdfx",
                                                                "/p/secret-x"]), "application/xml", send_body=s)
                if path == "/utf16.xml":
                    xml = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE urlset [<!ENTITY a "aaaa">]>'
                           '<urlset><url><loc>&a;</loc></url></urlset>')
                    return self._send(200, xml.encode("utf-16"), "application/xml", send_body=s)
                if path == "/utf16-undeclared.xml":
                    xml = '<!DOCTYPE urlset [<!ENTITY a "aaaa">]><urlset></urlset>'
                    return self._send(200, xml.encode("utf-16-le"), "application/xml", send_body=s)
                if path.startswith("/p/"):
                    return self._send(200, page("Page " + path[3:].replace(".", " "), "Wild page."), send_body=s)
                if path.startswith("/evil"):
                    return self._send(200, page("Evil Page\n\n## Injected\n[x](http://e/)",
                                                "Desc\n\n# Heading\n- [y](http://e/)"), send_body=s)
                if path == "/latin":
                    b = "<html><head><title>Caf\u00e9 menu</title></head><body><h1>x</h1></body></html>".encode("iso-8859-1")
                    return self._send(200, b, "text/html", send_body=s)
                if path == "/koi":
                    b = ('<html><head><meta charset="koi8-r"><title>\u041f\u0440\u0438\u0432\u0435\u0442</title>'
                         '</head><body></body></html>').encode("koi8-r")
                    return self._send(200, b, "text/html", send_body=s)
                if path == "/sitemap.xml.gz":
                    return self._send(200, gzip.compress(self._urlset(base, ["/", "/about"])),
                                      "application/gzip", send_body=s)
                if path == "/evil-doctype.xml":
                    xml = '<?xml version="1.0"?><!DOCTYPE urlset [<!ENTITY a "aaaa">]><urlset><url><loc>&a;</loc></url></urlset>'
                    return self._send(200, xml.encode(), "application/xml", send_body=s)
                if path == "/evil-entity.xml":
                    xml = '<?xml version="1.0"?>\n<!ENTITY x "y"><urlset></urlset>'
                    return self._send(200, xml.encode(), "application/xml", send_body=s)
                if path == "/" and not site.home_meta:
                    return self._send(200, page("Plain Home"), send_body=s)
                if path == "/":
                    return self._send(200, page(
                        "Fake Site | Tests made easy", "A fake site for tests.",
                        extra_meta='<meta property="og:site_name" content="Fake Site">'), send_body=s)
                if path == "/about" or path == "/about/":
                    return self._send(200, page("About Us | Fake Site", "Who we are and what we do."), send_body=s)
                if path.startswith("/blog/post-"):
                    n = path.rsplit("-", 1)[1]
                    return self._send(200, page("Post %s" % n, "Description of post %s." % n), send_body=s)
                if path == "/services/web-design":
                    return self._send(200, page("Web Design", "We design web pages."), send_body=s)
                if path == "/bare":
                    return self._send(200, b"<html><head></head><body><h1>Bare Page</h1></body></html>", send_body=s)
                if path == "/spa/app":
                    return self._send(200, b'<html><head></head><body><div id="root"></div>'
                                           b'<script>/* app builds the page */</script></body></html>', send_body=s)
                if path == "/private/secret":
                    return self._send(200, page("Secret", "hidden"), send_body=s)
                if path == "/noindex":
                    return self._send(200, page("Hidden", "x", extra_meta='<meta name="robots" content="noindex, follow">'), send_body=s)
                if path == "/redirect":
                    return self._send(302, b"", headers={"Location": "/about"}, send_body=s)
                if path == "/loop":
                    return self._send(302, b"", headers={"Location": "/loop"}, send_body=s)
                if path == "/to-private":
                    return self._send(302, b"", headers={"Location": "http://169.254.169.254/latest/"}, send_body=s)
                if path == "/to-localhost":
                    return self._send(302, b"", headers={"Location": "http://localhost:1/x"}, send_body=s)
                if path == "/huge":
                    body = page("Huge Page", "A very large page.") + b"x" * 1_000_000
                    return self._send(200, body, send_body=s)
                if path == "/file.pdf":
                    return self._send(200, b"%PDF-1.4 fake", "application/pdf", send_body=s)
                if path == "/slow":
                    time.sleep(2.0)
                    return self._send(200, b"late", "text/plain", send_body=s)
                if path == "/gz":
                    return self._send(200, gzip.compress(b"hello " * 100), "text/plain",
                                      headers={"Content-Encoding": "gzip"}, send_body=s)
                if path == "/bomb":
                    return self._send(200, gzip.compress(b"\0" * 5_000_000), "text/plain",
                                      headers={"Content-Encoding": "gzip"}, send_body=s)
                if path == "/inflight":
                    with site._lock:
                        site.inflight += 1
                        site.max_inflight = max(site.max_inflight, site.inflight)
                    time.sleep(0.15)
                    with site._lock:
                        site.inflight -= 1
                    return self._send(200, page("Item %s" % self.path.split("=")[-1], "Item page."), send_body=s)
                if path == "/nohead":
                    if self.command == "HEAD":
                        return self._send(405, b"", send_body=False)
                    return self._send(200, b"# doc", "text/markdown")
                if path == "/doc.md":
                    return self._send(200, b"# doc", "text/markdown", send_body=s)
                return self._send(404, b"not found", "text/plain", send_body=s)

            @staticmethod
            def _urlset(base, locs, extra=()):
                items = "".join("<url><loc>%s%s</loc></url>" % (base, p) for p in locs)
                items += "".join("<url><loc>%s</loc></url>" % u for u in extra)
                return ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">%s</urlset>'
                        % items).encode()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = "http://127.0.0.1:%d" % self.port
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
