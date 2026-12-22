"""Rule-based validator for llms.txt (spec v2.1). Rule catalogue: docs/architecture.md."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlsplit

from .parser import MAX_ITEM_LINE, Document, Link, parse

HEURISTIC = "(this tool's guideline, not a spec requirement)"
_SEV_RANK = {"error": 0, "warning": 1, "info": 2}
_UNSAFE = ("javascript", "data", "file", "vbscript")
_PLACEHOLDER = re.compile(r"(?:^|[^A-Za-z0-9_])(todo|tbd|fixme)(?![A-Za-z0-9_])|(lorem[ \t]+ipsum)", re.I | re.A)


@dataclass
class Finding:
    rule: str
    severity: str  # "error" | "warning" | "info"
    message: str
    fix: str
    line: Optional[int] = None


@dataclass
class Report:
    findings: List[Finding]
    document: Document
    source: str

    def errors(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    def warnings(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    def infos(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "info"]

    def ok(self) -> bool:
        return not self.errors()

    def to_dict(self) -> dict:
        d = self.document
        return {
            "source": self.source,
            "ok": self.ok(),
            "counts": {
                "errors": len(self.errors()),
                "warnings": len(self.warnings()),
                "info": len(self.infos()),
            },
            "title": d.title,
            "base_url": d.base_url,
            "sections": len(d.sections),
            "links": sum(len(s.links) for s in d.sections),
            "findings": [
                {"rule": f.rule, "severity": f.severity, "message": f.message,
                 "fix": f.fix, "line": f.line}
                for f in self.findings
            ],
        }


def _scheme(url: str) -> Optional[str]:
    """Lower-case scheme of a URL, ignoring whitespace/control chars like browsers do."""
    cleaned = re.sub(r"[\x00-\x20]", "", url).lower()
    m = re.match(r"^([a-z][a-z0-9+.\-]*):", cleaned)
    return m.group(1) if m else None


def resolve(doc: Document, url: str, source_url: Optional[str]) -> Optional[str]:
    """Absolute URL, or None if the link is relative and no base is known."""
    url = (url or "").strip()
    if not url:
        return None
    if _scheme(url):
        return url
    base = doc.base_url or source_url
    if not base:
        return None
    try:
        return urljoin(base, url)
    except ValueError:
        return None


def _host(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    try:
        h = urlsplit(url).hostname
    except ValueError:
        return None
    if not h:
        return None
    h = h.lower()
    return h[4:] if h.startswith("www.") else h  # www.example.com == example.com


def _dup_key(url: str) -> str:
    try:
        p = urlsplit(url)
        path = p.path.rstrip("/")
        q = "?" + p.query if p.query else ""
        return "%s://%s%s%s" % (p.scheme.lower(), (p.netloc or "").lower(), path, q) \
            if p.scheme else path + q
    except ValueError:
        return url.split("#")[0].rstrip("/")


def _short(text: str, n: int = 60) -> str:
    text = text.strip()
    return text if len(text) <= n else text[: n - 1] + "..."


def validate_text(text: str, source: str = "<pasted>", source_url: Optional[str] = None,
                  max_bytes_warn: int = 50_000) -> Report:
    doc = parse(text)
    out: List[Finding] = []

    def add(rule: str, sev: str, msg: str, fix: str, line: Optional[int] = None) -> None:
        out.append(Finding(rule, sev, msg, fix, line))

    if text.replace("\ufeff", "").strip() == "":
        add("E001", "error", "The file is empty.",
            "Add at least a first line like `# Acme Docs` (your site or project name).")
        return Report(out, doc, source)

    def _placeholder(value: Optional[str], line: Optional[int], where: str) -> None:
        m = _PLACEHOLDER.search(value or "")
        if m:
            word = (m.group(1) or m.group(2)).upper()
            add("W117", "warning", "Placeholder text (`%s`) is still in the %s." % (word, where),
                "Replace it with real wording, or delete the line if it does not apply.", line)

    # ---- structure of the top part -------------------------------------------------
    if doc.title is None:
        if doc.setext_h1_line is not None:
            add("E002", "error",
                "There is no title in the expected form. Line %d looks like a title underlined with `=====`, which llms.txt parsers do not read as the H1." % doc.setext_h1_line,
                "Replace it with a single line `# %s` (llms.txt parsers look for the `# ` form) and delete the `=====` line." % _short(doc.lines[doc.setext_h1_line - 1], 40),
                doc.setext_h1_line)
        else:
            add("E002", "error", "There is no title. The file must have one H1 heading (a line starting with `# `).",
                "Add a line like `# Acme Docs` as the very first line.")
    else:
        if doc.pre_h1_line is not None:
            add("E003", "error", "There is text before the title (H1). The title must come first.",
                "Move the `# Title` line to the top of the file, or delete the text above it.",
                doc.pre_h1_line)
        for ln in doc.h1_lines[1:]:
            add("E004", "error", "A second H1 title was found. Only one H1 is allowed; it names the whole site.",
                "Change this line to `## Section name` (two hashes) to make it a section, or delete it.", ln)
        if len(doc.title) > 80:
            add("W114", "warning",
                "The title is very long (%d characters, more than 80) %s." % (len(doc.title), HEURISTIC),
                "Shorten it to the plain name of your site or project, e.g. `# Acme Docs`.", doc.title_line)
        elif re.match(r"^(https?://|www\.)\S+$", doc.title, re.I):
            add("W114", "warning", "The title looks like a web address instead of a name.",
                "Use the site or project name, e.g. `# Acme Docs`, not its URL.", doc.title_line)

        _placeholder(doc.title, doc.title_line, "title")
        if doc.summary is not None:
            _placeholder(doc.summary, doc.summary_line, "summary")
        if doc.summary is None:
            add("W101", "warning", "There is no short summary after the title.",
                "Add a line like `> One or two sentences describing what this site is about.` right under the title.",
                doc.title_line)
        else:
            if not doc.summary_is_first:
                add("W102", "warning", "The summary (`> ...`) is not the first thing after the title.",
                    "Move the `> summary` line so it comes straight after the `# Title` line.", doc.summary_line)
            if len(doc.summary) > 500:
                add("W112", "warning",
                    "The summary is very long (%d characters, more than 500) %s." % (len(doc.summary), HEURISTIC),
                    "Trim it to a few sentences; put extra detail in the notes below the summary.",
                    doc.summary_line)

    if doc.base_url_line is not None and doc.base_url is None:
        add("E007", "error",
            "The `Base URL:` value `%s` is not a plain web address starting with http:// or https:// (it must not contain `?` or `#` parts)." % _short(doc.base_url_raw or ""),
            "Write it like `Base URL: https://www.example.com/docs/`.", doc.base_url_line)
    for ln in doc.extra_base_url_lines:
        add("W116", "warning", "There is more than one `Base URL:` line. Only the first one is used; this one is ignored.",
            "Delete this extra `Base URL:` line.", ln)
    for ln in doc.near_base_url_lines:
        add("W118", "warning",
            "This line looks like a Base URL line, but the spec writes it exactly as `Base URL:` at the start of a line, so it is ignored.",
            "Rewrite it as `Base URL: https://www.example.com/docs/` (capital B, U, R, L; no leading spaces).", ln)
    for ln in doc.late_base_url_lines:
        add("E007", "error", "The `Base URL:` line is below a section heading. It must be in the top part, before the first `##` section.",
            "Move `Base URL: https://...` up to just under the summary, above the first `## Section`.", ln)

    # ---- sections ------------------------------------------------------------------
    total_items = 0
    for s in doc.sections:
        total_items += len(s.links) + len(s.bad_items)
        if s.title.strip().lower() == "optional":
            add("W110", "info",
                "The section `Optional` no longer has a special meaning in spec v2; it is allowed as a plain naming convention.",
                "No action needed. If you want it to read clearly, rename it to something descriptive like `## More resources`.",
                s.line)
        if not s.links and not s.bad_items:
            add("W104", "warning", "The section `%s` has no links." % _short(s.title),
                "Add list items like `- [Page name](page.md): what it covers`, or remove the empty section.", s.line)
        if s.first_item_line is not None:
            for ln, t in s.other_lines:
                if ln > s.first_item_line:
                    kind = "A subheading" if ln in s.heading_lines else "A paragraph"
                    add("W108", "warning",
                        "%s appears after the link list in section `%s`. Sections should be: optional short summary, then the list." % (kind, _short(s.title, 30)),
                        "Move this text above the list, or put it in the top details part of the file.", ln)
        for ln, t in s.bad_items:
            if ln in s.long_items:
                add("E005", "error",
                    "This list item line is too long (over %d characters) to be a link item." % MAX_ITEM_LINE,
                    "Shorten it to `- [Page name](https://example.com/page.md): short description`.", ln)
            elif t == "":
                add("E005", "error", "This list item is empty. Each item in a section must look like `[name](url)`.",
                    "Fill it in as `- [Page name](https://example.com/page.md): short description`, or delete the line.", ln)
            else:
                add("E005", "error",
                    "The list item `%s` is not a link. Each item in a section must look like `[name](url)`." % _short(t),
                    "Rewrite it as `- [Page name](https://example.com/page.md): short description`.", ln)

    if not doc.sections or total_items == 0:
        add("W103", "warning", "There are no sections with links, so the file points to nothing.",
            "Add a section such as `## Docs` followed by items like `- [Getting started](start.md): how to begin`.")

    # ---- links -----------------------------------------------------------------------
    links: List[Link] = [l for s in doc.sections for l in s.links]
    seen: Dict[str, int] = {}
    ref_host = _host(doc.base_url or source_url)
    first_relative: Optional[Link] = None
    relative_count = 0
    for l in links:
        if l.name.strip() == "" or l.url == "":
            what = "name" if l.name.strip() == "" else "URL"
            add("E006", "error", "This link has an empty %s." % what,
                "Fill in both parts: `[Page name](https://example.com/page.md)`.", l.line)
            continue
        scheme = _scheme(l.url)
        if scheme in _UNSAFE:
            add("E008", "error", "This link uses the `%s:` scheme, which is not a normal web link and is unsafe." % scheme,
                "Replace it with a normal https:// address (or a relative path like `page.md`).", l.line)
            continue
        if scheme is None:
            relative_count += 1
            if first_relative is None:
                first_relative = l
        if scheme == "http":
            add("W113", "info", "This link uses plain `http://`; `https://` is expected nowadays.",
                "Change `http://` to `https://` if the site supports it.", l.line)
        if scheme in ("http", "https") and ref_host:
            h = _host(l.url)
            if h and h != ref_host:
                add("W111", "info", "This link points to another site (%s) than the file's own (%s). External links are allowed." % (h, ref_host),
                    "No action needed if this is intentional.", l.line)
        if l.trailing:
            add("W115", "warning", "The link `%s` has text after it that does not start with a colon, so it is not read as notes." % _short(l.name, 40),
                "Put a colon between the link and the text: `- [%s](%s): your words`." % (_short(l.name, 30), _short(l.url, 40)), l.line)
        elif l.notes is None:
            add("W109", "info", "The link `%s` has no description after it." % _short(l.name, 40),
                "Add a colon and a few words: `- [%s](%s): what this page covers`." % (_short(l.name, 30), _short(l.url, 40)), l.line)
        if l.notes:
            _placeholder(l.notes, l.line, "notes of link `%s`" % _short(l.name, 30))
        target = resolve(doc, l.url, source_url)
        key = _dup_key(target if target else l.url)
        if key in seen:
            add("W105", "warning", "This URL is already listed on line %d." % seen[key],
                "Remove one of the two entries.", l.line)
        else:
            seen[key] = l.line
    if first_relative is not None and not doc.base_url and not source_url:
        add("W106", "warning",
            "%d link(s) are relative (like `%s`) but there is no `Base URL:` line and the file's own web address is unknown, so they cannot be resolved here." % (relative_count, _short(first_relative.url, 40)),
            "Add `Base URL: https://your-site.com/docs/` under the summary, or use full https:// addresses.",
            first_relative.line)

    size = len(text.encode("utf-8"))
    if size > max_bytes_warn:
        add("W107", "warning",
            "The file is %d bytes, larger than %d %s." % (size, max_bytes_warn, HEURISTIC),
            "Keep llms.txt concise: link to details instead of copying them in, and drop low-value links.")

    out.sort(key=lambda f: (f.line or 0, _SEV_RANK[f.severity], f.rule))
    return Report(out, doc, source)
