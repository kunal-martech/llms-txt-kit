"""Generate a draft llms.txt from a sitemap or a list of URLs.

Everything is fetched through SafeFetcher (robots.txt respected, private
addresses refused, size caps). The output always uses absolute URLs and
is checked with the validator before it is returned; the "review checklist"
(skipped pages, missing descriptions, trimmed sections) is returned separately
and never written into the file.
"""
from __future__ import annotations

import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .net import FetchError, FetchResult, RobotsBlockedError, RobotsUnreadableError, SafeFetcher, gunzip_capped

PAGE_CAP = 262_144          # bytes read per HTML page
SITEMAP_CAP = 2_000_000     # bytes (and decompressed bytes) per sitemap
MAX_SITEMAP_FILES = 50
MAX_SITEMAP_DEPTH = 2
MAX_SITEMAP_URLS = 50_000
NOTE_LIMIT = 160
TODO_DESCRIPTION = "TODO: add description"
PLACEHOLDER_SUMMARY = "TODO: one-sentence summary of what this site offers."


class GeneratorError(Exception):
    """Expected, user-facing generation failure."""


@dataclass
class GenResult:
    text: str
    review: List[str] = field(default_factory=list)
    site_name: str = ""
    pages: List[dict] = field(default_factory=list)        # included pages
    skipped: List[Tuple[str, str]] = field(default_factory=list)  # (url, reason)
    todo_urls: List[str] = field(default_factory=list)     # pages written with a TODO description


# ------------------------------------------------------------------ helpers
def _ws(s: Optional[str]) -> str:
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", html.unescape(s or ""))
    return re.sub(r"\s+", " ", s).strip()


def _trim(s: str, limit: int = NOTE_LIMIT) -> str:
    s = _ws(s)
    if len(s) <= limit:
        return s
    cut = s[:limit]
    if s[limit] != " ":
        sp = cut.rfind(" ")
        if sp > limit // 2:
            cut = cut[:sp]
    return cut.rstrip(" ,;:-.") + "\u2026"


def _site_key(host: str) -> str:
    host = (host or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _norm_key(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    path = p.path or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return "%s%s?%s" % (_site_key(p.netloc), path, p.query)


def _is_http(url: str) -> bool:
    try:
        p = urllib.parse.urlsplit(url)
        return p.scheme.lower() in ("http", "https") and bool(p.hostname) and p.username is None
    except ValueError:
        return False


def _md_text(s: str) -> str:
    """Make text safe inside [link text]."""
    return _ws(s).replace("[", "(").replace("]", ")").replace("\\", "")


def _md_url(u: str) -> str:
    u = urllib.parse.quote(u, safe="%:/?#[]@!$&'*+,;=~-._")
    return u


# ------------------------------------------------------------- HTML parsing
class _Done(Exception):
    pass


class _Head(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: Optional[str] = None
        self.meta: Dict[str, str] = {}
        self.robots = ""
        self.h1: Optional[str] = None
        self._in_title = False
        self._in_h1 = False
        self._buf: List[str] = []
        self._svg = 0
        self._head_done = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "svg":
            self._svg += 1
        elif tag == "title" and self.title is None and not self._svg and not self._head_done:
            self._in_title, self._buf = True, []
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            content = a.get("content", "")
            if key in ("robots", "googlebot"):
                self.robots += " " + content.lower()
            elif key and key not in self.meta:
                self.meta[key] = content
        elif tag == "h1" and self.h1 is None:
            self._in_h1, self._buf = True, []
        elif tag == "body":
            self._head_done = True

    def handle_endtag(self, tag):
        if tag == "svg" and self._svg:
            self._svg -= 1
        elif tag == "title" and self._in_title:
            self._in_title = False
            self.title = _ws("".join(self._buf))
        elif tag == "h1" and self._in_h1:
            self._in_h1 = False
            self.h1 = _ws("".join(self._buf))
            if self._head_done:
                raise _Done()
        elif tag == "head":
            self._head_done = True

    def handle_data(self, data):
        if self._in_title or self._in_h1:
            self._buf.append(data)


def _decode(res: FetchResult) -> str:
    m = re.search(r"charset=\s*[\"']?([\w.:-]+)", res.headers.get("content-type", ""), re.I)
    if not m:
        m = re.search(rb"<meta[^>]+charset\s*=\s*[\"']?([\w.:-]+)", res.body[:2048], re.I)
    names = [m.group(1).decode("ascii", "replace") if isinstance(m.group(1), bytes) else m.group(1)] if m else []
    for enc in names:
        try:
            return res.body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            pass
    try:
        return res.body.decode("utf-8")
    except UnicodeDecodeError:
        return res.body.decode("cp1252", "replace")


def parse_page(text: str) -> _Head:
    p = _Head()
    try:
        p.feed(text)
        p.close()
    except _Done:
        pass
    except Exception:  # malformed markup must never crash generation
        pass
    return p


# ------------------------------------------------------------------ sitemaps
def _xml_children(el, name):
    return [c for c in el if c.tag.rsplit("}", 1)[-1] == name]


def _parse_sitemap_bytes(data: bytes, source: str) -> Tuple[str, List[str]]:
    if (data[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff") or data[:2] in (b"\xff\xfe", b"\xfe\xff")
            or b"\x00" in data):
        raise GeneratorError("%s uses an unsupported sitemap encoding (UTF-16/32); save it as UTF-8" % source)
    m = re.match(rb"\s*<\?xml[^>]*?encoding\s*=\s*[\"']([^\"']+)[\"']", data[:300], re.I)
    if m and m.group(1).decode("ascii", "replace").lower() not in ("utf-8", "utf8", "us-ascii", "ascii"):
        raise GeneratorError("%s declares an unsupported sitemap encoding (%s); use UTF-8"
                             % (source, m.group(1).decode("ascii", "replace")))
    try:
        head = data.decode("utf-8").lower()
    except UnicodeDecodeError:
        raise GeneratorError("%s is not valid UTF-8" % source)
    if "<!doctype" in head or "<!entity" in head:
        raise GeneratorError("%s contains a DOCTYPE/ENTITY declaration; refusing to parse it "
                             "(entity-expansion protection)" % source)
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise GeneratorError("%s is not valid XML: %s" % (source, exc))
    kind = root.tag.rsplit("}", 1)[-1]
    if kind not in ("urlset", "sitemapindex"):
        raise GeneratorError("%s is not a sitemap (root element <%s>)" % (source, kind))
    child = "url" if kind == "urlset" else "sitemap"
    locs = []
    for node in _xml_children(root, child):
        for loc in _xml_children(node, "loc"):
            if loc.text and loc.text.strip():
                locs.append(html.unescape(loc.text.strip()))
    return kind, locs


def _fetch_sitemap_bytes(fetcher: SafeFetcher, url: str) -> bytes:
    try:
        res = fetcher.fetch(url, max_bytes=SITEMAP_CAP)
    except FetchError as exc:
        raise GeneratorError("could not fetch sitemap %s: %s" % (url, exc))
    if res.status >= 400:
        raise GeneratorError("sitemap %s returned HTTP %d" % (url, res.status))
    if res.truncated:
        raise GeneratorError("sitemap %s is larger than %d bytes; use a smaller sitemap or --urls"
                             % (url, SITEMAP_CAP))
    data = res.body
    if data[:2] == b"\x1f\x8b":
        try:
            data, trunc = gunzip_capped(data, SITEMAP_CAP)
        except FetchError as exc:
            raise GeneratorError("sitemap %s: %s" % (url, exc))
        if trunc:
            raise GeneratorError("sitemap %s expands to more than %d bytes" % (url, SITEMAP_CAP))
    return data


def collect_sitemap_urls(fetcher: SafeFetcher, sitemap_url: str, review: List[str]) -> List[str]:
    """Return page URLs from a sitemap or (nested, depth <= 2) sitemap index."""
    site = _site_key(urllib.parse.urlsplit(sitemap_url).netloc)
    urls: List[str] = []
    seen_maps = set()
    queue: List[Tuple[str, int]] = [(sitemap_url, 0)]
    fetched = 0
    while queue:
        url, depth = queue.pop(0)
        if url in seen_maps:
            continue
        seen_maps.add(url)
        if fetched >= MAX_SITEMAP_FILES:
            review.append("Sitemap file limit (%d) reached; remaining sitemaps ignored." % MAX_SITEMAP_FILES)
            break
        fetched += 1
        try:
            data = _fetch_sitemap_bytes(fetcher, url)
            kind, locs = _parse_sitemap_bytes(data, url)
        except GeneratorError:
            if depth == 0:
                raise
            review.append("Could not read nested sitemap %s; skipped." % url)
            continue
        if kind == "sitemapindex":
            if depth >= MAX_SITEMAP_DEPTH:
                review.append("Sitemap index %s nested deeper than %d levels; ignored."
                              % (url, MAX_SITEMAP_DEPTH))
                continue
            for loc in locs:
                if not _is_http(loc) or _site_key(urllib.parse.urlsplit(loc).netloc) != site:
                    review.append("Ignored sitemap on another host: %s" % loc)
                else:
                    queue.append((loc, depth + 1))
        else:
            urls.extend(locs)
            if len(urls) > MAX_SITEMAP_URLS:
                review.append("Sitemap lists more than %d URLs; only the first were read." % MAX_SITEMAP_URLS)
                urls = urls[:MAX_SITEMAP_URLS]
                break
    return urls


# ---------------------------------------------------------------- generation
_SEP = re.compile(r"\s+[|\u2013\u2014:-]+\s+|\s*\|\s*")


def _title_parts(title: str) -> List[str]:
    parts = [p.strip() for p in _SEP.split(_ws(title)) if p.strip()]
    kept = [p for p in parts if p.lower() not in ("home", "homepage", "welcome", "index")]
    return kept or parts


def _clean_site_title(title: str) -> str:
    """Brand guess from a homepage title: drop 'Home', prefer the last segment."""
    parts = _title_parts(title)
    return parts[-1] if parts else _ws(title)


def _strip_site_suffix(title: str, site_name: str) -> str:
    if not site_name:
        return title
    pat = r"\s*[|\u2013\u2014:-]+\s*" + re.escape(site_name) + r"\s*$"
    stripped = re.sub(pat, "", title, flags=re.I)
    return stripped.strip() or title


_LOCALE = re.compile(r"^[a-z]{2}(?:[-_][a-z]{2})?$", re.I)
_NOISE = {"index", "index.html", "index.htm", "index.php", "www", "page", "pages", "p"}


def _is_noise_segment(seg: str) -> bool:
    s = seg.lower()
    return s in _NOISE or s.isdigit() or bool(_LOCALE.match(s))


def _slug_title(slug: str) -> str:
    """'case-studies' -> 'Case studies'."""
    words = re.sub(r"[^\w\s-]", "", urllib.parse.unquote(slug))
    words = re.sub(r"[\s_+-]+", " ", words).strip()[:60].strip()
    return words[:1].upper() + words[1:].lower() if words else ""


def parse_section_map(items: Sequence[str]) -> Dict[str, str]:
    """Turn ['/blog=Articles', 'docs=Documentation'] into {'/blog': 'Articles', '/docs': 'Documentation'}."""
    out: Dict[str, str] = {}
    for item in items:
        path, sep, name = item.partition("=")
        path, name = path.strip().strip("/"), _ws(name).lstrip("#").strip()
        if not sep or not path or not name:
            raise GeneratorError("--section-map needs path=Name (for example blog=Articles), got: %r" % item)
        out["/" + path.lower()] = name
    return out


def _section_name(path: str, section_map: Optional[Dict[str, str]] = None) -> str:
    segs = [x for x in path.split("/") if x]
    if section_map:
        low = "/" + "/".join(urllib.parse.unquote(x).lower() for x in segs)
        best = max((k for k in section_map if low == k or low.startswith(k + "/")), key=len, default=None)
        if best:
            return section_map[best]
    # the last segment is the page itself; locale/noise segments never name a section
    dirs = [x for x in segs[:-1] if not _is_noise_segment(urllib.parse.unquote(x))]
    if not dirs:
        return "Main pages"
    return _slug_title(dirs[0]) or "Other pages"


def _inspect(fetcher: SafeFetcher, url: str) -> dict:
    """Fetch one page; returns dict with either info or 'skip' reason."""
    try:
        res = fetcher.fetch(url, max_bytes=PAGE_CAP)
    except RobotsBlockedError:
        return {"url": url, "skip": "blocked by robots.txt"}
    except RobotsUnreadableError as exc:
        return {"url": url, "skip": str(exc)}
    except FetchError as exc:
        return {"url": url, "skip": "fetch failed: %s" % exc}
    if res.status >= 400:
        return {"url": url, "skip": "HTTP %d" % res.status}
    if res.status >= 300:
        return {"url": url, "skip": "HTTP %d redirect without usable target" % res.status}
    if res.content_type not in ("text/html", "application/xhtml+xml", ""):
        return {"url": url, "skip": "not HTML (%s)" % res.content_type}
    if "noindex" in res.headers.get("x-robots-tag", "").lower():
        return {"url": url, "skip": "noindex (X-Robots-Tag header)"}
    p = parse_page(_decode(res))
    if "noindex" in p.robots:
        return {"url": url, "skip": "noindex (meta robots)"}
    m = p.meta
    return {
        "url": url,
        "final_url": res.final_url,
        "title": p.title or m.get("og:title", "") or p.h1 or "",
        "description": m.get("description", "") or m.get("og:description", ""),
        "og_site_name": m.get("og:site_name", ""),
        "h1": p.h1 or "",
        "page_title": p.title or "",
        "truncated": res.truncated,
    }


def generate_full(sitemap_url: Optional[str] = None, urls: Optional[Sequence[str]] = None,
                  fetcher: Optional[SafeFetcher] = None, max_pages: int = 100,
                  site_name: Optional[str] = None, summary: Optional[str] = None,
                  max_links_per_section: int = 25,
                  section_map: Optional[Dict[str, str]] = None,
                  progress: Optional[Callable[[str], None]] = None) -> GenResult:
    if not sitemap_url and not urls:
        raise GeneratorError("give a sitemap URL or a list of URLs")
    if max_pages < 1:
        raise GeneratorError("--max-pages must be at least 1")
    fetcher = fetcher or SafeFetcher()
    review: List[str] = []
    skipped: List[Tuple[str, str]] = []
    say = progress or (lambda m: None)

    candidates: List[str] = []
    if sitemap_url:
        if not _is_http(sitemap_url):
            raise GeneratorError("sitemap URL must be http or https: %s" % sitemap_url)
        say("reading sitemap %s" % sitemap_url)
        candidates.extend(collect_sitemap_urls(fetcher, sitemap_url, review))
    for u in urls or []:
        u = u.strip()
        if u:
            candidates.append(u)
    base = sitemap_url or next((u for u in candidates if _is_http(u)), None)
    if not base or not _is_http(base):
        raise GeneratorError("no usable http(s) URL to determine the site")
    bp = urllib.parse.urlsplit(base)
    site = _site_key(bp.netloc)
    origin = "%s://%s" % (bp.scheme.lower(), bp.netloc)

    # filter: http(s), same site, dedupe, robots
    clean: List[str] = []
    seen = set()
    off_site = 0
    for u in candidates:
        u = urllib.parse.urldefrag(u)[0]
        if not _is_http(u):
            skipped.append((u, "not an http(s) URL"))
            continue
        if _site_key(urllib.parse.urlsplit(u).netloc) != site:
            off_site += 1
            continue
        k = _norm_key(u)
        if k in seen:
            continue
        seen.add(k)
        try:
            ok = fetcher.allowed_by_robots(u)
        except FetchError as exc:
            skipped.append((u, "fetch failed: %s" % exc))
            continue
        if not ok:
            why = fetcher.robots_unreadable_reason(u)
            skipped.append((u, why or "blocked by robots.txt"))
            continue
        clean.append(u)
    if off_site:
        review.append("%d URL(s) on other hosts were ignored (only the site's own pages are listed)." % off_site)
    if len(clean) > max_pages:
        review.append("%d allowed URLs found; only the first %d were examined (--max-pages)."
                      % (len(clean), max_pages))
        clean = clean[:max_pages]
    if not clean:
        why = "; ".join("%s: %s" % x for x in skipped[:3])
        raise GeneratorError("no crawlable same-site URLs found" + (" (skipped: %s)" % why if why else ""))

    home_url = origin + "/"
    home_key = _norm_key(home_url)
    to_fetch = list(clean)
    if home_key not in {_norm_key(u) for u in clean}:
        to_fetch.append(home_url)
    say("fetching %d page(s)" % len(to_fetch))
    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(lambda u: _inspect(fetcher, u), to_fetch))
    by_key = {_norm_key(r["url"]): r for r in results}
    home = by_key.get(home_key)
    home = home if home and "skip" not in home else None

    # site name
    name = _ws(site_name or "")
    if not name and home:
        name = _ws(home.get("og_site_name", "")) or _clean_site_title(home.get("page_title") or home.get("title") or "")
    if not name:
        name = bp.hostname or "Site"
        review.append("No site name found; used the hostname. Pass --site-name to set it.")
    name = name.lstrip("#").strip() or (bp.hostname or "Site")

    # summary
    summ = _ws(summary or "") or (_ws(home.get("description", "")) if home else "")
    summ = summ.lstrip(">").strip()
    if not summ:
        summ = PLACEHOLDER_SUMMARY
        review.append("No summary available; a TODO placeholder was written. Replace it with one sentence.")

    # sections
    sections: Dict[str, List[dict]] = {}
    included_keys = set()
    missing_desc: List[str] = []
    missing_title: List[str] = []
    for u in clean:
        r = by_key.get(_norm_key(u))
        if r is None:
            continue
        if "skip" in r:
            skipped.append((u, r["skip"]))
            continue
        final = r.get("final_url") or u
        if _is_http(final) and _site_key(urllib.parse.urlsplit(final).netloc) != site:
            skipped.append((u, "redirects to another site (%s)" % final))
            continue
        link_url = final if _is_http(final) else u
        k = _norm_key(link_url)
        if k in included_keys:
            continue
        included_keys.add(k)
        title = _strip_site_suffix(_md_text(r["title"]), name)
        if not title:
            seg = [s for s in urllib.parse.urlsplit(link_url).path.split("/") if s]
            title = re.sub(r"[-_]+", " ", urllib.parse.unquote(seg[-1])).title() if seg else name
            title = _md_text(title) or link_url
        desc = _trim(r["description"])
        if not desc:
            desc = TODO_DESCRIPTION
            missing_desc.append(link_url)
        if not _ws(r["title"]):
            missing_title.append(link_url)
        page = {"url": link_url, "title": title, "description": desc}
        sections.setdefault(_section_name(urllib.parse.urlsplit(link_url).path, section_map), []).append(page)

    if not included_keys:
        raise GeneratorError("no usable pages: every URL was skipped (see reasons: %s)"
                             % "; ".join("%s: %s" % s for s in skipped[:3]))

    order = sorted(sections.items(), key=lambda kv: (-len(kv[1]), kv[0].lower()))
    out = ["# %s" % name, "", "> %s" % summ, ""]
    pages: List[dict] = []
    for sec, items in order:
        shown = items[:max_links_per_section]
        if len(items) > len(shown):
            review.append("Section '%s': %d pages found, only the first %d are listed."
                          % (sec, len(items), len(shown)))
        out.append("## %s" % sec)
        out.append("")
        for it in shown:
            line = "- [%s](%s)" % (it["title"], _md_url(it["url"]))
            if it["description"]:
                line += ": %s" % it["description"]
            out.append(line)
            pages.append(it)
        out.append("")
    text = "\n".join(out).rstrip("\n") + "\n"

    for u, why in skipped:
        review.append("Skipped %s - %s" % (u, why))
    if missing_desc:
        review.append("%d page(s) have no meta description (often pages built by JavaScript); each "
                      "has a '%s' line in the draft. Replace it by hand:" % (len(missing_desc), TODO_DESCRIPTION))
        review.extend("  " + u for u in missing_desc)
    if missing_title:
        review.append("%d page(s) have no title; the title was guessed from the URL. Check it:" % len(missing_title))
        review.extend("  " + u for u in missing_title)
    trunc = [r["url"] for r in results if r.get("truncated")]
    if trunc:
        review.append("%d page(s) were larger than %d bytes; only the start was read." % (len(trunc), PAGE_CAP))

    # self-check
    try:
        from .validator import validate_text
        rep = validate_text(text, source="<generated>")
        for f in rep.errors():
            review.append("INTERNAL: generated file has error %s: %s" % (f.rule, f.message))
    except ImportError:  # pragma: no cover
        pass
    return GenResult(text=text, review=review, site_name=name, pages=pages, skipped=skipped,
                     todo_urls=missing_desc)


def generate(sitemap_url: Optional[str] = None, urls: Optional[Sequence[str]] = None,
             fetcher: Optional[SafeFetcher] = None, max_pages: int = 100,
             site_name: Optional[str] = None, summary: Optional[str] = None,
             **kwargs) -> str:
    """Return the llms.txt text. Use generate_full() to also get the review checklist."""
    return generate_full(sitemap_url, urls, fetcher, max_pages, site_name, summary, **kwargs).text
