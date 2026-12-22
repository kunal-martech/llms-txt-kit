"""Tolerant parser for llms.txt (spec v2.1). Never raises on odd input.

Design notes / decisions
- A leading BOM is stripped; CRLF and lone CR are normalised to LF. Line numbers are 1-based.
- Fenced code blocks (``` or ~~~) are skipped for heading / list / Base URL detection.
- H1 is "# Title" and H2 is "## Name", each with 0-3 leading spaces (CommonMark); 4+ spaces or a tab
  means "not a heading". An optional closing "#" sequence is stripped ("## Docs ##" -> "Docs").
  A setext title ("Title" over "=====") is NOT accepted as an H1 but is detected (setext_h1_line).
- Only the first H1 becomes the title; further H1 lines are recorded in ``h1_lines``.
- List items are lines starting (0-3 spaces) with "-", "*", "+" or "1." / "1)"; a bare marker is an
  empty item. Only items under an H2 are checked as file-list items. Lines indented 2+ spaces
  after an item are treated as continuations. Item lines over MAX_ITEM_LINE characters are not
  run through the link regex (they are reported as "too long").
- Link item: ``[name](url)`` optionally followed by ``: notes``. ``<url>`` and a ``"title"``
  inside the parentheses are accepted. Text after the link that does not start with a colon
  (``- [a](b) some words``) still yields a link (notes=None) but sets ``trailing=True`` so the
  validator can warn (W115); the spec defines notes only after a colon.
- ``Base URL:`` is recognised as a standalone line (column 0, case-sensitive) in the top
  section. Valid values are absolute http(s) URLs; a trailing "/" is appended if missing.
  If the value is invalid (not absolute http(s), or contains ``?`` / ``#``), ``base_url`` is None
  but ``base_url_line``/``base_url_raw`` are set. Only the first ``Base URL:`` line is used; later
  ones are listed in ``extra_base_url_lines``. A near-miss such as ``base url:`` is listed in
  ``near_base_url_lines`` (and is otherwise ignored).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from urllib.parse import urlsplit


@dataclass
class Link:
    name: str
    url: str
    notes: Optional[str]
    line: int
    section: str
    trailing: bool = False  # text after the link that is not introduced by ":"


@dataclass
class Section:
    title: str
    line: int
    links: List[Link]
    summary: str
    other_lines: List[Tuple[int, str]]
    # extras (defaults keep the documented constructor usable)
    bad_items: List[Tuple[int, str]] = field(default_factory=list)  # list items that are not links
    first_item_line: Optional[int] = None  # first list item of any kind
    long_items: List[int] = field(default_factory=list)  # item lines over MAX_ITEM_LINE (also in bad_items)
    heading_lines: List[int] = field(default_factory=list)  # lines in other_lines that are H3+ headings


@dataclass
class Document:
    title: Optional[str]
    title_line: Optional[int]
    summary: Optional[str]
    summary_line: Optional[int]
    base_url: Optional[str]
    base_url_line: Optional[int]
    details: str
    sections: List[Section]
    had_bom: bool
    lines: List[str]
    # extras
    h1_lines: List[int] = field(default_factory=list)
    pre_h1_line: Optional[int] = None  # first non-blank line before the first H1
    summary_is_first: bool = False  # blockquote is the first block after the H1
    base_url_raw: Optional[str] = None
    late_base_url_lines: List[int] = field(default_factory=list)  # Base URL lines after an H2
    extra_base_url_lines: List[int] = field(default_factory=list)  # 2nd, 3rd... Base URL lines in top
    near_base_url_lines: List[int] = field(default_factory=list)  # "base url:" not spelled exactly
    setext_h1_line: Optional[int] = None  # "Title" line of a setext H1 when no ATX H1 exists


MAX_ITEM_LINE = 4000

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]+(.*))?$")
_BASE = re.compile(r"^Base URL:(.*)$")
_NEAR_BASE = re.compile(r"^[ \t]*base[ \t]+url[ \t]*:", re.I | re.A)
_QUOTE = re.compile(r"^ {0,3}>")
_H1 = re.compile(r"^ {0,3}#[ \t]+(.*)$")
_H2 = re.compile(r"^ {0,3}##[ \t]+(.*)$")
_H3P = re.compile(r"^ {0,3}#{3,6}(?:[ \t]|$)")
_SETEXT = re.compile(r"^ {0,3}=+[ \t]*$")
# Linear-time link regex: no adjacent/nested ambiguous quantifiers (see tests: 50k spaces).
_LINK = re.compile(
    r"^\[((?:\\.|[^\]\\])*)\]"
    r"\(\s*(?:(<[^>]*>|(?=[^\s)])(?:[^\s()<>]*\([^\s()]*\))*[^\s()<>]*)"
    r"\s*(?:(?:\"[^\"]*\"|'[^']*')\s*)?)?\)(.*)$"
)


def _heading_text(rest: str) -> str:
    """Heading text without surrounding spaces and an optional closing '#' sequence."""
    t = rest.strip()
    u = t.rstrip("#")
    if u != t and (u == "" or u[-1] in " \t"):
        t = u.strip()
    return t


def _parse_link_item(content: str, line: int, section: str) -> Optional[Link]:
    m = _LINK.match(content.strip())
    if not m:
        return None
    name = m.group(1).strip()
    url = (m.group(2) or "").strip()
    if url.startswith("<") and url.endswith(">"):
        url = url[1:-1].strip()
    rest = m.group(3).strip()
    notes = None
    trailing = False
    if rest.startswith(":"):
        notes = rest[1:].strip() or None
    elif rest:
        trailing = True
    return Link(name=name, url=url, notes=notes, line=line, section=section, trailing=trailing)


def _normalise_base(value: str) -> Optional[str]:
    v = value.strip()
    if v.startswith("<") and v.endswith(">"):
        v = v[1:-1].strip()
    if not v or re.search(r"\s", v) or "?" in v or "#" in v:
        return None
    try:
        parts = urlsplit(v)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    return v if v.endswith("/") else v + "/"


def parse(text: str) -> Document:
    had_bom = text.startswith("﻿")
    if had_bom:
        text = text[1:]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    doc = Document(
        title=None, title_line=None, summary=None, summary_line=None,
        base_url=None, base_url_line=None, details="", sections=[],
        had_bom=had_bom, lines=lines,
    )
    mode = "pre"  # pre -> top -> section
    cur: Optional[Section] = None
    fence: Optional[Tuple[str, int]] = None
    body: List[str] = []
    summary_parts: List[str] = []
    summary_state = 0  # 0 none yet, 1 collecting, 2 done
    first_kind: Optional[str] = None
    cur_plain = False  # previous/current line is non-blank text outside a fence

    for idx, line in enumerate(lines):
        n = idx + 1
        prev_plain = cur_plain
        cur_plain = False
        pre_content = doc.title is None and line.strip() != ""

        if fence is not None:
            m = _FENCE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] \
                    and line.strip() == m.group(1):
                fence = None
            if mode == "top":
                body.append(line)
            continue
        m = _FENCE.match(line)
        if m:
            fence = (m.group(1)[0], len(m.group(1)))
            if pre_content and doc.pre_h1_line is None:
                doc.pre_h1_line = n
            if mode == "top":
                body.append(line)
                if summary_state == 1:
                    summary_state = 2
                if first_kind is None:
                    first_kind = "other"
            continue
        cur_plain = line.strip() != ""

        if (doc.title is None and doc.setext_h1_line is None and prev_plain and _SETEXT.match(line)
                and not lines[idx - 1].lstrip().startswith(("#", ">", "-", "*", "+"))):
            doc.setext_h1_line = n - 1

        hm = _H1.match(line)
        if hm and _heading_text(hm.group(1)):
            doc.h1_lines.append(n)
            if doc.title is None:
                doc.title = _heading_text(hm.group(1))
                doc.title_line = n
                if mode == "pre":
                    mode = "top"
            continue

        hm = _H2.match(line)
        if hm and _heading_text(hm.group(1)):
            if pre_content and doc.pre_h1_line is None:
                doc.pre_h1_line = n
            cur = Section(title=_heading_text(hm.group(1)), line=n, links=[], summary="", other_lines=[])
            doc.sections.append(cur)
            mode = "section"
            continue

        if mode == "pre":
            if pre_content and doc.pre_h1_line is None:
                doc.pre_h1_line = n
            continue

        if mode == "top":
            if line.strip() == "":
                body.append(line)
                if summary_state == 1:
                    summary_state = 2
                continue
            bm = _BASE.match(line)
            if bm:
                if doc.base_url_line is None:
                    doc.base_url_line = n
                    doc.base_url_raw = bm.group(1).strip()
                    doc.base_url = _normalise_base(bm.group(1))
                else:
                    doc.extra_base_url_lines.append(n)
                continue
            if _NEAR_BASE.match(line):
                doc.near_base_url_lines.append(n)
            is_quote = bool(_QUOTE.match(line))
            if first_kind is None:
                first_kind = "bq" if is_quote else "other"
            if is_quote and summary_state < 2:
                if summary_state == 0:
                    doc.summary_line = n
                summary_state = 1
                summary_parts.append(re.sub(r"^ {0,3}>[ \t]?", "", line).strip())
                continue
            if summary_state == 1:
                summary_state = 2
            body.append(line)
            continue

        # mode == "section"
        assert cur is not None
        if line.strip() == "":
            continue
        im = _ITEM.match(line)
        if im:
            if pre_content and doc.pre_h1_line is None:
                doc.pre_h1_line = n
            if cur.first_item_line is None:
                cur.first_item_line = n
            content = (im.group(1) or "").strip()
            if len(line) > MAX_ITEM_LINE:
                cur.long_items.append(n)
                cur.bad_items.append((n, content[:200]))
                continue
            link = _parse_link_item(content, n, cur.title)
            if link is not None:
                cur.links.append(link)
            else:
                cur.bad_items.append((n, content))
            continue
        if _BASE.match(line):
            doc.late_base_url_lines.append(n)
            continue
        is_heading = bool(_H3P.match(line))
        if not is_heading and cur.first_item_line is not None and (line.startswith("  ") or line.startswith("\t")):
            continue  # continuation of a list item
        if pre_content and doc.pre_h1_line is None:
            doc.pre_h1_line = n
        cur.other_lines.append((n, line.strip()))
        if is_heading:
            cur.heading_lines.append(n)

    if summary_parts:
        doc.summary = " ".join(p for p in summary_parts if p).strip()
    doc.summary_is_first = first_kind == "bq"
    doc.details = "\n".join(body).strip("\n")

    for s in doc.sections:
        limit = s.first_item_line if s.first_item_line is not None else 10 ** 9
        s.summary = " ".join(t for (ln, t) in s.other_lines
                             if ln < limit and ln not in s.heading_lines)
    return doc
