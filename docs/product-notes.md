# Product notes

PM-style notes on why llms-txt-kit exists and what was deliberately left out.

## Problem

Site owners who want to publish an `llms.txt` file have a spec that changed within months (v2.1 reworked Base URL and `Optional` handling), no feedback on whether their file is well-formed, and tedious manual work to draft it from a large site. Mistakes are silent: nothing breaks, the file is simply less useful.

## Users

- **Marketers** running company sites, who are comfortable with a browser but not a terminal: need a paste-and-check page and plain-English fixes.
- **Docs teams**: need a CLI they can run in CI to catch regressions in a generated file.
- **Agencies** managing many client sites: need repeatable drafts from sitemaps and a consistent check before delivery.

## Jobs to be done

1. When I publish an llms.txt, tell me whether it follows the spec so I do not ship something malformed.
2. When I start from nothing, give me a draft from my sitemap so I am editing, not writing from scratch.
3. When the spec changes, tell me what in my file is now off.
4. When I hand this to a client, show proof it is safe: no data sent anywhere.

## Scope decisions and non-goals

- **No `llms-full.txt`.** It is not in the v2.1 proposal; output size and quality control are separate problems.
- **No robots bypass.** The generator respects `robots.txt`, limits concurrency to 2, and refuses private addresses. Fewer pages in a draft is acceptable; being an impolite crawler is not.
- **No hosted backend.** No server means no cost, no uptime burden, no data handling.
- **Paste-only browser page.** The page cannot fetch URLs, which keeps it fully private and lets a strict CSP forbid all network access. Link checking and URL fetching live in the CLI.
- **Rules cite the spec; heuristics are labelled.** Limits like 50 KB are tool choices and messages say so.
- **No claims about outcomes.** The kit checks format; it does not promise AI visibility.

## Key risks

| Risk | Why it matters | Mitigation |
|------|----------------|------------|
| Spec churn | v2.1 changed Base URL and `Optional` semantics within months | Stable rule IDs, rules tied to a named spec version, spec snapshot used for review |
| Low or uncertain consumer adoption | Google says AI search features need no such file; support elsewhere is mostly undocumented | README leads with the evidence; positioned as a cheap, low-risk aid, not a lever |
| Generator drafts only as good as titles and meta descriptions | Weak source metadata gives a weak draft | Label output as a draft needing a human edit; validator runs on it |
| Politeness and safety of crawling | A careless crawler harms sites | Concurrency cap, robots.txt, timeouts, size caps, private-address refusal |

## Success metrics (definitions only; no values claimed)

- **Activation:** share of first-time users who validate a file and get zero errors in the same session (browser page: validate clicks that end with 0 errors; requires opt-in measurement if ever added, since the page sends nothing today).
- **Fix rate:** proportion of findings that disappear on the next validation of the same file.
- **Draft edit distance:** how much of a generated file survives into the published file.
- **Rule precision:** reported false positives per 100 validated real-world files, from issues filed.
- **Repo health:** stars, issues opened versus closed, time to update rules after a spec revision.

## Alternatives considered

- **CMS plugins** that generate the file automatically, such as WordPress plugins like Yoast, and docs platforms such as Mintlify and GitBook (both named in the spec's integrations list). Good if you are on that platform; they do not help with hand-built sites or validate arbitrary files.
- **Hand-writing the file.** Fine for small sites; error-prone for large ones.
- **Doing nothing.** A legitimate choice given the adoption evidence; this kit lowers the cost of the experiment rather than arguing for it.

## Next steps

- Re-check rules against each spec revision and bump the pinned version.
- Add an opt-in CI snippet (GitHub Action) for docs teams.
- Add a rule for the `rel="describedby"` / `rel="alternate"` discoverability links from v2.
- Gather real-world files to measure rule precision.
- Revisit scope if credible evidence of AI product consumption appears.

## Measured results

- Measured on 23 Dec 2026 on the author's Mac.
- Test suite: 108 automated tests. On Python 3.14.2 all 108 pass; on Python 3.9.6 (no Playwright) 102 pass and 6 browser tests are skipped. All tests are offline (local fixtures and local test web servers). Details in the README "Measured results".
- The browser validator and the CLI give identical findings (rule, line, message, fix) on every test fixture, checked by an automated parity test using Node.js.
- Live check on one public site: `python3 -m llms_txt_kit validate https://llmstxt.org/llms.txt --check-links` (Python 3.9.6) reported 0 errors, 0 warnings, 0 notes. The file lists 3 links.
- A pre-release review (customer, developer and spec-accuracy viewpoints) found 1 high-severity issue (robots.txt wildcard rules were not honoured) and 2 medium issues (a sitemap encoding trick could bypass the XML entity guard; the browser validator could freeze on extremely long lines). All three were fixed and have regression tests.
