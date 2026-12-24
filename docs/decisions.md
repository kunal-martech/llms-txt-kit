# Decision log: llms-txt-kit

Six product decisions behind this kit. Each one lists the problem, the options, the choice and the cost. Metrics are proposed. None has been measured, because no one outside the author has used the kit yet.

## 1. Follow spec v2.1 and treat `Optional` as a note

- **Context:** The llms.txt proposal changed within months. Version 1 gave a section named `Optional` a special meaning. Version 2 dropped it. A site owner cannot tell which rules are current.
- **Options considered:** (a) follow v1; (b) flag `Optional` sections as errors; (c) follow v2.1 and report `Optional` as a note.
- **Chosen:** Follow v2.1, with each rule tied to a stable ID. An `Optional` section gets the info-level finding W110. It is allowed, not a problem.
- **Why:** The spec still permits such a section as a plain convention. Calling it an error would be wrong.
- **Trade-off accepted:** Later spec revisions may outdate rules. The README says v2.1 changed Base URL and `Optional` handling within months. Limits such as 50 KB are the tool's own heuristics, and the messages say so.
- **How we'd measure it (proposed):** Time to update the rules after a spec revision. Reported false positives per 100 real files.
- **Evidence:** `docs/architecture.md` ("Spec summary" and "Rule catalogue"). README "Rules". Test using `tests/fixtures/optional_section.txt` in `tests/test_validator.py` (expects W110 as info).

## 2. Say plainly that no AI system is confirmed to use llms.txt

- **Context:** Many guides sell llms.txt as a visibility lever. The evidence does not support that. A tool that implied it would mislead its users.
- **Options considered:** (a) promote the file as a benefit; (b) say nothing about adoption; (c) lead with the evidence.
- **Chosen:** The README answers "Does anyone actually use llms.txt?" with dated sources. It cites a Google statement that no AI system currently uses it. It also notes Google's page saying no new machine-readable files are needed, and Lighthouse calling it "optional at the moment". The kit is framed as a cheap, low-risk aid, not a ranking lever.
- **Why:** Trust matters more than a stronger pitch. The kit checks format only and makes no claim about outcomes.
- **Trade-off accepted:** A weaker sales story. Some visitors may decide not to publish a file at all. The product notes call that a legitimate choice.
- **How we'd measure it (proposed):** Share of visitors who still validate a file after reading the section. Count of issues that expect visibility results.
- **Evidence:** README "Does anyone actually use llms.txt?" and "Limitations". `docs/product-notes.md` ("No claims about outcomes", "Alternatives considered").

## 3. Make the browser page paste-only, with no network calls

- **Context:** A marketer wants a quick check without a terminal. An agency must be able to show a client that the file is not sent anywhere.
- **Options considered:** (a) a hosted checker with a backend; (b) a page that fetches URLs; (c) a static page where the user pastes text.
- **Chosen:** Paste only. A strict Content-Security-Policy blocks all network requests. Fetching URLs and link checking stay in the command line tool.
- **Why:** No server means no cost, no uptime to run and no data to handle. The privacy claim can be tested.
- **Trade-off accepted:** The page cannot fetch a URL. It does not know where the file is hosted, so relative links need a `Base URL:` line. It shows at most 500 findings per severity, because 200,000 findings froze the tab for 38 seconds. Counts stay exact.
- **How we'd measure it (proposed):** The page sends nothing, so this needs an opt-in measure if ever added. The product notes define activation as validate clicks that end with zero errors.
- **Evidence:** README "Privacy" and "Measured results". Tests `test_no_network_or_unsafe_dom_apis`, `test_no_external_resources` and `test_csp_present` in `tests/test_web_page.py`. Git commit `d5d362d`.

## 4. Keep the JavaScript and Python validators identical

- **Context:** The browser page and the command line tool both validate. If they disagree, a user who checks in the browser and again in a CI job gets two answers.
- **Options considered:** (a) the browser calls a Python backend; (b) a separate JavaScript port with no link to the Python code; (c) a JavaScript port with a test that compares findings.
- **Chosen:** A JavaScript port in `docs/validator.js`. An automated test runs it under Node.js on every fixture. It requires the same rule, line, message and fix as Python.
- **Why:** The page stays static and private. The parity test catches drift.
- **Trade-off accepted:** Every rule change is made twice. The parser conventions must stay in step in both files.
- **How we'd measure it (proposed):** Number of fixtures where the two disagree (target: zero).
- **Evidence:** `docs/architecture.md` ("Parsing conventions"). README "Measured results". Tests `test_fixtures_match_expected` and `test_identical_findings_to_python` in `tests/test_web_page.py`.

## 5. Make the generator polite

- **Context:** The generator reads a sitemap and visits pages for titles and descriptions. A careless crawler can harm the site it reads.
- **Options considered:** (a) fetch as fast as possible; (b) offer a flag to ignore robots.txt; (c) keep it polite, with no bypass.
- **Chosen:** At most 2 requests at a time. It respects `robots.txt`. Every download has timeouts and size caps. Private network addresses are refused. There is no bypass flag.
- **Why:** A draft with fewer pages is acceptable. Being an impolite crawler is not. A pre-release review found one high-severity bug here: wildcard `robots.txt` rules were not honoured. It was fixed and has a regression test.
- **Trade-off accepted:** Slower drafts, and fewer pages when robots.txt blocks them. Sites built in the browser give no title or description, so those pages get "TODO: add description" and appear in the review list.
- **How we'd measure it (proposed):** Count of complaints from site owners about crawl load (target: zero). Share of sitemap URLs skipped by robots.txt.
- **Evidence:** README "The generator is polite" and "Measured results". `docs/product-notes.md` ("No robots bypass"). Tests `test_page_fetch_concurrency_is_at_most_two`, `test_wildcard_robots_skips_sitemap_urls` and `test_no_robots_bypass_flag` in `tests/test_generator.py` and `tests/test_cli.py`. Tests in `tests/test_net.py` for private addresses.

## 6. Present the generated file as a draft that needs a human edit

- **Context:** A site owner starting from nothing wants a draft to edit. But the generator only knows page titles and meta descriptions.
- **Options considered:** (a) publish the output as final; (b) mark it a draft and make gaps visible.
- **Chosen:** The output is a draft. Pages with no description get a `TODO: add description` line. Section names come from the first URL folder, with readable names and an override, `--section-map path=Name`. The validator flags leftover placeholder text (W117).
- **Why:** A draft with visible gaps is more honest than a file that looks finished. Running the validator on it closes the loop.
- **Trade-off accepted:** The user must still edit. The generator does not write `llms-full.txt` and does not write the summary for them.
- **How we'd measure it (proposed):** Draft edit distance: how much of a generated file survives into the published one. Fix rate between validations of the same file.
- **Evidence:** README "The draft needs a human edit" and "Limitations". `docs/product-notes.md` ("Success metrics"). Git commit `d5d362d`. Section naming and TODO tests in `tests/test_generator.py`.
