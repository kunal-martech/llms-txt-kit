from __future__ import annotations

import os
import unittest

from llms_txt_kit.parser import parse

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    with open(os.path.join(FIX, name), "rb") as fh:
        return fh.read().decode("utf-8")


class ParserTests(unittest.TestCase):
    def test_minimal(self):
        d = parse(fixture("valid_minimal.txt"))
        self.assertEqual(d.title, "Acme")
        self.assertEqual(d.title_line, 1)
        self.assertEqual(d.sections, [])
        self.assertIsNone(d.summary)

    def test_full_structure(self):
        d = parse(fixture("valid_full.txt"))
        self.assertEqual(d.title, "Acme Docs")
        self.assertTrue(d.summary.startswith("Acme makes widgets"))
        self.assertEqual(d.base_url, "https://docs.acme.example/v1/")
        self.assertEqual([s.title for s in d.sections], ["Guides", "Reference"])
        self.assertEqual(d.sections[0].summary, "Start here if you are new.")
        self.assertIn("### Conventions", d.details)
        self.assertEqual(len(d.sections[0].links), 2)

    def test_code_fence_ignored(self):
        d = parse(fixture("valid_full.txt"))
        self.assertEqual(len(d.sections), 2)
        self.assertEqual(d.h1_lines, [1])
        self.assertIn("# not a heading", d.details)
        d2 = parse("# T\n\n~~~\n## nope\n- [x](y)\n~~~\n\n## Real\n\n- [a](b)\n")
        self.assertEqual([s.title for s in d2.sections], ["Real"])

    def test_link_variants(self):
        d = parse(fixture("valid_full.txt"))
        l = d.sections[1].links[1]
        self.assertEqual(l.url, "changelog notes.md")
        self.assertEqual(l.notes, "What changed in each version")
        self.assertEqual(l.section, "Reference")
        d2 = parse("# T\n## S\n- [a](u)\n* [b](v): n\n+ [c](w \"t\")\n1. [d](x): m\n")
        self.assertEqual([(l.url, l.notes) for l in d2.sections[0].links],
                         [("u", None), ("v", "n"), ("w", None), ("x", "m")])

    def test_no_colon_notes_lenient(self):
        d = parse("# T\n## S\n- [a](u) trailing words\n")
        self.assertEqual(len(d.sections[0].links), 1)
        self.assertIsNone(d.sections[0].links[0].notes)
        self.assertEqual(d.sections[0].bad_items, [])

    def test_bad_items_collected(self):
        d = parse(fixture("bad_list_item.txt"))
        self.assertEqual(len(d.sections[0].bad_items), 2)

    def test_bom_and_crlf(self):
        d = parse(fixture("bom.txt"))
        self.assertTrue(d.had_bom)
        self.assertEqual(d.title, "Title")
        c = parse(fixture("crlf.txt"))
        self.assertFalse(c.had_bom)
        self.assertEqual(c.title, "Title")
        self.assertEqual(c.base_url, "https://a.example/docs/")
        self.assertTrue(all("\r" not in ln for ln in c.lines))

    def test_base_url_invalid_and_late(self):
        d = parse(fixture("bad_base_url.txt"))
        self.assertIsNone(d.base_url)
        self.assertEqual(d.base_url_line, 5)
        self.assertEqual(d.base_url_raw, "example.com/docs")
        self.assertEqual(parse(fixture("late_base_url.txt")).late_base_url_lines, [7])

    def test_empty_input(self):
        d = parse("")
        self.assertIsNone(d.title)
        self.assertEqual(d.lines, [])


if __name__ == "__main__":
    unittest.main()
