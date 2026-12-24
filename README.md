# llms-txt-kit

Check, and draft, an `llms.txt` file for your website. Plain Python, no installs, plus a paste-only browser page.

## What is llms.txt?

A small Markdown file at `yoursite.com/llms.txt`. It gives AI agents a one-paragraph summary of your site and a curated list of links worth reading, ideally to clean Markdown versions of your pages. Think of it as a reading list for machines, next to `robots.txt` and `sitemap.xml`.

## Does anyone actually use llms.txt?

Honest answer: it is unproven. Verified facts (accessed 2026-12-23):

- It is a proposal by Jeremy Howard (Answer.AI), first published 3 Sep 2024, now v2.1 (modified 28 Nov 2026): <https://llmstxt.org> and <https://llmstxt.org/changes.md>. It is not a W3C or IETF standard.
- The proposal itself says OpenAI, Anthropic and Google Gemini publish llms.txt files for their own developer docs (for example <https://docs.anthropic.com/llms.txt>). Publishing a file is not the same as their AI products reading other sites' files. Support by AI companies varies and is mostly undocumented.
- Google's John Mueller wrote on Bluesky on 17 Jun 2025: "FWIW no AI system currently uses llms.txt." <https://bsky.app/profile/johnmu.com/post/3lrshm4gggs2v> (reported by Search Engine Roundtable: <https://www.seroundtable.com/google-llms-txt-39607.html>).
- Google Search Central's [AI features page](https://developers.google.com/search/docs/appearance/ai-features), in its myth-busting section, says you don't need to create new machine readable files, AI text files, markup, or Markdown for Google's AI search features, and that it's fine if you decide to create and maintain llms.txt files.
- Chrome Lighthouse has an agentic-browsing audit for llms.txt that calls it an emerging convention and "optional at the moment". It flags a server error when fetching it and marks a missing file as not applicable: <https://developer.chrome.com/docs/lighthouse/agentic-browsing/llms-txt>

Bottom line: treat llms.txt as a cheap, low-risk aid for AI agents and developer tools, not a ranking or visibility lever.

One spec detail: v1 gave a section named `Optional` special meaning (skippable for short context). v2 dropped it. This kit reports such a section as a note (W110), not a problem.

## What this kit does

1. **Validator CLI** - checks a file (local path or URL) against the v2.1 format and explains each problem and its fix in plain English.
2. **Generator CLI** - reads your sitemap and drafts an `llms.txt` from page titles and meta descriptions.
3. **Browser page** - `docs/index.html`: paste a file, see the results. Nothing leaves your browser.

## Quick start

Needs Python 3.9+. No `pip install`: just clone the repo and run from its folder.

```
git clone https://github.com/kunal-martech/llms-txt-kit
cd llms-txt-kit

python3 -m llms_txt_kit validate llms.txt
python3 -m llms_txt_kit validate https://example.com/llms.txt --check-links
python3 -m llms_txt_kit generate --sitemap https://example.com/sitemap.xml -o llms.txt
python3 -m llms_txt_kit generate --sitemap https://example.com/sitemap.xml --section-map blog=Articles --section-map docs=Documentation
```

`--check-links` visits each link in the file to see if it works. Without it, the validator never touches the network for local files.

## The generator is polite

- At most 2 requests at a time.
- Respects `robots.txt`.
- Timeouts and size caps on every download.
- Refuses private network addresses (localhost, 192.168.x.x and similar).

## The draft needs a human edit

The generator only knows your page titles and meta descriptions, so the draft is only as good as those. Remove low-value pages, reorder by importance, write a real summary, and rerun the validator before publishing. It does not create `llms-full.txt`.

## Rules

Each finding has a stable ID. Full catalogue and thresholds: [docs/architecture.md](docs/architecture.md).

| ID | Meaning |
|----|---------|
| E001 | File is empty |
| E002 | No H1 title (the only required element) |
| E003 | Content before the H1 |
| E004 | More than one H1 |
| E005 | List item in a section is not `[name](url)` with optional `: notes` |
| E006 | Link with empty name or URL |
| E007 | Bad `Base URL:` line (not absolute http(s), has `?` or `#`, or after the first H2) |
| E008 | Unsafe link scheme (`javascript:`, `data:`, `file:`, `vbscript:`) |
| W101-W108 | Warnings: missing or misplaced summary, no links, empty section, duplicate URL, unresolvable relative links, file over 50 KB, text after a list |
| W109-W118 | Mostly notes and small warnings: link without notes, `Optional` section, external host, `http://` link, overlong summary or title, text after a link without a colon, repeated `Base URL:`, placeholder text such as TODO, misspelled `Base URL:` line |
| W115 | Text after a link without a colon (notes must follow `:`) |
| W116 | More than one `Base URL:` line (only the first is used) |
| W117 | Placeholder text (`TODO`, `TBD`, `FIXME`, `lorem ipsum`) left in title, summary or link notes |
| W118 | A line like `base url:` that is not spelled exactly `Base URL:` (ignored) |
| N201-N205 | Link-check results (CLI with `--check-links` only) |

Limits such as 50 KB, 500-character summary and 80-character title are this tool's own heuristics, not part of the spec, and the messages say so.

## Exit codes

- `0` no errors
- `1` errors found (or warnings too with `--strict`)
- `2` usage problem or the input could not be read

## Privacy

The browser page makes no network requests at all: no analytics, no fonts, no fetches. A strict Content-Security-Policy in the page blocks them, and a test checks this.

## Limitations

- Checks format against the v2.1 proposal; it cannot tell you whether any AI product will read your file.
- The browser page does not know where your file is hosted, so relative links need a `Base URL:` line.
- Spec revisions may outdate rules; v2.1 changed Base URL and `Optional` handling within months.
- Generator quality depends on your page titles and meta descriptions. The generator reads raw HTML and does not run JavaScript, so pages built in the browser have no title or description to read: they get a `TODO: add description` line and are listed in the review checklist.
- Section names come from the first URL folder, with language/locale folders (`en`, `en-us`), `index`, `www` and page numbers skipped. A two-letter folder that is not a language (for example `/ai/`) is skipped too; use `--section-map ai=AI` to name it.
- DNS lookups are cut off after `--timeout` seconds (default 10) and that URL is skipped. The abandoned lookup keeps running in the background until the operating system gives up.
- The browser page shows at most 500 findings per severity (counts stay exact), because rendering hundreds of thousands froze the tab.
- The browser test needs Playwright and Chromium; it is skipped where they are not installed.

## Measured results

- Measured on 23 Dec 2026 on the author's Mac.
- Test suite: 108 automated tests. On Python 3.14.2 all 108 pass (about 17 seconds); on Python 3.9.6 (no Playwright) 102 pass and 6 browser tests are skipped (about 14 seconds). All tests are offline (local fixtures and local test web servers).
- Browser page tested in headless Chromium via Playwright (served over HTTP from `docs/`): sample renders, no console errors or failed requests, no requests beyond the page's own files, 3 MB single lines finish in under 10 seconds. A test with 200,000 findings took 38 seconds before the 500-finding cap and 1.2 seconds after.
- The browser validator and the CLI give identical findings (rule, line, message, fix) on every test fixture, checked by an automated parity test using Node.js.
- Live check on one public site: `python3 -m llms_txt_kit validate https://llmstxt.org/llms.txt --check-links` (Python 3.9.6) reported 0 errors, 0 warnings, 0 notes. The file lists 3 links.
- A pre-release review (customer, developer and spec-accuracy viewpoints) found 1 high-severity issue (robots.txt wildcard rules were not honoured) and 2 medium issues (a sitemap encoding trick could bypass the XML entity guard; the browser validator could freeze on extremely long lines). All three were fixed and have regression tests.

Why the kit is built this way: see [docs/decisions.md](docs/decisions.md).

## License

MIT, see [LICENSE](LICENSE).
