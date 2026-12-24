(function () {
  'use strict';
  var V = window.LlmsTxtValidator;
  var input = document.getElementById('input');
  var results = document.getElementById('results');

  var EXAMPLE = [
    '# Example Co',
    '',
    '> Example Co makes a small invoicing library. This file lists the pages an AI agent should read first.',
    '',
    'Base URL: https://example.com/docs/',
    '',
    'Important notes:',
    '',
    '- The API is stable from version 2.',
    '',
    '## Docs',
    '',
    'Start here if you are new.',
    '',
    '- [Quick start](quickstart.md): Install and send a first invoice',
    '- [API reference](api.md): Every function and its arguments',
    '',
    '## External resources',
    '',
    '- [Invoice format guide](https://other.example/guide.md): Background on the file format',
    ''
  ].join('\n');

  var MAX_SHOWN = 500; // per severity; rendering 200,000 findings froze Chromium for ~38 s

  var GROUPS = [
    { key: 'error', title: 'Errors (break the spec)' },
    { key: 'warning', title: 'Warnings (likely to hurt usefulness)' },
    { key: 'info', title: 'Notes (for your information)' }
  ];

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function render(report) {
    clear(results);
    var f = report.findings, counts = { error: 0, warning: 0, info: 0 };
    f.forEach(function (x) { counts[x.severity]++; });
    var summary = el('p', 'summary');
    var msg = counts.error === 0 ? 'No errors. ' : 'Not valid: ';
    summary.textContent = msg + counts.error + ' error(s), ' + counts.warning + ' warning(s), ' + counts.info + ' note(s).';
    results.appendChild(summary);

    GROUPS.forEach(function (g) {
      var items = f.filter(function (x) { return x.severity === g.key; });
      if (!items.length) return;
      items.sort(function (a, b) { return (a.line === null ? 1e9 : a.line) - (b.line === null ? 1e9 : b.line); });
      var box = el('div', 'group ' + g.key);
      box.appendChild(el('h3', null, g.title + ' - ' + items.length));
      var ul = el('ul', 'findings');
      items.slice(0, MAX_SHOWN).forEach(function (x) {
        var li = el('li');
        var head = el('div');
        head.appendChild(el('span', 'rid', x.rule));
        head.appendChild(el('span', 'ln', x.line === null ? '  (whole file)' : '  line ' + x.line));
        li.appendChild(head);
        li.appendChild(el('div', null, x.message));
        var fix = el('p', 'fix');
        fix.appendChild(el('b', null, 'Fix: '));
        fix.appendChild(document.createTextNode(x.fix));
        li.appendChild(fix);
        ul.appendChild(li);
      });
      box.appendChild(ul);
      if (items.length > MAX_SHOWN) {
        box.appendChild(el('p', 'ln', 'Showing the first ' + MAX_SHOWN + ' of ' + items.length + '. Fix these and validate again to see the rest.'));
      }
      results.appendChild(box);
    });
  }

  document.getElementById('validate').addEventListener('click', function () {
    render(V.validate(input.value));
  });
  document.getElementById('example').addEventListener('click', function () {
    input.value = EXAMPLE;
    render(V.validate(EXAMPLE));
    input.focus();
  });
  document.getElementById('clear').addEventListener('click', function () {
    input.value = '';
    clear(results);
    results.appendChild(el('p', 'ln', 'Paste a file and press Validate.'));
    input.focus();
  });
})();
