from __future__ import annotations

import json
import os
import unittest

from llms_txt_kit.parser import parse
from llms_txt_kit.validator import resolve, validate_text

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    with open(os.path.join(FIX, name), "rb") as fh:
        return fh.read().decode("utf-8")


def rules(report, severity=None):
    return sorted({f.rule for f in report.findings if severity is None or f.severity == severity})


class ValidatorTests(unittest.TestCase):
    def test_spec_example_no_errors(self):
        r = validate_text(fixture("spec_example.txt"))
        self.assertTrue(r.ok())
        self.assertEqual(r.errors(), [])
        self.assertEqual(r.warnings(), [])

    def test_minimal_valid(self):
        r = validate_text(fixture("valid_minimal.txt"))
        self.assertTrue(r.ok())
        self.assertEqual(rules(r), ["W101", "W103"])

    def test_full_clean(self):
        self.assertEqual(rules(validate_text(fixture("valid_full.txt"))), [])

    def test_error_rules(self):
        cases = {
            "empty.txt": "E001", "no_h1.txt": "E002", "text_before_h1.txt": "E003",
            "two_h1.txt": "E004", "bad_list_item.txt": "E005", "empty_link.txt": "E006",
            "bad_base_url.txt": "E007", "late_base_url.txt": "E007", "js_link.txt": "E008",
        }
        for name, rule in cases.items():
            with self.subTest(name):
                r = validate_text(fixture(name))
                self.assertIn(rule, rules(r, "error"))
                self.assertFalse(r.ok())

    def test_js_link_all_unsafe_schemes(self):
        r = validate_text(fixture("js_link.txt"))
        self.assertEqual(len([f for f in r.findings if f.rule == "E008"]), 4)

    def test_warning_rules(self):
        cases = {
            "no_summary.txt": "W101", "summary_not_first.txt": "W102", "no_sections.txt": "W103",
            "empty_section.txt": "W104", "duplicates.txt": "W105", "relative_no_base.txt": "W106",
            "content_after_list.txt": "W108", "long_summary_title.txt": "W112",
            "url_title.txt": "W114",
        }
        for name, rule in cases.items():
            with self.subTest(name):
                r = validate_text(fixture(name))
                self.assertIn(rule, rules(r, "warning"))
                self.assertTrue(r.ok())

    def test_w107_size(self):
        r = validate_text(fixture("valid_full.txt"), max_bytes_warn=100)
        f = [x for x in r.findings if x.rule == "W107"]
        self.assertEqual(len(f), 1)
        self.assertIn("not a spec requirement", f[0].message)

    def test_info_rules(self):
        r = validate_text(fixture("http_external_nonotes.txt"))
        self.assertEqual(rules(r, "info"), ["W109", "W111", "W113"])
        self.assertEqual(rules(r, "warning"), ["W115"])
        o = validate_text(fixture("optional_section.txt"))
        self.assertEqual(rules(o, "info"), ["W110"])
        self.assertEqual(o.warnings(), [])

    def test_heuristics_say_so(self):
        r = validate_text(fixture("long_summary_title.txt"))
        for f in r.findings:
            if f.rule in ("W112", "W114"):
                self.assertIn("this tool's guideline, not a spec requirement", f.message)

    def test_w111_needs_known_host(self):
        t = "# T\n\n> s\n\n## D\n\n- [a](https://other.example/x.md): n\n"
        self.assertNotIn("W111", rules(validate_text(t)))
        r = validate_text(t, source_url="https://site.example/llms.txt")
        self.assertIn("W111", rules(r))

    def test_w106_cleared_by_source_url(self):
        t = fixture("relative_no_base.txt")
        self.assertIn("W106", rules(validate_text(t)))
        self.assertNotIn("W106", rules(validate_text(t, source_url="https://a.example/llms.txt")))

    def test_resolve(self):
        d = parse("# T\n\nBase URL: https://a.example/docs\n\n## S\n\n- [x](y)\n")
        self.assertEqual(resolve(d, "page.md", "https://other.example/llms.txt"), "https://a.example/docs/page.md")
        self.assertEqual(resolve(d, "https://z.example/q", None), "https://z.example/q")
        d2 = parse("# T\n")
        self.assertEqual(resolve(d2, "page.md", "https://s.example/a/llms.txt"), "https://s.example/a/page.md")
        self.assertIsNone(resolve(d2, "page.md", None))

    def test_findings_have_fix_and_sorted(self):
        for name in sorted(os.listdir(FIX)):
            if not name.endswith(".txt"):
                continue
            r = validate_text(fixture(name))
            lines = [f.line or 0 for f in r.findings]
            self.assertEqual(lines, sorted(lines), name)
            for f in r.findings:
                self.assertTrue(f.fix.strip() and f.message.strip(), (name, f.rule))
                self.assertIn(f.severity, ("error", "warning", "info"))

    def test_to_dict_json_safe(self):
        r = validate_text(fixture("http_external_nonotes.txt"), source="x.txt")
        d = json.loads(json.dumps(r.to_dict()))
        self.assertEqual(d["source"], "x.txt")
        self.assertTrue(d["ok"])
        self.assertEqual(d["counts"]["info"], 3)
        self.assertEqual(d["counts"]["warnings"], 1)

    def test_long_whitespace_fast_and_e005(self):
        import time
        t0 = time.time()
        r = validate_text("# T\n## D\n- [a](b" + " " * 50000 + "x\n")
        self.assertLess(time.time() - t0, 1.0)
        self.assertIn("E005", rules(r, "error"))
        self.assertIn("too long", r.errors()[0].message)
        t0 = time.time()
        validate_text("# T\n## D\n- [a](" + " " * 3000 + "x\n" + "Base URL:" + " " * 50000 + "x\n")
        self.assertLess(time.time() - t0, 1.0)

    def test_w115_trailing_text(self):
        r = validate_text(fixture("trailing_no_colon.txt"))
        f = [x for x in r.findings if x.rule == "W115"]
        self.assertEqual(len(f), 1)
        self.assertIn(": your words", f[0].fix)
        self.assertNotIn("W109", rules(r))

    def test_setext_title_detected(self):
        r = validate_text(fixture("setext_title.txt"))
        e = r.errors()[0]
        self.assertEqual(e.rule, "E002")
        self.assertIn("# Acme Docs", e.fix)
        self.assertEqual(e.line, 1)

    def test_base_url_w116_and_query(self):
        self.assertIn("W116", rules(validate_text(fixture("two_base_url.txt")), "warning"))
        for n in ("base_url_query.txt", "base_url_fragment.txt"):
            self.assertIn("E007", rules(validate_text(fixture(n)), "error"))

    def test_w118_near_miss_base_url(self):
        r = validate_text(fixture("near_base_url.txt"))
        self.assertIn("W118", rules(r, "warning"))
        self.assertIsNone(r.document.base_url)

    def test_indentation_and_closing_hashes(self):
        d = parse(fixture("indented_headings.txt"))
        self.assertEqual(d.title, "Acme Docs")
        self.assertEqual(d.sections[0].title, "Guides")
        self.assertEqual(len(d.sections[0].links), 1)
        self.assertEqual(len(d.sections), 1)  # 4-space "## ..." is not a heading
        r = validate_text(fixture("indented_title_4spaces.txt"))
        self.assertIn("E002", rules(r, "error"))

    def test_empty_item_message(self):
        r = validate_text(fixture("empty_item.txt"))
        e = [f for f in r.findings if f.rule == "E005"][0]
        self.assertIn("empty", e.message)
        self.assertNotIn("``", e.message)

    def test_w117_placeholders(self):
        r = validate_text(fixture("placeholder.txt"))
        w = [f for f in r.findings if f.rule == "W117"]
        self.assertEqual(sorted(f.line for f in w), [3, 7, 8])
        gen = validate_text("# T\n\n> TODO: one-sentence summary of what this site offers.\n")
        self.assertIn("W117", rules(gen))

    def test_bom_crlf_validate_clean(self):
        self.assertEqual(rules(validate_text(fixture("bom.txt"))), [])
        self.assertEqual(rules(validate_text(fixture("crlf.txt"))), [])

    def test_expected_json_matches_all_fixtures(self):
        with open(os.path.join(FIX, "expected.json"), encoding="utf-8") as fh:
            expected = json.load(fh)
        names = sorted(n for n in os.listdir(FIX) if n.endswith(".txt"))
        self.assertEqual(sorted(expected), names)
        for name in names:
            with self.subTest(name):
                r = validate_text(fixture(name), source="<pasted>")
                self.assertEqual(rules(r, "error"), expected[name]["errors"])
                got = sorted({f.rule for f in r.findings if f.severity != "error"})
                self.assertEqual(got, expected[name]["warnings_and_info"])


if __name__ == "__main__":
    unittest.main()
