"""Command-line interface: ``llms-txt-kit validate`` and ``llms-txt-kit generate``.

Exit codes: 0 no errors, 1 errors found (or warnings with --strict),
2 usage problem or the input could not be read.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional

from . import __version__
from .generator import GeneratorError, generate_full, parse_section_map
from .linkcheck import check_links
from .net import FetchError, RobotsBlockedError, RobotsUnreadableError, SafeFetcher
from .validator import validate_text

_SEV_ORDER = {"error": 0, "warning": 1, "info": 2}


class _CliError(Exception):
    """Expected failure: print the message, exit 2."""


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


def _plural(n: int, word: str, plural: Optional[str] = None) -> str:
    return "%d %s" % (n, word if n == 1 else (plural or word + "s"))


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="llms-txt-kit",
        description="Validate or generate an llms.txt file (llmstxt.org spec v2.1).")
    p.add_argument("--version", action="version", version="llms-txt-kit " + __version__)
    sub = p.add_subparsers(dest="command", metavar="{validate,generate}")

    v = sub.add_parser("validate", help="check an llms.txt file, URL, or stdin (-)")
    v.add_argument("source", help="file path, http(s) URL, or - for stdin")
    v.add_argument("--check-links", action="store_true",
                   help="also request every link (slow; robots.txt respected)")
    v.add_argument("--json", action="store_true", help="print the report as JSON")
    v.add_argument("--strict", action="store_true", help="exit 1 on warnings as well as errors")
    v.add_argument("--timeout", type=float, default=10.0, help="network timeout in seconds (default 10)")
    v.add_argument("--allow-private", action="store_true",
                   help="TESTING ONLY: allow localhost/private addresses (turns off the "
                        "protection against fetching internal hosts)")

    g = sub.add_parser("generate", help="draft an llms.txt from a sitemap or URL list")
    src = g.add_mutually_exclusive_group(required=True)
    src.add_argument("--sitemap", metavar="URL", help="sitemap.xml or sitemap index URL")
    src.add_argument("--urls", metavar="FILE", help="text file with one URL per line (- for stdin)")
    g.add_argument("-o", "--output", metavar="FILE", help="write here instead of stdout")
    g.add_argument("--force", action="store_true", help="overwrite the output file if it exists")
    g.add_argument("--max-pages", type=int, default=100, help="most pages to examine (default 100)")
    g.add_argument("--site-name", help="H1 title (default: taken from the homepage)")
    g.add_argument("--summary", help="blockquote summary (default: homepage meta description)")
    g.add_argument("--section-map", action="append", default=[], metavar="PATH=NAME",
                   help="name the section for a URL path, e.g. blog=Articles (repeatable)")
    g.add_argument("--delay", type=float, default=0.5,
                   help="minimum seconds between requests to one host (default 0.5)")
    g.add_argument("--timeout", type=float, default=10.0, help="network timeout in seconds (default 10)")
    g.add_argument("--allow-private", action="store_true",
                   help="TESTING ONLY: allow localhost/private addresses (turns off the "
                        "protection against fetching internal hosts)")
    return p


# ----------------------------------------------------------------- validate
def _load_source(src: str, args) -> "tuple[str, Optional[str]]":
    """Return (text, source_url)."""
    if src == "-":
        data = sys.stdin.buffer.read()
        return data.decode("utf-8", "replace"), None
    if src.lower().startswith(("http://", "https://")):
        fetcher = SafeFetcher(timeout=args.timeout, allow_private=args.allow_private, delay=0.0)
        try:
            res = fetcher.fetch(src)
        except RobotsUnreadableError as exc:
            raise _CliError(str(exc))
        except RobotsBlockedError:
            raise _CliError("robots.txt on that site disallows fetching %s. This tool respects "
                            "robots.txt; save the file locally and validate the copy." % src)
        except FetchError as exc:
            raise _CliError("could not fetch %s: %s" % (src, exc))
        if res.status >= 400:
            raise _CliError("%s returned HTTP %d" % (src, res.status))
        if res.truncated:
            _err("note: file is larger than %d bytes; only the first part was validated." % fetcher.max_bytes)
        return res.body.decode("utf-8", "replace"), res.final_url
    try:
        with open(src, "rb") as fh:
            return fh.read().decode("utf-8", "replace"), None
    except OSError as exc:
        raise _CliError("cannot read %s: %s" % (src, exc.strerror or exc))


def _print_report(report) -> None:
    groups = (("error", "Errors"), ("warning", "Warnings"), ("info", "Notes"))
    findings = sorted(report.findings, key=lambda f: (_SEV_ORDER.get(f.severity, 3), f.line or 0))
    for sev, label in groups:
        items = [f for f in findings if f.severity == sev]
        if not items:
            continue
        print("%s (%d)" % (label, len(items)))
        for f in items:
            where = "line %d" % f.line if f.line else "file  "
            print("  %s  %s  %s" % (where, f.rule, f.message))
            print("      Fix: %s" % f.fix)
        print()
    print("%s, %s, %s" % (_plural(len(report.errors()), "error"),
                          _plural(len(report.warnings()), "warning"),
                          _plural(len(report.infos()), "note")))


def _cmd_validate(args) -> int:
    if args.timeout <= 0:
        raise _CliError("--timeout must be positive")
    text, source_url = _load_source(args.source, args)
    report = validate_text(text, source="<stdin>" if args.source == "-" else args.source,
                           source_url=source_url)
    note = None
    checked_msg = None
    if args.check_links:
        fetcher = SafeFetcher(timeout=args.timeout, allow_private=args.allow_private)
        checked, rest = check_links(report.document, report, fetcher, source_url=source_url)
        checked_msg = "Checked %s (2 at a time)." % _plural(checked, "link")
        if rest:
            note = "note: checked the first %d links; %d more were not checked." % (checked, rest)
    if args.json:
        d = report.to_dict()
        d["findings"] = sorted(d["findings"], key=lambda f: (_SEV_ORDER.get(f["severity"], 3), f["line"] or 0))
        d["counts"] = {"errors": len(report.errors()), "warnings": len(report.warnings()),
                       "info": len(report.infos())}
        d["ok"] = report.ok()
        print(json.dumps(d, indent=2, ensure_ascii=False))
    else:
        _print_report(report)
        if checked_msg:
            print(checked_msg)
    if checked_msg and args.json:
        _err(checked_msg)
    if note:
        _err(note)
    if report.errors() or (args.strict and report.warnings()):
        return 1
    return 0


# ----------------------------------------------------------------- generate
def _cmd_generate(args) -> int:
    if args.max_pages < 1:
        raise _CliError("--max-pages must be at least 1")
    if args.timeout <= 0 or args.delay < 0:
        raise _CliError("--timeout must be positive and --delay cannot be negative")
    if args.output and os.path.exists(args.output) and not args.force:
        raise _CliError("%s already exists; use --force to overwrite it" % args.output)
    urls = None
    if args.urls:
        try:
            if args.urls == "-":
                raw = sys.stdin.read()
            else:
                with open(args.urls, "r", encoding="utf-8", errors="replace") as fh:
                    raw = fh.read()
        except OSError as exc:
            raise _CliError("cannot read %s: %s" % (args.urls, exc.strerror or exc))
        urls = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if not urls:
            raise _CliError("%s contains no URLs" % args.urls)
    fetcher = SafeFetcher(timeout=args.timeout, allow_private=args.allow_private, delay=args.delay)
    result = generate_full(sitemap_url=args.sitemap, urls=urls, fetcher=fetcher,
                           max_pages=args.max_pages, site_name=args.site_name,
                           summary=args.summary, section_map=parse_section_map(args.section_map),
                           progress=lambda m: _err(m))
    if args.output:
        try:
            with open(args.output, "w" if args.force else "x", encoding="utf-8", newline="\n") as fh:
                fh.write(result.text)
        except FileExistsError:
            raise _CliError("%s already exists; use --force to overwrite it" % args.output)
        except OSError as exc:
            raise _CliError("cannot write %s: %s" % (args.output, exc.strerror or exc))
        _err("wrote %s (%d pages listed)" % (args.output, len(result.pages)))
    else:
        sys.stdout.write(result.text)
    if result.review:
        _err("")
        _err("Review checklist (not part of the file):")
        for item in result.review:
            _err(("- " + item) if not item.startswith("  ") else item)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if not args.command:
        parser.print_usage(sys.stderr)
        return 2
    try:
        if args.command == "validate":
            return _cmd_validate(args)
        return _cmd_generate(args)
    except (_CliError, GeneratorError, FetchError) as exc:
        _err("error: %s" % exc)
        return 2
    except KeyboardInterrupt:
        _err("interrupted")
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
