"""Optional network checks for links in an llms.txt (rules N201-N205)."""
from __future__ import annotations

import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

from .net import BlockedAddressError, FetchError, FetchResult, RobotsBlockedError, SafeFetcher
from .validator import Finding, Report, resolve

GET_CAP = 64 * 1024
_HEAD_FALLBACK = (403, 405, 501)


def _same(a: str, b: str) -> bool:
    def norm(u: str) -> str:
        p = urllib.parse.urlsplit(u)
        path = p.path.rstrip("/") or "/"
        return "%s://%s%s?%s" % (p.scheme.lower(), p.netloc.lower(), path, p.query)
    return norm(a) == norm(b)


def _probe(fetcher: SafeFetcher, url: str) -> Tuple[Optional[FetchResult], Optional[Exception]]:
    try:
        res = fetcher.fetch(url, "HEAD")
        if res.status not in _HEAD_FALLBACK:
            return res, None
    except (RobotsBlockedError, BlockedAddressError) as exc:
        return None, exc
    except FetchError:
        pass  # some servers drop HEAD; retry once with a small GET
    try:
        return fetcher.fetch(url, "GET", max_bytes=GET_CAP), None
    except FetchError as exc:
        return None, exc


def _findings_for(url: str, line: Optional[int], res: Optional[FetchResult],
                  err: Optional[Exception]) -> List[Finding]:
    if err is not None:
        if isinstance(err, RobotsBlockedError):
            return [Finding("N204", "info",
                            "Not checked: the site's robots.txt disallows fetching %s." % url,
                            "Nothing to fix. Check this link by hand if you need to be sure it works.", line)]
        return [Finding("N202", "warning",
                        "Could not reach %s (%s)." % (url, err),
                        "Check the address for typos and that the site is up. Private or "
                        "internal addresses are refused on purpose.", line)]
    assert res is not None
    out: List[Finding] = []
    if res.status >= 400:
        return [Finding("N201", "error",
                        "Link returns HTTP %d: %s" % (res.status, url),
                        "Fix the URL, restore the page, or remove the link.", line)]
    if not _same(url, res.final_url):
        out.append(Finding("N203", "info",
                           "Link redirects to %s" % res.final_url,
                           "Replace the link with the final URL so AI tools skip the extra hop.", line))
    if res.content_type in ("text/html", "application/xhtml+xml"):
        out.append(Finding("N205", "info",
                           "Link returns an HTML page, not markdown or plain text: %s" % url,
                           "If the page has a clean markdown version (often the same URL plus .md), "
                           "link that instead; the spec recommends LLM-friendly targets.", line))
    return out


def check_links(doc, report: Report, fetcher: SafeFetcher, source_url: Optional[str] = None,
                max_links: int = 200) -> Tuple[int, int]:
    """Check each unique link and append N2xx findings to ``report``.

    Returns (checked, not_checked) so the caller can say if the cap was hit.
    """
    urls: Dict[str, Optional[int]] = {}
    for sec in doc.sections:
        for link in sec.links:
            absu = resolve(doc, link.url, source_url)
            if not absu:
                continue
            try:
                if urllib.parse.urlsplit(absu).scheme.lower() not in ("http", "https"):
                    continue
            except ValueError:
                continue
            absu = urllib.parse.urldefrag(absu)[0]
            urls.setdefault(absu, link.line)
    items = list(urls.items())
    todo, rest = items[:max_links], items[max_links:]
    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(lambda it: _probe(fetcher, it[0]), todo))
    for (url, line), (res, err) in zip(todo, results):
        report.findings.extend(_findings_for(url, line, res, err))
    return len(todo), len(rest)
