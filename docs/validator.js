/* llms.txt validator (offline rules): JavaScript port of llms_txt_kit.parser + validator.
 * Spec: llms.txt v2.1 (https://llmstxt.org). No dependencies, no network access.
 * Rule catalogue: docs/architecture.md. Keep in step with the Python implementation. */
(function (root) {
  'use strict';

  var HEURISTIC = "(this tool's guideline, not a spec requirement)";
  var SEV_RANK = { error: 0, warning: 1, info: 2 };
  var UNSAFE = ['javascript', 'data', 'file', 'vbscript'];

  var MAX_ITEM_LINE = 4000;
  var FENCE = /^ {0,3}(`{3,}|~{3,})/;
  var ITEM = /^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]+([\s\S]*))?$/;
  var BASE = /^Base URL:([\s\S]*)$/;
  var NEAR_BASE = /^[ \t]*base[ \t]+url[ \t]*:/i;
  var QUOTE = /^ {0,3}>/;
  var H1 = /^ {0,3}#[ \t]+([\s\S]*)$/;
  var H2 = /^ {0,3}##[ \t]+([\s\S]*)$/;
  var H3P = /^ {0,3}#{3,6}(?:[ \t]|$)/;
  var SETEXT = /^ {0,3}=+[ \t]*$/;
  var PLACEHOLDER = /(?:^|[^A-Za-z0-9_])(todo|tbd|fixme)(?![A-Za-z0-9_])|(lorem[ \t]+ipsum)/i;
  // Linear-time link regex: no adjacent/nested ambiguous quantifiers.
  var LINK = /^\[((?:\\[\s\S]|[^\]\\])*)\]\(\s*(?:(<[^>]*>|(?=[^\s)])(?:[^\s()<>]*\([^\s()]*\))*[^\s()<>]*)\s*(?:(?:"[^"]*"|'[^']*')\s*)?)?\)([\s\S]*)$/;

  // Same whitespace set as Python's str.strip(); manual loops keep it linear-time.
  function isWs(c) {
    return c === 32 || (c >= 9 && c <= 13) || (c >= 0x1c && c <= 0x1f) || c === 0x85 || c === 0xa0 ||
      c === 0x1680 || (c >= 0x2000 && c <= 0x200a) || c === 0x2028 || c === 0x2029 || c === 0x202f ||
      c === 0x205f || c === 0x3000;
  }
  function pyStrip(s) {
    var i = 0, j = s.length;
    while (i < j && isWs(s.charCodeAt(i))) i++;
    while (j > i && isWs(s.charCodeAt(j - 1))) j--;
    return s.slice(i, j);
  }

  function headingText(rest) {
    var t = pyStrip(rest);
    var j = t.length;
    while (j > 0 && t.charAt(j - 1) === '#') j--;
    if (j !== t.length && (j === 0 || t.charAt(j - 1) === ' ' || t.charAt(j - 1) === '\t')) t = pyStrip(t.slice(0, j));
    return t;
  }

  function parseLinkItem(content, line, section) {
    var m = LINK.exec(pyStrip(content));
    if (!m) return null;
    var name = pyStrip(m[1]);
    var url = pyStrip(m[2] || '');
    if (url.charAt(0) === '<' && url.charAt(url.length - 1) === '>') url = pyStrip(url.slice(1, -1));
    var rest = pyStrip(m[3]);
    var notes = null, trailing = false;
    if (rest.charAt(0) === ':') notes = pyStrip(rest.slice(1)) || null;
    else if (rest) trailing = true;
    return { name: name, url: url, notes: notes, line: line, section: section, trailing: trailing };
  }

  function parseUrl(v) {
    try { return new URL(v); } catch (e) { return null; }
  }

  function normaliseBase(value) {
    var v = pyStrip(value);
    if (v.charAt(0) === '<' && v.charAt(v.length - 1) === '>') v = pyStrip(v.slice(1, -1));
    if (!v || /\s/.test(v) || v.indexOf('?') >= 0 || v.indexOf('#') >= 0) return null;
    var u = parseUrl(v);
    if (!u || (u.protocol !== 'http:' && u.protocol !== 'https:') || !u.hostname) return null;
    return /\/$/.test(v) ? v : v + '/';
  }

  function parse(text) {
    var hadBom = text.charAt(0) === '﻿';
    if (hadBom) text = text.slice(1);
    var lines = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n');
    if (lines.length && lines[lines.length - 1] === '') lines.pop();

    var doc = {
      title: null, title_line: null, summary: null, summary_line: null,
      base_url: null, base_url_line: null, details: '', sections: [],
      had_bom: hadBom, lines: lines,
      h1_lines: [], pre_h1_line: null, summary_is_first: false,
      base_url_raw: null, late_base_url_lines: [], extra_base_url_lines: [],
      near_base_url_lines: [], setext_h1_line: null
    };
    var mode = 'pre', cur = null, fence = null;
    var body = [], summaryParts = [], summaryState = 0, firstKind = null;
    var curPlain = false;

    for (var idx = 0; idx < lines.length; idx++) {
      var line = lines[idx], n = idx + 1;
      var prevPlain = curPlain;
      curPlain = false;
      var preContent = doc.title === null && pyStrip(line) !== '';
      var m;

      if (fence !== null) {
        m = FENCE.exec(line);
        if (m && m[1].charAt(0) === fence.ch && m[1].length >= fence.len && pyStrip(line) === m[1]) fence = null;
        if (mode === 'top') body.push(line);
        continue;
      }
      m = FENCE.exec(line);
      if (m) {
        fence = { ch: m[1].charAt(0), len: m[1].length };
        if (preContent && doc.pre_h1_line === null) doc.pre_h1_line = n;
        if (mode === 'top') {
          body.push(line);
          if (summaryState === 1) summaryState = 2;
          if (firstKind === null) firstKind = 'other';
        }
        continue;
      }
      curPlain = pyStrip(line) !== '';

      if (doc.title === null && doc.setext_h1_line === null && prevPlain && SETEXT.test(line) &&
          '#>-*+'.indexOf(lines[idx - 1].replace(/^[ \t\n\r\f\v]+/, '').charAt(0) || ' ') < 0) {
        doc.setext_h1_line = n - 1;
      }

      var hm = H1.exec(line);
      if (hm && headingText(hm[1])) {
        doc.h1_lines.push(n);
        if (doc.title === null) {
          doc.title = headingText(hm[1]);
          doc.title_line = n;
          if (mode === 'pre') mode = 'top';
        }
        continue;
      }

      hm = H2.exec(line);
      if (hm && headingText(hm[1])) {
        if (preContent && doc.pre_h1_line === null) doc.pre_h1_line = n;
        cur = { title: headingText(hm[1]), line: n, links: [], summary: '', other_lines: [],
                bad_items: [], first_item_line: null, long_items: [], heading_lines: [] };
        doc.sections.push(cur);
        mode = 'section';
        continue;
      }

      if (mode === 'pre') {
        if (preContent && doc.pre_h1_line === null) doc.pre_h1_line = n;
        continue;
      }

      if (mode === 'top') {
        if (pyStrip(line) === '') {
          body.push(line);
          if (summaryState === 1) summaryState = 2;
          continue;
        }
        var bm = BASE.exec(line);
        if (bm) {
          if (doc.base_url_line === null) {
            doc.base_url_line = n;
            doc.base_url_raw = pyStrip(bm[1]);
            doc.base_url = normaliseBase(bm[1]);
          } else doc.extra_base_url_lines.push(n);
          continue;
        }
        if (NEAR_BASE.test(line)) doc.near_base_url_lines.push(n);
        var isQuote = QUOTE.test(line);
        if (firstKind === null) firstKind = isQuote ? 'bq' : 'other';
        if (isQuote && summaryState < 2) {
          if (summaryState === 0) doc.summary_line = n;
          summaryState = 1;
          summaryParts.push(pyStrip(line.replace(/^ {0,3}>[ \t]?/, '')));
          continue;
        }
        if (summaryState === 1) summaryState = 2;
        body.push(line);
        continue;
      }

      // section mode
      if (pyStrip(line) === '') continue;
      var im = ITEM.exec(line);
      if (im) {
        if (preContent && doc.pre_h1_line === null) doc.pre_h1_line = n;
        if (cur.first_item_line === null) cur.first_item_line = n;
        var content = pyStrip(im[1] || '');
        if (line.length > MAX_ITEM_LINE) {
          cur.long_items.push(n);
          cur.bad_items.push([n, content.slice(0, 200)]);
          continue;
        }
        var link = parseLinkItem(content, n, cur.title);
        if (link !== null) cur.links.push(link);
        else cur.bad_items.push([n, content]);
        continue;
      }
      if (BASE.test(line)) { doc.late_base_url_lines.push(n); continue; }
      var isHeading = H3P.test(line);
      if (!isHeading && cur.first_item_line !== null && (line.indexOf('  ') === 0 || line.indexOf('\t') === 0)) continue;
      if (preContent && doc.pre_h1_line === null) doc.pre_h1_line = n;
      cur.other_lines.push([n, pyStrip(line)]);
      if (isHeading) cur.heading_lines.push(n);
    }

    if (summaryParts.length) {
      doc.summary = pyStrip(summaryParts.filter(function (p) { return p; }).join(' '));
    }
    doc.summary_is_first = firstKind === 'bq';
    doc.details = body.join('\n').replace(/^\n+|\n+$/g, '');
    doc.sections.forEach(function (s) {
      var limit = s.first_item_line !== null ? s.first_item_line : 1e9;
      s.summary = s.other_lines.filter(function (o) { return o[0] < limit && s.heading_lines.indexOf(o[0]) < 0; })
        .map(function (o) { return o[1]; }).join(' ');
    });
    return doc;
  }

  function scheme(url) {
    var cleaned = url.replace(/[\u0000- ]/g, '').toLowerCase();
    var m = /^([a-z][a-z0-9+.\-]*):/.exec(cleaned);
    return m ? m[1] : null;
  }

  function resolve(doc, url, sourceUrl) {
    url = pyStrip(url || '');
    if (!url) return null;
    if (scheme(url)) return url;
    var base = doc.base_url || sourceUrl;
    if (!base) return null;
    try { return new URL(url, base).href; } catch (e) { return null; }
  }

  function hostOf(url) {
    if (!url) return null;
    var u = parseUrl(url);
    if (!u || !u.hostname) return null;
    var h = u.hostname.toLowerCase();
    return h.indexOf('www.') === 0 ? h.slice(4) : h;
  }

  function dupKey(url) {
    var u = parseUrl(url);
    if (!u || !/^[a-z][a-z0-9+.\-]*:/i.test(url)) {
      return url.split('#')[0].replace(/\/+$/, '');
    }
    var path = u.pathname.replace(/\/+$/, '');
    return u.protocol.toLowerCase() + '//' + u.host.toLowerCase() + path + u.search;
  }

  function short(text, n) {
    n = n || 60;
    text = pyStrip(text);
    return text.length <= n ? text : text.slice(0, n - 1) + '...';
  }

  function byteLength(text) {
    if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text).length;
    return Buffer.byteLength(text, 'utf8');
  }

  function validate(text, opts) {
    opts = opts || {};
    var maxBytesWarn = opts.maxBytesWarn || 50000;
    var sourceUrl = null; // the page never fetches anything
    text = String(text == null ? '' : text);
    var doc = parse(text);
    var out = [];
    function add(rule, sev, msg, fix, line) {
      out.push({ rule: rule, severity: sev, message: msg, fix: fix, line: line == null ? null : line });
    }

    if (pyStrip(text.replace(/﻿/g, '')) === '') {
      add('E001', 'error', 'The file is empty.',
        'Add at least a first line like `# Acme Docs` (your site or project name).');
      return { findings: out, document: doc };
    }

    function placeholder(value, line, where) {
      var pm = PLACEHOLDER.exec(value || '');
      if (pm) {
        add('W117', 'warning', 'Placeholder text (`' + (pm[1] || pm[2]).toUpperCase() + '`) is still in the ' + where + '.',
          'Replace it with real wording, or delete the line if it does not apply.', line);
      }
    }

    if (doc.title === null) {
      if (doc.setext_h1_line !== null) {
        add('E002', 'error', 'There is no title in the expected form. Line ' + doc.setext_h1_line + ' looks like a title underlined with `=====`, which llms.txt parsers do not read as the H1.',
          'Replace it with a single line `# ' + short(doc.lines[doc.setext_h1_line - 1], 40) + '` (llms.txt parsers look for the `# ` form) and delete the `=====` line.', doc.setext_h1_line);
      } else {
        add('E002', 'error', 'There is no title. The file must have one H1 heading (a line starting with `# `).',
          'Add a line like `# Acme Docs` as the very first line.');
      }
    } else {
      if (doc.pre_h1_line !== null) {
        add('E003', 'error', 'There is text before the title (H1). The title must come first.',
          'Move the `# Title` line to the top of the file, or delete the text above it.', doc.pre_h1_line);
      }
      doc.h1_lines.slice(1).forEach(function (ln) {
        add('E004', 'error', 'A second H1 title was found. Only one H1 is allowed; it names the whole site.',
          'Change this line to `## Section name` (two hashes) to make it a section, or delete it.', ln);
      });
      if (doc.title.length > 80) {
        add('W114', 'warning', 'The title is very long (' + doc.title.length + ' characters, more than 80) ' + HEURISTIC + '.',
          'Shorten it to the plain name of your site or project, e.g. `# Acme Docs`.', doc.title_line);
      } else if (/^(https?:\/\/|www\.)\S+$/i.test(doc.title)) {
        add('W114', 'warning', 'The title looks like a web address instead of a name.',
          'Use the site or project name, e.g. `# Acme Docs`, not its URL.', doc.title_line);
      }
      placeholder(doc.title, doc.title_line, 'title');
      if (doc.summary !== null) placeholder(doc.summary, doc.summary_line, 'summary');
      if (doc.summary === null) {
        add('W101', 'warning', 'There is no short summary after the title.',
          'Add a line like `> One or two sentences describing what this site is about.` right under the title.', doc.title_line);
      } else {
        if (!doc.summary_is_first) {
          add('W102', 'warning', 'The summary (`> ...`) is not the first thing after the title.',
            'Move the `> summary` line so it comes straight after the `# Title` line.', doc.summary_line);
        }
        if (doc.summary.length > 500) {
          add('W112', 'warning', 'The summary is very long (' + doc.summary.length + ' characters, more than 500) ' + HEURISTIC + '.',
            'Trim it to a few sentences; put extra detail in the notes below the summary.', doc.summary_line);
        }
      }
    }

    if (doc.base_url_line !== null && doc.base_url === null) {
      add('E007', 'error', 'The `Base URL:` value `' + short(doc.base_url_raw || '') + '` is not a plain web address starting with http:// or https:// (it must not contain `?` or `#` parts).',
        'Write it like `Base URL: https://www.example.com/docs/`.', doc.base_url_line);
    }
    doc.extra_base_url_lines.forEach(function (ln) {
      add('W116', 'warning', 'There is more than one `Base URL:` line. Only the first one is used; this one is ignored.',
        'Delete this extra `Base URL:` line.', ln);
    });
    doc.near_base_url_lines.forEach(function (ln) {
      add('W118', 'warning', 'This line looks like a Base URL line, but the spec writes it exactly as `Base URL:` at the start of a line, so it is ignored.',
        'Rewrite it as `Base URL: https://www.example.com/docs/` (capital B, U, R, L; no leading spaces).', ln);
    });
    doc.late_base_url_lines.forEach(function (ln) {
      add('E007', 'error', 'The `Base URL:` line is below a section heading. It must be in the top part, before the first `##` section.',
        'Move `Base URL: https://...` up to just under the summary, above the first `## Section`.', ln);
    });

    var totalItems = 0;
    doc.sections.forEach(function (s) {
      totalItems += s.links.length + s.bad_items.length;
      if (s.title.trim().toLowerCase() === 'optional') {
        add('W110', 'info', 'The section `Optional` no longer has a special meaning in spec v2; it is allowed as a plain naming convention.',
          'No action needed. If you want it to read clearly, rename it to something descriptive like `## More resources`.', s.line);
      }
      if (!s.links.length && !s.bad_items.length) {
        add('W104', 'warning', 'The section `' + short(s.title) + '` has no links.',
          'Add list items like `- [Page name](page.md): what it covers`, or remove the empty section.', s.line);
      }
      if (s.first_item_line !== null) {
        s.other_lines.forEach(function (o) {
          if (o[0] > s.first_item_line) {
            var kind = s.heading_lines.indexOf(o[0]) >= 0 ? 'A subheading' : 'A paragraph';
            add('W108', 'warning', kind + ' appears after the link list in section `' + short(s.title, 30) + '`. Sections should be: optional short summary, then the list.',
              'Move this text above the list, or put it in the top details part of the file.', o[0]);
          }
        });
      }
      s.bad_items.forEach(function (b) {
        if (s.long_items.indexOf(b[0]) >= 0) {
          add('E005', 'error', 'This list item line is too long (over ' + MAX_ITEM_LINE + ' characters) to be a link item.',
            'Shorten it to `- [Page name](https://example.com/page.md): short description`.', b[0]);
        } else if (b[1] === '') {
          add('E005', 'error', 'This list item is empty. Each item in a section must look like `[name](url)`.',
            'Fill it in as `- [Page name](https://example.com/page.md): short description`, or delete the line.', b[0]);
        } else {
          add('E005', 'error', 'The list item `' + short(b[1]) + '` is not a link. Each item in a section must look like `[name](url)`.',
            'Rewrite it as `- [Page name](https://example.com/page.md): short description`.', b[0]);
        }
      });
    });

    if (!doc.sections.length || totalItems === 0) {
      add('W103', 'warning', 'There are no sections with links, so the file points to nothing.',
        'Add a section such as `## Docs` followed by items like `- [Getting started](start.md): how to begin`.');
    }

    var links = [];
    doc.sections.forEach(function (s) { s.links.forEach(function (l) { links.push(l); }); });
    var seen = {};
    var refHost = hostOf(doc.base_url || sourceUrl);
    var firstRelative = null, relativeCount = 0;
    links.forEach(function (l) {
      if (pyStrip(l.name) === '' || l.url === '') {
        add('E006', 'error', 'This link has an empty ' + (pyStrip(l.name) === '' ? 'name' : 'URL') + '.',
          'Fill in both parts: `[Page name](https://example.com/page.md)`.', l.line);
        return;
      }
      var sch = scheme(l.url);
      if (sch && UNSAFE.indexOf(sch) >= 0) {
        add('E008', 'error', 'This link uses the `' + sch + ':` scheme, which is not a normal web link and is unsafe.',
          'Replace it with a normal https:// address (or a relative path like `page.md`).', l.line);
        return;
      }
      if (sch === null) {
        relativeCount++;
        if (firstRelative === null) firstRelative = l;
      }
      if (sch === 'http') {
        add('W113', 'info', 'This link uses plain `http://`; `https://` is expected nowadays.',
          'Change `http://` to `https://` if the site supports it.', l.line);
      }
      if ((sch === 'http' || sch === 'https') && refHost) {
        var h = hostOf(l.url);
        if (h && h !== refHost) {
          add('W111', 'info', 'This link points to another site (' + h + ") than the file's own (" + refHost + '). External links are allowed.',
            'No action needed if this is intentional.', l.line);
        }
      }
      if (l.trailing) {
        add('W115', 'warning', 'The link `' + short(l.name, 40) + '` has text after it that does not start with a colon, so it is not read as notes.',
          'Put a colon between the link and the text: `- [' + short(l.name, 30) + '](' + short(l.url, 40) + '): your words`.', l.line);
      } else if (l.notes === null) {
        add('W109', 'info', 'The link `' + short(l.name, 40) + '` has no description after it.',
          'Add a colon and a few words: `- [' + short(l.name, 30) + '](' + short(l.url, 40) + '): what this page covers`.', l.line);
      }
      if (l.notes) placeholder(l.notes, l.line, 'notes of link `' + short(l.name, 30) + '`');
      var target = resolve(doc, l.url, sourceUrl);
      var key = dupKey(target ? target : l.url);
      if (Object.prototype.hasOwnProperty.call(seen, key)) {
        add('W105', 'warning', 'This URL is already listed on line ' + seen[key] + '.',
          'Remove one of the two entries.', l.line);
      } else seen[key] = l.line;
    });
    if (firstRelative !== null && !doc.base_url && !sourceUrl) {
      add('W106', 'warning', relativeCount + ' link(s) are relative (like `' + short(firstRelative.url, 40) + "`) but there is no `Base URL:` line and the file's own web address is unknown, so they cannot be resolved here.",
        'Add `Base URL: https://your-site.com/docs/` under the summary, or use full https:// addresses.', firstRelative.line);
    }

    var size = byteLength(text);
    if (size > maxBytesWarn) {
      add('W107', 'warning', 'The file is ' + size + ' bytes, larger than ' + maxBytesWarn + ' ' + HEURISTIC + '.',
        'Keep llms.txt concise: link to details instead of copying them in, and drop low-value links.');
    }

    out.forEach(function (f, i) { f._i = i; });
    out.sort(function (a, b) {
      return ((a.line || 0) - (b.line || 0)) || (SEV_RANK[a.severity] - SEV_RANK[b.severity]) ||
        (a.rule < b.rule ? -1 : a.rule > b.rule ? 1 : a._i - b._i);
    });
    out.forEach(function (f) { delete f._i; });
    return { findings: out, document: doc };
  }

  var api = { validate: validate, parse: parse, resolve: resolve, version: '0.1.0' };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.LlmsTxtValidator = api;
})(this);
