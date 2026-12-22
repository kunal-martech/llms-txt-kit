# Architecture and rule catalogue

Spec followed: llms.txt proposal **v2.1** (https://llmstxt.org, `date-modified: 2026-11-28`,
changes at https://llmstxt.org/changes.md). A local copy for reference lives in `.work/spec-snapshot/`
(git-ignored; not redistributed).

## Spec summary (v2.1) that the rules encode

In order:
1. Optional byte-order mark (BOM).
2. An H1 with the project/site name. **The only required section.**
3. A blockquote with a short summary.
4. Optional standalone `Base URL: https://.../` line in the top section (before the first H2).
   Parsers append a trailing `/` if missing. Relative links resolve against Base URL, else against
   the URL the file was fetched from.
5. Zero or more markdown blocks (paragraphs, lists, code blocks, H3+ subheadings). H1 and H2 are reserved.
6. Zero or more H2 sections: optional brief summary paragraph, then a "file list": a markdown list whose
   items are a required `[name](url)` link, optionally followed by `:` and notes.

`Optional` section: v1 gave an H2 named `Optional` a special meaning (may be skipped for short context).
v2 dropped that meaning; such sections are still allowed as a plain convention.

## Package layout (Python 3.9+, stdlib only)

```
llms_txt_kit/
  __init__.py      __version__ = "0.1.0"
  __main__.py      python3 -m llms_txt_kit -> cli.main()
  parser.py        parse(text) -> Document            (owner: validator builder)
  validator.py     validate_text(...) -> Report        (owner: validator builder)
  net.py           SafeFetcher                          (owner: generator builder)
  linkcheck.py     check_links(doc, report, fetcher)    (owner: generator builder)
  generator.py     generate(...) -> str                 (owner: generator builder)
  cli.py           argparse: validate / generate        (owner: generator builder)
docs/index.html    static paste-only validator (GitHub Pages from /docs)
tests/             unittest, offline; fixtures in tests/fixtures/
```

### Interfaces (must match exactly)

```python
# parser.py
@dataclass
class Link:            # one file-list item
    name: str; url: str; notes: Optional[str]; line: int   # 1-based line number
    section: str      # H2 title it is under

@dataclass
class Section:
    title: str; line: int; links: List[Link]; summary: str   # summary = text before the list
    other_lines: List[Tuple[int, str]]  # non-link content lines inside the section (for rules)

@dataclass
class Document:
    title: Optional[str]; title_line: Optional[int]
    summary: Optional[str]; summary_line: Optional[int]
    base_url: Optional[str]       # normalised with trailing '/'
    base_url_line: Optional[int]
    details: str                  # raw top-section text after summary/base-url
    sections: List[Section]
    had_bom: bool
    lines: List[str]              # original lines (BOM stripped)

def parse(text: str) -> Document

# validator.py
@dataclass
class Finding:
    rule: str        # e.g. "E002"
    severity: str    # "error" | "warning" | "info"
    message: str     # what is wrong, plain English
    fix: str         # how to fix it, plain English, one or two sentences
    line: Optional[int] = None

@dataclass
class Report:
    findings: List[Finding]; document: Document
    source: str               # file path, URL or "<pasted>"
    def errors(self) -> List[Finding]; def warnings(self) -> List[Finding]
    def ok(self) -> bool     # no errors
    def to_dict(self) -> dict  # JSON-safe

def validate_text(text: str, source: str = "<pasted>", source_url: Optional[str] = None,
                  max_bytes_warn: int = 50_000) -> Report
def resolve(doc: Document, url: str, source_url: Optional[str]) -> Optional[str]
    # absolute URL or None if relative and unresolvable

# net.py
class FetchError(Exception): ...
@dataclass
class FetchResult:
    url: str; final_url: str; status: int; headers: Dict[str, str]  # lower-case keys
    body: bytes; truncated: bool; content_type: str

class SafeFetcher:
    def __init__(self, user_agent="llms-txt-kit/0.1 (+https://github.com/kunal-martech/llms-txt-kit)",
                 timeout=10.0, max_bytes=2_000_000, max_redirects=5,
                 allow_private=False, respect_robots=True, delay=0.5): ...
    def fetch(self, url: str, method: str = "GET") -> FetchResult   # raises FetchError
    def allowed_by_robots(self, url: str) -> bool
```

## Parsing conventions (Python parser and `docs/validator.js` must stay identical)

- Headings and list markers may have 0-3 leading spaces; 4+ spaces or a tab is not a heading/marker.
  An optional closing `#` sequence is stripped from heading text (`## Docs ##` is `Docs`).
- A bare list marker (`-`) is an empty list item. Indented (2+ spaces) lines after an item are continuations.
- The link regex is linear-time; list-item lines over 4000 characters are never run through it.
- `tests/test_web_page.py` checks that the JS port returns the same findings (rule, line, message, fix) as Python for every fixture.

## Rule catalogue

IDs are stable; the web page and the CLI use the same IDs and the same message intent.
Thresholds marked *heuristic* are this tool's choice, not part of the spec — messages must say so.

### Errors (break the spec)
| ID | Check |
|----|-------|
| E001 | File is empty or whitespace only. |
| E002 | No H1 title (`# Name`). The H1 is the only required element. A setext title (`Name` over `=====`) is not accepted, but the message says so. |
| E003 | Content (other than blank lines / BOM) appears before the H1. |
| E004 | More than one H1. |
| E005 | Item in an H2 section's list is not a markdown link of the form `[name](url)` optionally followed by `: notes` (also: empty item; item line over 4000 chars is rejected without parsing). |
| E006 | Link has an empty name or empty URL. |
| E007 | `Base URL:` line is not an absolute http(s) URL, contains a `?` query or `#` fragment, or appears after the first H2. |
| E008 | Link uses an unsafe or non-web scheme (`javascript:`, `data:`, `file:`, `vbscript:`). |

### Warnings (valid but likely to hurt usefulness)
| ID | Check |
|----|-------|
| W101 | No blockquote summary (`> ...`). Spec lists it as the next element after the H1. |
| W102 | Blockquote summary exists but is not the first block after the H1. |
| W103 | No H2 file-list sections / no links at all. |
| W104 | H2 section has no links. |
| W105 | Same URL listed more than once (compare after resolving; ignore fragment and trailing slash). |
| W106 | Relative link but no `Base URL:` and no source URL (pasted/local file): cannot be resolved. |
| W107 | File larger than 50 KB (*heuristic*; spec says files should be concise). |
| W108 | H3+ heading or paragraph appearing *after* the list inside an H2 section (spec: optional summary then file list). Paragraph before the list is fine. |
| W109 | Link item has no notes (`: description`). Severity **info**. |
| W110 | Section named `Optional`: v2 dropped its special meaning; allowed, purely a convention. Severity **info**. |
| W111 | Link points to another host than the file's host / Base URL host. Severity **info** (spec allows external links). |
| W112 | Very long summary blockquote (> 500 chars, *heuristic*). |
| W113 | Plain `http://` link where `https://` is expected. Severity **info**. |
| W114 | H1 title is very long (> 80 chars, *heuristic*) or looks like a URL. |
| W115 | Link followed by text without a colon (`- [a](b) words`); notes must follow `:`. Replaces W109 for that link. |
| W116 | More than one `Base URL:` line in the top section; only the first is used. |
| W117 | Placeholder text (`TODO`, `TBD`, `FIXME`, `lorem ipsum`, case-insensitive) in the title, summary or a link's notes. |
| W118 | Line looks like a Base URL line but is not spelled exactly `Base URL:` at line start (e.g. `base url:`); it is ignored. |

### Network checks (only with `--check-links`, CLI only)
| ID | Check |
|----|-------|
| N201 | Link returns 4xx/5xx. (error) |
| N202 | Link unreachable / timeout / blocked private address / too large. (warning) |
| N203 | Link redirects (show final URL). (info) |
| N204 | Link skipped because robots.txt disallows it. (info) |
| N205 | Link returns HTML rather than markdown/plain text (spec recommends LLM-friendly targets, e.g. `.md`). (info) |

Exit codes: `0` no errors, `1` errors found (or warnings too with `--strict`), `2` usage / input could not be read.
