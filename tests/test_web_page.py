"""Static safety scan of docs/ and JS/Python parity check for the browser validator."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
FIXTURES = ROOT / "tests" / "fixtures"
EXPECTED = FIXTURES / "expected.json"

FORBIDDEN_CODE = [
    r"\bfetch\s*\(", r"XMLHttpRequest", r"\bWebSocket\b", r"sendBeacon", r"EventSource",
    r"\bimport\s*\(", r"\.innerHTML", r"\.outerHTML", r"insertAdjacentHTML",
    r"document\.write", r"\bimportScripts\b", r"\bnavigator\.serviceWorker\b",
]


def web_files(patterns):
    return [p for pat in patterns for p in sorted(DOCS.glob(pat))]


class StaticScan(unittest.TestCase):
    def test_files_exist(self):
        for name in ("index.html", "validator.js", "app.js", ".nojekyll"):
            self.assertTrue((DOCS / name).exists(), name)

    def test_no_network_or_unsafe_dom_apis(self):
        for path in web_files(["*.js", "*.html"]):
            text = path.read_text(encoding="utf-8")
            for pat in FORBIDDEN_CODE:
                self.assertIsNone(re.search(pat, text), "%s matches %s" % (path.name, pat))

    def test_no_external_resources(self):
        for path in web_files(["*.html"]):
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"<(\w+)\b([^>]*)>", text):
                tag, attrs = m.group(1).lower(), m.group(2)
                for am in re.finditer(r"\b(src|href|action|srcset|poster|data)\s*=\s*[\"']([^\"']*)[\"']", attrs):
                    name, val = am.group(1).lower(), am.group(2)
                    external = re.match(r"(?i)(https?:)?//", val) is not None
                    if tag == "a" and name == "href":
                        continue  # navigation links are allowed
                    self.assertFalse(external, "external %s on <%s>: %s" % (name, tag, val))
                    if tag == "script":
                        self.assertIn(val, ("validator.js", "app.js"))
            self.assertNotIn("@import", text)
            self.assertNotRegex(text, r"url\(\s*[\"']?(https?:)?//")
            self.assertEqual(len(re.findall(r"<script\b(?![^>]*\bsrc=)", text)), 0, "inline script")

    def test_csp_present(self):
        text = (DOCS / "index.html").read_text(encoding="utf-8")
        m = re.search(r'http-equiv="Content-Security-Policy"\s+content="([^"]*)"', text)
        self.assertIsNotNone(m)
        csp = m.group(1)
        for part in ("default-src 'none'", "script-src 'self'", "base-uri 'none'", "form-action 'none'"):
            self.assertIn(part, csp)


JS_RUNNER = r"""
const fs = require('fs'), path = require('path');
const v = require(process.argv[1]);
const dir = process.argv[2];
const expected = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const out = {};
for (const name of Object.keys(expected)) {
  const file = path.join(dir, name);
  const text = fs.readFileSync(file, 'utf8');
  const r = v.validate(text);
  out[name] = r.findings.map(f => [f.rule, f.severity]);
}
process.stdout.write(JSON.stringify(out));
"""


def _ids(entry, key):
    val = entry.get(key, [])
    return sorted(set(val))


@unittest.skipUnless(shutil.which("node") and EXPECTED.exists(), "node or expected.json missing")
class JsParity(unittest.TestCase):
    def test_fixtures_match_expected(self):
        expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
        proc = subprocess.run(
            ["node", "-e", JS_RUNNER, str(DOCS / "validator.js"), str(FIXTURES), str(EXPECTED)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout)
        self.assertTrue(got)
        for name, exp in expected.items():
            errors = sorted({r for r, s in got[name] if s == "error"})
            others = sorted({r for r, s in got[name] if s != "error"})
            self.assertEqual(errors, _ids(exp, "errors"), "errors differ for %s" % name)
            self.assertEqual(others, sorted(set(_ids(exp, "warnings_and_info")) | set(_ids(exp, "warnings")) | set(_ids(exp, "info"))),
                             "warnings/info differ for %s" % name)


JS_FULL = r"""
const fs = require('fs'), path = require('path');
const v = require(process.argv[1]);
const dir = process.argv[2];
const out = {};
for (const name of fs.readdirSync(dir).filter(n => n.endsWith('.txt'))) {
  const r = v.validate(fs.readFileSync(path.join(dir, name), 'utf8'));
  out[name] = r.findings.map(f => [f.rule, f.severity, f.line, f.message, f.fix]);
}
process.stdout.write(JSON.stringify(out));
"""

JS_SLOW = r"""
const v = require(process.argv[1]);
const t0 = Date.now();
const r = v.validate("# T\n## D\n- [a](b" + " ".repeat(50000) + "x\n");
const r2 = v.validate("# T\n## D\n- [a](" + " ".repeat(50000) + "x\n- [b](c" + " ".repeat(3000) + "x\nBase URL:" + " ".repeat(50000) + "x\n");
process.stdout.write(JSON.stringify({ms: Date.now() - t0, rules: r.findings.map(f => f.rule)}));
"""


@unittest.skipUnless(shutil.which("node"), "node missing")
class JsFullParityAndSpeed(unittest.TestCase):
    def test_identical_findings_to_python(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from llms_txt_kit.validator import validate_text
        proc = subprocess.run(["node", "-e", JS_FULL, str(DOCS / "validator.js"), str(FIXTURES)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout)
        for name, items in got.items():
            text = (FIXTURES / name).read_bytes().decode("utf-8")
            want = [[f.rule, f.severity, f.line, f.message, f.fix] for f in validate_text(text).findings]
            self.assertEqual(items, want, name)

    def test_long_whitespace_is_fast(self):
        proc = subprocess.run(["node", "-e", JS_SLOW, str(DOCS / "validator.js")],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertLess(res["ms"], 1000)
        self.assertIn("E005", res["rules"])


if __name__ == "__main__":
    unittest.main()
