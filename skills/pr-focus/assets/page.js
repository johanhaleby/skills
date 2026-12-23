(() => {
  const D = JSON.parse(document.getElementById('route-data').textContent);
  const map = document.getElementById('map');
  const eg = document.getElementById('eg');
  const drawer = document.getElementById('drawer');
  const nodeEls = id => [...document.querySelectorAll(`.node[data-id="${id}"]`)];
  const mapNode = id => map.querySelector(`.node[data-id="${id}"]`);
  const narrow = matchMedia('(max-width: 1100px)');
  const esc = s => s.replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const wbr = s => s.length > 22 && !s.includes(' ') ? esc(s).replace(/([a-z])(?=[A-Z])/g, '$1<wbr>') : esc(s);
  let current = null, opener = null, hovered = null, walked = null;  // walked: the last card Alt+Up or Alt+Down moved to in the open drawer
  // Whether the lines a PR changed are marked in the code, one switch for the page, kept per viewer when the browser lets it
  const HL_KEY = 'pr-focus-highlight-changes';
  let hl = true;
  try { hl = localStorage.getItem(HL_KEY) !== 'off'; } catch (_) {}
  const showHl = () => document.documentElement.classList.toggle('hl-off', !hl);
  showHl();

  // Edges, from a class to a class it uses
  const onMap = Object.keys(D.layerOf);
  const imp = new Set(D.imp);
  const bigOnMap = onMap.filter(id => imp.has(id));
  // At rest only the arrows between big boxes show, or the one big box's own arrows when there is only one
  const atRest = e => e.cycle ? true : bigOnMap.length > 1 ? imp.has(e.a) && imp.has(e.b)
    : (imp.has(e.a) || imp.has(e.b)) && !D.nodes[e.a].skim && !D.nodes[e.b].skim;
  // Where arrows end on a box side. Heads are HEAD_W wide and HEAD_L long, the tip lands on the border and the line stops TIP short of it
  // ports:begin
  const HEAD_W = 8, HEAD_L = 10, TIP = 2.5, PITCH = HEAD_W + 6, TRUNK = 18;
  // The slots along a side w wide for its arrows in source order, `in` marking one that ends there with a head. Heads sit PITCH apart,
  // and when they do not fit the arriving arrows share one slot that ends in a single head
  function sideSlots(items, w) {
    const pad = Math.min(18, w / 4), span = w - 2 * pad;
    const merge = items.filter(i => i.in).length > 1 && items.length > Math.floor(span / PITCH) + 1;
    const slots = [];
    items.forEach((it, k) => {
      if (merge && it.in) {
        let s = slots.find(q => q.merged);
        if (!s) slots.push(s = {merged: true, at: []});
        s.at.push(k);
      } else slots.push({merged: false, at: [k]});
    });
    slots.forEach((s, i) => { s.x = slots.length === 1 ? w / 2 : pad + span * i / (slots.length - 1); });
    return slots;
  }
  // ports:end
  let titles = [], boxes = [];
  function draw() {
    eg.replaceChildren();
    if (narrow.matches) return;
    const m = map.getBoundingClientRect();
    const B = {};
    const rel = r => ({l: r.left - m.left, r: r.right - m.left, t: r.top - m.top, b: r.bottom - m.top});
    for (const id of onMap) { const r = mapNode(id).getBoundingClientRect(); B[id] = {l: r.left - m.left, r: r.right - m.left, t: r.top - m.top, b: r.bottom - m.top, w: r.width, cx: r.left - m.left + r.width / 2, cy: r.top - m.top + r.height / 2}; }
    titles = onMap.map(id => rel(mapNode(id).querySelector('.name').getBoundingClientRect()));
    boxes = onMap.map(id => ({l: B[id].l, r: B[id].r, t: B[id].t, b: B[id].b}));
    const sameLine = (a, b) => D.layerOf[a] === D.layerOf[b] && Math.abs(B[a].t - B[b].t) < 4;
    const between = (a, b) => onMap.some(x => x !== a && x !== b && sameLine(x, a) && B[x].cx > Math.min(B[a].cx, B[b].cx) && B[x].cx < Math.max(B[a].cx, B[b].cx));
    // Spread the ends of the arrows over each box's top and bottom, ordered by where the other end sits
    const ports = {};
    const add = (id, side, other, e, inn) => ((ports[id + side] ||= []).push({other, e, in: inn}));
    const plan = D.edges.map(e => {
      const a = B[e.a], b = B[e.b];
      const type = sameLine(e.a, e.b) ? (between(e.a, e.b) ? 'arc' : 'side') : b.t >= a.b - 1 ? 'down' : 'up';
      if (type === 'down') { add(e.a, 'b', e.b, e, false); add(e.b, 't', e.a, e, true); }
      if (type === 'up') { add(e.a, 't', e.b, e, false); add(e.b, 'b', e.a, e, true); }
      if (type === 'arc') { add(e.a, 't', e.b, e, false); add(e.b, 't', e.a, e, true); }
      return {e, type};
    });
    const sides = {};
    const slotOf = (id, side, e) => {
      const key = id + side;
      if (!sides[key]) {
        const list = ports[key].slice().sort((p, q) => B[p.other].cx - B[q.other].cx);
        sides[key] = sideSlots(list, B[id].w);
        for (const s of sides[key]) { s.x += B[id].l; s.id = id; s.items = s.at.map(k => list[k].e); }
      }
      return sides[key].find(s => s.items.includes(e));
    };
    const svg = (tag, attrs) => { const n = document.createElementNS('http://www.w3.org/2000/svg', tag); for (const k in attrs) n.setAttribute(k, attrs[k]); return n; };
    for (const {e, type} of plan) {
      const a = B[e.a], b = B[e.b];
      let d, head, shared = null;
      if (type === 'side') {
        const right = b.cx > a.cx, y = (Math.max(a.t, b.t) + Math.min(a.b, b.b)) / 2;
        d = right ? `M${a.r} ${y}L${b.l - TIP} ${y}` : `M${a.l} ${y}L${b.r + TIP} ${y}`;
        head = {l: right ? b.l - HEAD_L : b.r, r: right ? b.l : b.r + HEAD_L, t: y - HEAD_W / 2, b: y + HEAD_W / 2};
      } else {
        // s is +1 when the curve enters its box from above and -1 from below
        const s = type === 'up' ? -1 : 1, fromTop = type !== 'down';
        const sa = slotOf(e.a, fromTop ? 't' : 'b', e), sb = slotOf(e.b, s > 0 ? 't' : 'b', e);
        const xa = sa.x, xb = sb.x, ya = fromTop ? a.t : a.b, yb = s > 0 ? b.t : b.b;
        const ye = yb - s * (sb.merged ? TRUNK : TIP);
        if (type === 'arc') {
          const h = Math.min(64, 22 + Math.abs(xb - xa) * 0.12);
          d = `M${xa} ${ya}C${xa} ${ya - h} ${xb} ${ye - h} ${xb} ${ye}`;
        } else {
          const dy = Math.max(24, Math.abs(yb - ya) * 0.45);
          d = `M${xa} ${ya}C${xa} ${ya + s * dy} ${xb} ${ye - s * dy} ${xb} ${ye}`;
        }
        head = {l: xb - HEAD_W / 2, r: xb + HEAD_W / 2, t: s > 0 ? yb - HEAD_L : yb, b: s > 0 ? yb : yb + HEAD_L};
        if (sb.merged) { sb.s = s; sb.y = yb; sb.head = head; shared = sb; }
      }
      const show = atRest(e);
      const p = svg('path', {d, class: `e${e.via ? ' via' : ''}${e.cycle ? ' cyc' : ''}${show ? '' : ' hide'}`});
      if (shared) { p.dataset.merged = '1'; shared.rest = shared.rest || show; } else { p.setAttribute('marker-end', 'url(#ah)'); p._head = head; }
      p.dataset.a = e.a; p.dataset.b = e.b;
      if (e.through) p.dataset.through = e.through.join(', ');
      eg.append(p);
      if (e.cycle) { const tip = svg('title', {}); tip.textContent = e.cycle.text; p.append(tip); }
      if (e.via || e.through) {
        const at = p.getPointAtLength(p.getTotalLength() / 2);
        const text = e.via ? `through ${e.via}` : `uses ${throughLabel(e.through)}`;
        const t = svg('text', {x: at.x, y: at.y, class: 'vl'});
        t.dataset.a = e.a; t.dataset.b = e.b; t.textContent = text;
        // The label may find no free spot, so the arrow says it too
        const tip = svg('title', {}); tip.textContent = text; p.append(tip);
        eg.append(t);
      }
    }
    // The arrows that share a slot end in one stretch with a single head, drawn once
    for (const slots of Object.values(sides)) for (const s of slots) {
      if (!s.merged) continue;
      const p = svg('path', {d: `M${s.x} ${s.y - s.s * TRUNK}L${s.x} ${s.y - s.s * TIP}`, class: `tr${s.rest ? '' : ' hide'}`, 'marker-end': 'url(#ah)'});
      p.dataset.b = s.id; p.dataset.srcs = s.items.map(e => e.a).join(',');
      p._head = s.head;
      eg.append(p);
    }
    light();
  }
  const edgeNote = e => [e.via, e.through && throughLabel(e.through), e.cycle && e.cycle.text].filter(Boolean).join(', ');
  function throughLabel(types) { return types.length > 2 ? `${types.slice(0, 2).join(', ')} and ${types.length - 2} more` : types.join(', '); }
  function light() {
    const id = hovered || current;
    const on = id && D.layerOf[id] !== undefined;
    map.classList.toggle('focus', !!on);
    const near = new Set();
    for (const p of eg.children) {
      const uses = on && (p.dataset.srcs ? p.dataset.srcs.split(',').includes(id) : p.dataset.a === id), usedBy = on && p.dataset.b === id;
      p.classList.toggle('on', uses || usedBy);
      p.classList.toggle('uses', uses);
      p.classList.toggle('usedby', usedBy);
      if (uses) near.add(p.dataset.b);
      if (usedBy && p.dataset.a) near.add(p.dataset.a);
    }
    for (const n of map.querySelectorAll('.node')) {
      n.classList.toggle('lit', n.dataset.id === id);
      n.classList.toggle('near', near.has(n.dataset.id));
    }
    placeLabels();
  }
  // A label shows only on a lit arrow, at the first point along it where it covers no other label, box or arrowhead
  function placeLabels() {
    const taken = titles.concat(boxes);
    for (const p of eg.querySelectorAll('.on')) if (p._head) taken.push({l: p._head.l - 2, r: p._head.r + 2, t: p._head.t - 2, b: p._head.b + 2});
    const hits = (a, b) => a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b;
    const spots = [.5];
    for (let k = 1; k <= 8; k++) spots.push(.5 - k * .05, .5 + k * .05);
    for (const t of eg.querySelectorAll('text.vl')) {
      t.classList.remove('show');
      const p = t.previousElementSibling;
      if (!p.classList.contains('on')) continue;
      const len = p.getTotalLength();
      for (const f of spots) {
        const at = p.getPointAtLength(len * f);
        t.setAttribute('x', at.x); t.setAttribute('y', at.y);
        const b = t.getBBox(), r = {l: b.x - 2, r: b.x + b.width + 2, t: b.y - 2, b: b.y + b.height + 2};
        if (!taken.some(x => hits(r, x))) { taken.push(r); t.classList.add('show'); break; }
      }
    }
  }
  new ResizeObserver(draw).observe(map);
  narrow.addEventListener('change', draw);
  document.fonts && document.fonts.ready.then(draw);

  // Drawer
  const badge = n => n.n === null ? '<span class="n dot" aria-hidden="true"></span>' : `<span class="n">${n.n}</span>`;
  const chip = (id, kind, via) => `<button type="button" class="chip ${kind}" data-go="${id}">${badge(D.nodes[id])}<span>${esc(D.nodes[id].title)}${via ? ` <small>${esc(via)}</small>` : ''}</span></button>`;
  function dedent(text) {
    const ls = text.split('\n');
    const ind = Math.min(...ls.filter(l => l.trim()).map(l => l.match(/^ */)[0].length));
    return ls.map(l => l.slice(ind)).join('\n');
  }
  const inRanges = (rs, line) => rs.some(([a, b]) => line >= a && line <= b);
  // Highlighted code cut into one string per line, so a line can carry its own row and a note can sit between two lines.
  // A span that runs over a line break is closed at the end of its line and opened again on the next.
  function splitLines(html) {
    const lines = [], open = [];
    let cur = '';
    for (const t of html.split(/(<span[^>]*>|<\/span>|\n)/)) {
      if (t === '\n') { lines.push(cur + '</span>'.repeat(open.length)); cur = open.join(''); }
      else { cur += t; if (t.startsWith('<span')) open.push(t); else if (t === '</span>') open.pop(); }
    }
    lines.push(cur + '</span>'.repeat(open.length));
    return lines;
  }
  // `m` holds the changed line ranges (chg) and the points where lines were removed (rm, [after line, count]) of an excerpt.
  // They are drawn from the head's lines, so a removed line is never shown and the numbers stay the head's.
  // Each line is a row with a numbered button for the line notes, so a note can open between two rows.
  // `inside` is the line range of the excerpt a whole file is drawn around, whose rows get a gutter marker of their own. `indented` dedents a whole test, which sits inside a class.
  function codeHTML(text, start, lang, hits = [], m = {}, inside = null, indented = false) {
    const src = (inside && !indented ? text : dedent(text)).replace(/\s+$/, '');
    const n = src.split('\n').length;
    const chg = m.chg || [];
    let body = esc(src);
    if (window.hljs) { try { body = hljs.highlight(src, {language: lang, ignoreIllegals: true}).value; } catch (_) {} }
    const cells = splitLines(body);
    const gone = a => (m.rm || []).filter(([x]) => x === a)
      .map(([, c]) => `<div class="rmk"><span>${c} ${c === 1 ? 'line' : 'lines'} removed here</span></div>`).join('');
    const dg = String(start + n - 1).length;
    const rows = cells.map((cell, j) => {
      const l = start + j;
      return `${gone(l - 1)}<div class="ln d${dg}${inRanges(chg, l) ? ' a' : ''}${inside && l >= inside[0] && l <= inside[1] ? ' in' : ''}${hits.includes(l) ? ' hit' : ''}" data-l="${l}">`
        + `<button type="button" class="gl" data-l="${l}" tabindex="${j ? -1 : 0}" aria-label="Note on line ${l}">${hits.includes(l) ? `<b>${l}</b>` : l}</button>`
        + `<code class="cl hljs">${cell}</code></div>`;
    }).join('');
    const pad = `<div class="ln pad d${dg}" aria-hidden="true"><span class="gl"></span></div>`;
    return `${pad}${rows}${gone(start + n - 1)}${pad}`;
  }
  // The attributes of an excerpt's box, which the line notes read to know the file, the first line and the language
  const exAttrs = (path, start, lang) => `data-path="${esc(path)}" data-start="${start}" data-lang="${esc(lang || '')}" role="group" aria-label="Code of ${esc(path.split('/').pop())}, line numbers add a note"`;
  const excerptReady = el => document.dispatchEvent(new CustomEvent('prf:excerpt', {detail: el}));
  const PLURAL = {'REST endpoint': 'REST endpoints', 'RabbitMQ listener': 'RabbitMQ listeners', 'scheduled job': 'scheduled jobs', 'Spring event': 'Spring events', 'startup hook': 'startup hooks'};
  function reach(keys) {
    const seen = new Set(), count = {};
    const walk = ks => ks.forEach(k => { if (seen.has(k)) return; seen.add(k); const s = D.sites[k]; if (s.entry) count[s.entry] = (count[s.entry] || 0) + 1; walk(s.calls); });
    walk(keys);
    const parts = Object.entries(count).map(([e, c]) => `${c} ${c === 1 ? e : PLURAL[e] || e}`);
    return parts.length ? `, reached from ${parts.length > 1 ? parts.slice(0, -1).join(', ') + ' and ' + parts.at(-1) : parts[0]}` : '';
  }
  const TESTED_SCAN = 'This list comes from a search by name, so tests over HTTP can be missing and a test that only shares the name can be listed.';
  const places = n => `${n} ${n === 1 ? 'place' : 'places'}`;
  const LEVELS = {api: 'API', integration: 'integration', unit: 'unit'};
  // A test row names its level, and how it reaches the code when the scan found no direct call: through a caller of the code, by naming the controller, or because the reader named it
  const VIA = {through: via => `through ${esc(via)}`, controller: () => 'names the controller',
    named: how => `named by the reader${how ? `, ${esc(how)}` : ''}`};
  function siteHTML(k, how, via) {
    const s = D.sites[k];
    const where = s.kind === 'file' || !s.lines.length ? '' : s.lines.length === 1 ? `line ${s.lines[0]}` : `lines ${s.lines.join(', ')}`;
    const name = s.kind === 'file' ? `<b>${wbr(s.name)}</b>` : `${esc(s.cls)}.<b>${wbr(s.name)}</b>`;
    return `<details class="site" data-s="${k}"><summary aria-keyshortcuts="ArrowRight ArrowLeft">
        <span class="sn">${name}</span>
        ${s.level ? `<span class="entry lv-${s.level}">${LEVELS[s.level]}</span>` : ''}
        ${VIA[how] ? `<span class="in">${VIA[how](via)}</span>` : ''}
        ${s.within.length ? `<span class="in">inside ${s.within.map(w => `<code>${esc(w)}</code>`).join(', ')}</span>` : ''}
        ${s.entry ? `<span class="entry">${esc(s.entry)}</span>` : ''}
        <span class="ln">${where}</span></summary><div class="sb"></div></details>`;
  }
  function fillSite(det) {
    const s = D.sites[det.dataset.s], sb = det.querySelector(':scope > .sb');
    if (sb.childElementCount) return;
    // A caller shows its own code and where its call starts, never its callers, so the list stays one level deep
    const next = s.calls.length || s.level ? ''
      : s.entry ? `<p class="start">The call starts here, at a ${esc(s.entry)}.</p>` : '<p class="start">No caller found in the main code.</p>';
    // A test with its whole method in the page data opens on it, with the lines of the call tinted as in a card's whole file
    const w = s.whole && D.methods[s.whole], first = w ? w.start || 1 : s.start;
    const code = () => w ? codeHTML(w.text, first, s.lang, s.lines, w.new ? {} : w, [s.start, s.end], true) : codeHTML(s.text, s.start, s.lang, s.lines, s);
    sb.innerHTML = `${rowCode(s.path)}
      <p class="gh">${s.new ? '<span class="newfile">New file</span>' : ''}<a href="${s.gh}" target="_blank" rel="noopener">${D.icon.ext}Open lines ${s.start} to ${s.end} on GitHub</a></p>${w && w.gh ? `<p class="gh rest"><a href="${w.gh}" target="_blank" rel="noopener">${D.icon.ext}Open the other ${w.rest} ${w.rest === 1 ? 'line' : 'lines'} of the test on GitHub</a></p>` : ''}${next}${helpersHTML(s)}`;
    fillRowCode(sb, {path: s.path, lang: s.lang, hits: s.lines, first, text: (w || s).text, short: code, wide: !!w});
  }
  // A row's code box, with room under it for the button that shows the whole file when the page holds that file
  let rowBoxes = 0;
  const rowCode = path => `<div class="ex" id="exr-${++rowBoxes}"></div>${D.files[path] ? '<div class="xp"></div>' : ''}`;
  // What each row's box draws. Its own lines are the ones it shows when the row opens.
  const rowSources = new WeakMap();
  function fillRowCode(sb, src) {
    const ex = sb.querySelector(':scope > .ex');
    rowSources.set(ex, {...src, start: src.first, end: src.first + src.text.replace(/\s+$/, '').split('\n').length - 1});
    fillCode(ex, false, false);
  }
  // The functions a test calls, under its code. One of the test's own file opens to its code, one of another test file is a link to GitHub.
  const lineSpan = h => h.start === h.end ? `line ${h.start}` : `lines ${h.start} to ${h.end}`;
  function helpersHTML(s) {
    if (!s.helpers) return '';
    const rows = s.helpers.map(([id, here]) => {
      const h = D.helpers[id];
      // A link names the type that holds the function, since its code is not here to show it
      const name = `<code>${wbr(here || !h.owner || h.name.includes('.') ? h.name : `${h.owner}.${h.name}`)}</code>`;
      return here ? `<details class="helper" data-h="${id}"><summary aria-keyshortcuts="ArrowRight ArrowLeft">${name}<span class="at">${lineSpan(h)}</span></summary><div class="sb"></div></details>`
        : `<a class="helper" href="${h.gh}" target="_blank" rel="noopener" aria-keyshortcuts="ArrowLeft">${D.icon.ext}${name}<span class="at">${esc(h.path.split('/').pop())}, ${lineSpan(h)}</span></a>`;
    }).join('');
    return `<div class="helpers" role="group" aria-label="Helpers this test calls"><p class="hh" aria-hidden="true">Helpers</p>${rows}${s.helpersMore ? `<p class="more">and ${s.helpersMore} more ${s.helpersMore === 1 ? 'helper' : 'helpers'} not shown</p>` : ''}</div>`;
  }
  function fillHelper(det) {
    const h = D.helpers[det.dataset.h], sb = det.querySelector(':scope > .sb');
    if (sb.childElementCount) return;
    sb.innerHTML = `${rowCode(h.path)}
      <p class="gh">${h.new ? '<span class="newfile">New file</span>' : ''}<a href="${h.gh}" target="_blank" rel="noopener">${D.icon.ext}Open ${lineSpan(h)} on GitHub</a></p>${h.restGh ? `<p class="gh rest"><a href="${h.restGh}" target="_blank" rel="noopener">${D.icon.ext}Open the other ${h.rest} ${h.rest === 1 ? 'line' : 'lines'} of the helper on GitHub</a></p>` : ''}`;
    fillRowCode(sb, {path: h.path, lang: h.lang, hits: [], first: h.start, text: h.text, wide: true,
      short: () => codeHTML(h.text, h.start, h.lang, [], h.new ? {} : h)});
  }
  function fillCallers(det) {
    const l = D.nodes[current].look[+det.dataset.k], box = det.querySelector(':scope > .sites');
    if (!box.childElementCount) box.innerHTML = l.calls.map(k => siteHTML(k)).join('');
  }
  function fillTested(det) {
    const t = D.nodes[current].look[+det.dataset.k].tests, box = det.querySelector(':scope > .sites');
    if (!box.childElementCount) box.innerHTML = t.items.map(([k, how, via]) => siteHTML(k, how, via)).join('')
      + (t.more ? `<p class="more">and ${t.more} more ${t.more === 1 ? 'test' : 'tests'} not shown</p>` : '');
  }
  const FILL = {callers: fillCallers, tested: fillTested};
  const LEVEL_ORDER = ['api', 'integration', 'unit'];
  // The note under the list says what a search by name misses, so a list made only of tests the reader named has none
  function testedHTML(t, k) {
    if (!t.total) return `<p class="rel tested none">No test was found by the function's name${t.entry ? " or its controller's name" : ''}. Tests over HTTP can be missing from the search.</p>`;
    const searched = t.more || t.items.some(([, how]) => how !== 'named');
    return `<details class="rel tested" data-k="${k}"><summary aria-keyshortcuts="Alt+T ArrowRight ArrowLeft" title="Alt+T">${D.icon.check}<span>${testedSummary(t)}</span><kbd aria-hidden="true">Alt+T</kbd></summary><div class="sites"></div>${searched ? `<p class="scan">${TESTED_SCAN}</p>` : ''}</details>`;
  }
  function testedSummary(t) {
    const by = LEVEL_ORDER.filter(v => t.counts[v]).map(v => `${t.counts[v]} ${LEVELS[v]}`).join(', ');
    return `Tested by ${t.total} ${t.total === 1 ? 'test' : 'tests'}, ${by}`;
  }
  function render(id) {
    const n = D.nodes[id];
    const uses = D.edges.filter(e => e.a === id), usedBy = D.edges.filter(e => e.b === id);
    const i = D.reading.indexOf(id), prev = D.reading[i - 1], next = D.reading[i + 1];
    const rels = (uses.length || usedBy.length) ? `<div class="rels">
      ${uses.length ? `<div><h3>Uses</h3><div class="chips">${uses.map(e => chip(e.b, 'uses', edgeNote(e))).join('')}</div></div>` : ''}
      ${usedBy.length ? `<div><h3>Used by</h3><div class="chips">${usedBy.map(e => chip(e.a, 'usedby', edgeNote(e))).join('')}</div></div>` : ''}
    </div>` : '';
    const looks = n.look.map((l, k) => `<li>
      <h4 tabindex="-1"${l.code ? ' aria-keyshortcuts="ArrowRight ArrowLeft"' : ''}>${l.title}</h4><p>${l.text}</p>${l.why}
      ${l.code ? `<div class="acts">${l.code.new ? '<span class="newfile">New file</span>' : ''}
        <button type="button" class="show" aria-expanded="false" aria-controls="ex-${k}" aria-keyshortcuts="Alt+L Alt+E" title="Alt+L shows the lines, Alt+E shows the whole file" data-k="${k}">${D.icon.code}<span>Show lines ${l.code.start} to ${l.code.end}</span><kbd aria-hidden="true">Alt+L</kbd></button>
        <a href="${l.code.gh}" target="_blank" rel="noopener">${D.icon.ext}Open lines ${l.code.start} to ${l.code.end} on GitHub</a>
      </div><div class="ex" id="ex-${k}" hidden></div>${l.code.whole ? '<div class="xp" hidden></div>' : ''}
      ${l.calls && l.calls.length ? `<details class="rel callers" data-k="${k}"><summary aria-keyshortcuts="Alt+R ArrowRight ArrowLeft" title="Alt+R">${D.icon.flow}<span>Called from ${places(l.calls.length)}${reach(l.calls)}</span><kbd aria-hidden="true">Alt+R</kbd></summary><div class="sites"></div></details>` : ''}
      ${l.tests ? testedHTML(l.tests, k) : ''}` : ''}
    </li>`).join('');
    drawer.innerHTML = `<div class="dh">${badge(n)}<h2 id="d-title" tabindex="-1">${wbr(n.title)}</h2>
        <label class="hlsw" title="Highlight changes (Alt+H)"><input type="checkbox" role="switch" data-hl aria-keyshortcuts="Alt+H"${hl ? ' checked' : ''}><span class="trk" aria-hidden="true"></span><span class="lbl">Highlight changes</span><kbd aria-hidden="true">Alt+H</kbd></label>
        <button type="button" class="ib" data-close aria-label="Close the panel">${D.icon.close}</button></div>
      <div class="db">
        <p class="dsub">${n.layer ? `${n.layer}, ` : ''}${n.sub ? `${n.sub}, ` : ''}${n.status} in this PR</p>
        <ul class="files">${n.files.map(([t, u]) => `<li><a href="${u}" target="_blank" rel="noopener">${D.icon.ext}${esc(t)} on GitHub</a></li>`).join('')}</ul>
        <p class="sum">${n.summary}</p>${n.why}
        ${rels}
        <h3>Points to check</h3>
        <ol class="looks">${looks}</ol>
        <nav class="dn" aria-label="Reading order">
          ${prev ? `<button type="button" data-go="${prev}" aria-keyshortcuts="Alt+P" title="Alt+P">${D.icon.prev}<span>Previous, ${esc(D.nodes[prev].title)}</span><kbd aria-hidden="true">Alt+P</kbd></button>` : ''}
          ${next ? `<button type="button" class="nx" data-go="${next}" aria-keyshortcuts="Alt+N" title="Alt+N"><span>Next, ${esc(D.nodes[next].title)}</span>${D.icon.next}<kbd aria-hidden="true">Alt+N</kbd></button>` : ''}
        </nav>
      </div>`;
    drawer.scrollTop = 0;
    walked = null;
    lastBox = null;
  }
  // The row under a card's or a caller, test or helper row's code box, outside its horizontal scroll, that swaps those lines and the whole file.
  const expander = (id, full, count, a, b, closes) => `<button type="button" class="xbtn" aria-expanded="${full}" aria-controls="${id}" aria-keyshortcuts="Alt+E" title="Alt+E">${D.icon[full ? 'collapse' : 'expand']}<span>${
    !full ? `Show the whole file (${count} lines)` : closes ? 'Hide the whole file' : `Show ${lineSpan({start: a, end: b})} only`}</span><kbd aria-hidden="true">Alt+E</kbd></button>`;
  const rowOf = ex => ex.nextElementSibling && ex.nextElementSibling.matches('.xp') ? ex.nextElementSibling : null;
  // What a code box draws: its own lines `start` to `end`, drawn by `short` from line `first`, and the file whose whole text they swap with
  function sourceOf(ex) {
    if (rowSources.has(ex)) return rowSources.get(ex);
    const c = D.nodes[current].look[+ex.id.slice(3)].code;
    return {...c, hits: [], first: c.start, wide: false, short: () => codeHTML(c.text, c.start, c.lang, [], c)};
  }
  // The boxes whose whole file Alt+E showed from a closed row or hidden lines, so the way back shuts them. The value says whether the box held the whole file already.
  const shuts = new WeakMap();
  // The code box the reader last clicked in or expanded
  let lastBox = null;
  function drawButton(ex, full) {
    const row = rowOf(ex), s = sourceOf(ex);
    if (!row) return;
    row.innerHTML = expander(ex.id, full, D.files[s.path].n, s.start, s.end, shuts.has(ex));
    row.classList.toggle('is-full', full);
    row.hidden = ex.hidden;
  }
  // Closing a row or hiding lines any other way makes the next way back the excerpt
  const forget = ex => { if (ex && shuts.delete(ex)) drawButton(ex, true); };
  // Draws a box's own lines, or its whole file when `full`, and tells the line notes about it.
  // The row of the first own line keeps its place on screen, so the code the box is about does not jump.
  function fillCode(ex, full, keep) {
    const s = sourceOf(ex), f = D.files[s.path];
    const mark = () => ex.querySelector(`.ln[data-l="${s.start}"]`);
    const top = keep && mark() ? mark().getBoundingClientRect().top : null;
    ex.innerHTML = full ? codeHTML(f.text, 1, s.lang, s.hits, f.new ? {} : f, [s.start, s.end]) : s.short();
    ex.dataset.start = full ? 1 : s.first;
    ex.classList.toggle('full', full || s.wide);
    drawButton(ex, full);
    ex.dataset.path = s.path; ex.dataset.lang = s.lang;
    ex.setAttribute('role', 'group'); ex.setAttribute('aria-label', `Code of ${s.path.split('/').pop()}, line numbers add a note`);
    if (top !== null && mark()) drawer.scrollTop += mark().getBoundingClientRect().top - top;
    excerptReady(ex);
  }
  // Expanding remembers where the card or row sat in the drawer and scrolls to its own lines when too little of them shows. Collapsing scrolls it back to where it sat.
  let expansions = 0;
  const holderOf = ex => ex.closest('details.helper, details.site, .looks > li');
  const offsetOf = el => el.getBoundingClientRect().top - drawer.getBoundingClientRect().top;
  const scrollBack = (holder, sat) => scrollDrawer(drawer.scrollTop + offsetOf(holder) - sat);
  // Puts focus on the first of the box's own lines and brings them into view
  function enterWhole(ex) {
    const c = sourceOf(ex), holder = holderOf(ex);
    // A card stays the current one when its lines are hidden and focus is lost with them
    if (holder.matches('li')) walked = holder;
    lastBox = ex;
    ex.dataset.expansion = ++expansions;
    const g = ex.querySelector(`.gl[data-l="${c.start}"]`); ex.querySelectorAll('.gl[tabindex="0"]').forEach(b => b.tabIndex = -1); g.tabIndex = 0; g.focus({preventScroll: true});
    const first = ex.querySelector(`.ln[data-l="${c.start}"]`);
    reveal(first, first, ex.querySelector(`.ln[data-l="${c.end}"]`));
  }
  // `sat` is where the card or row sat before this press, when the caller has opened it since
  function toggleWhole(btn, sat) {
    land();
    const ex = drawer.querySelector('#' + btn.getAttribute('aria-controls'));
    const holder = holderOf(ex), full = btn.getAttribute('aria-expanded') !== 'true';
    if (!full && shuts.has(ex)) { shutWhole(ex); return; }
    const before = sat ?? offsetOf(holder);
    fillCode(ex, full, true);
    if (full) {
      ex.dataset.sat = before;
      enterWhole(ex);
    } else {
      lastBox = ex;
      rowOf(ex).querySelector('.xbtn').focus({preventScroll: true});
      if (ex.dataset.sat) scrollBack(holder, ex.dataset.sat);
      delete ex.dataset.sat;
    }
  }
  // Shows the whole file of a closed row or of hidden lines. `show` opens `holder`, the row or the card, and returns its code box.
  function openWhole(holder, show) {
    land();
    const sat = offsetOf(holder), ex = show();
    const btn = rowOf(ex).querySelector('.xbtn'), wasFull = btn.getAttribute('aria-expanded') === 'true';
    shuts.set(ex, wasFull);
    if (!wasFull) { toggleWhole(btn, sat); return; }
    ex.dataset.sat = sat;
    drawButton(ex, true);
    lastBox = ex;
    if (holder.matches('details')) revealOpened(holder);
    else enterWhole(ex);
  }
  // Rows closed by a way back, whose summary stays where the scroll puts it
  const quiet = new WeakSet();
  function shutWhole(ex) {
    const holder = holderOf(ex), sat = ex.dataset.sat, wasFull = shuts.get(ex);
    shuts.delete(ex);
    delete ex.dataset.sat;
    if (wasFull) drawButton(ex, true);
    else fillCode(ex, false, false);
    let to;
    if (holder.matches('details')) {
      quiet.add(holder);
      holder.open = false;
      to = holder.querySelector(':scope > summary');
    } else {
      toggleCode(holder.querySelector('.show'), false);
      to = holder.querySelector('h4');
      walked = holder;
    }
    to.focus({preventScroll: true});
    scrollBack(holder, sat);
  }
  const motion = () => matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
  // A smooth scroll keeps moving the drawer for a while, so a measure taken meanwhile is wrong. `aim` is where the last scroll is headed, and land() jumps there before the next measure.
  let aim = null;
  const land = () => { if (aim !== null) drawer.scrollTo({top: aim, behavior: 'instant'}); aim = null; };
  const scrollDrawer = top => {
    const behavior = motion();
    aim = behavior === 'smooth' ? Math.max(0, top) : null;
    drawer.scrollTo({top: Math.max(0, top), behavior});
  };
  drawer.addEventListener('scrollend', () => { aim = null; });
  ['wheel', 'touchstart', 'pointerdown'].forEach(t => drawer.addEventListener(t, () => { aim = null; }, {passive: true}));
  const visibleHeight = () => drawer.clientHeight - (drawer.querySelector('.dh') || {offsetHeight: 0}).offsetHeight;
  // When less than a third of the drawer's height, or less than all, of the code from `from` to `till` shows, scroll the drawer so `to` sits just under the sticky header. `all` wants every line of it shown. Focus stays where it is.
  function reveal(to, from, till, all = false) {
    land();
    const box = drawer.getBoundingClientRect(), head = drawer.querySelector('.dh'), top = box.top + (head ? head.offsetHeight : 0);
    const a = from.getBoundingClientRect().top, b = till.getBoundingClientRect().bottom;
    const shown = Math.min(box.bottom, b) - Math.max(top, a);
    if (shown >= (all ? b - a : Math.min(b - a, (box.bottom - top) / 3))) return;
    scrollDrawer(drawer.scrollTop + to.getBoundingClientRect().top - top - 12);
  }
  // An opened "Called from", "Tested by" or row brings its summary to the top when too little of it shows. A closed one brings its summary back only when that is out of the visible part.
  // A test row opens on its whole method: one that fits in the drawer shows from its first line, a longer one from the line of the call.
  function revealOpened(det) {
    const whole = det.querySelector(':scope > .sb > .ex.full');
    if (!whole) { const s = det.querySelector(':scope > summary'); reveal(s, det, det); return; }
    if (whole.getBoundingClientRect().height <= visibleHeight() - 12) { reveal(whole.querySelector('.ln'), whole, whole, true); return; }
    // A helper opens from its first line, a test from the line of the call
    const s = D.sites[det.dataset.s] || D.helpers[det.dataset.h], call = whole.querySelector(`.ln[data-l="${s.start}"]`);
    reveal(call, call, whole.querySelector(`.ln[data-l="${s.end}"]`));
  }
  const showSummary = det => { const s = det.querySelector(':scope > summary'); reveal(s, s, s, true); };
  // Brings a card's opened excerpt into view with the card's button just above it
  function revealCode(btn) {
    const ex = drawer.querySelector('#ex-' + btn.dataset.k);
    if (ex && !ex.hidden) reveal(btn, ex, ex);
  }
  function toggleCode(btn, reveal = true) {
    const l = D.nodes[current].look[+btn.dataset.k];
    const ex = drawer.querySelector('#ex-' + btn.dataset.k);
    if (!ex.childElementCount) {
      fillCode(ex, false, false);
    }
    const open = btn.getAttribute('aria-expanded') !== 'true';
    ex.hidden = !open;
    if (rowOf(ex)) rowOf(ex).hidden = !open;
    if (open) lastBox = ex;
    else forget(ex);
    btn.setAttribute('aria-expanded', open);
    btn.querySelector('span').textContent = `${open ? 'Hide' : 'Show'} lines ${l.code.start} to ${l.code.end}`;
    if (open && reveal) revealCode(btn);
  }
  // ---- Cmd+click to a declaration ----------------------------------------------------------------------
  // `D.nav` holds one table of targets, `[path, first line, last line]`, and per file a flat list of line, column, length and target
  // number, the column counted from the line's first character that is no space. A box wraps its linked names as it is drawn.
  const NAV = D.nav || {targets: [], links: {}};
  const MAC = /Mac|iP(hone|ad|od)/.test(navigator.platform);
  const navByLine = new Map();
  function linksOf(path) {
    if (!navByLine.has(path)) {
      const by = new Map(), v = NAV.links[path] || [];
      for (let i = 0; i < v.length; i += 4) {
        if (!by.has(v[i])) by.set(v[i], []);
        by.get(v[i]).push(v.slice(i + 1, i + 4));
      }
      navByLine.set(path, by);
    }
    return navByLine.get(path);
  }
  // Wraps `size` characters from `at` of a row's code, which the highlighter may have split into several spans
  function wrapName(cell, at, size, target) {
    const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(), seen = 0; node; node = walker.nextNode()) {
      const n = node.data.length;
      if (at < seen + n) {
        if (at - seen + size > n) return;
        const name = node.splitText(at - seen);
        name.splitText(size);
        const span = document.createElement('span');
        span.className = 'nv';
        span.dataset.t = target;
        name.replaceWith(span);
        span.append(name);
        return;
      }
      seen += n;
    }
  }
  function linkify(ex) {
    const by = linksOf(ex.dataset.path);
    if (!by.size || ex.querySelector('.nv')) return;
    for (const row of ex.querySelectorAll('.ln[data-l]')) {
      const found = by.get(+row.dataset.l);
      if (!found) continue;
      const cell = row.querySelector('.cl'), lead = cell.textContent.length - cell.textContent.trimStart().length;
      for (const [col, size, target] of found) wrapName(cell, lead + col, size, target);
    }
  }
  document.addEventListener('prf:excerpt', ev => linkify(ev.detail));

  // The jumps the reader is inside, oldest first. A jump within its own box keeps the view and remembers the scroll, one to
  // another file keeps the drawer's own nodes aside, so going back puts the very same view back.
  const trail = [];
  // A step back under way until popstate comes. A second history.back() before that would take one step too many, out of the page after the first jump
  let stepping = false;
  const stepBack = () => { if (!stepping) { stepping = true; history.back(); } };
  let fileViews = 0;
  const historyTrail = () => (history.state && history.state.nav) || [];
  const rowAt = (ex, line) => ex.querySelector(`.ln[data-l="${line}"]`);
  const githubAt = ([path, a, b]) => `${D.repo}${path}#L${a}${b > a ? `-L${b}` : ''}`;
  function focusLine(ex, line) {
    const g = ex.querySelector(`.gl[data-l="${line}"]`);
    if (!g) return;
    ex.querySelectorAll('.gl[tabindex="0"]').forEach(b => b.tabIndex = -1);
    g.tabIndex = 0;
    g.focus({preventScroll: true});
  }
  // Puts the declaration's first line just under the header
  function showLine(ex, line) {
    const head = drawer.querySelector('.dh');
    drawer.scrollTop += rowAt(ex, line).getBoundingClientRect().top - drawer.getBoundingClientRect().top - (head ? head.offsetHeight : 0) - 12;
  }
  const backName = from => from.view ? from.view : D.nodes[current].title;
  function fileView(target, from) {
    const [path, a, b] = NAV.targets[target], f = D.files[path], name = path.split('/').pop(), lang = path.endsWith('.java') ? 'java' : 'kotlin';
    const id = `fv-${++fileViews}`;
    drawer.innerHTML = `<div class="dh fvh"><button type="button" class="back" data-back aria-keyshortcuts="Escape Alt+E" title="Back to ${esc(from.label)} (Esc)">${D.icon.prev}<span>Back to ${esc(from.label)}</span><kbd aria-hidden="true">Esc</kbd></button>
        <label class="hlsw" title="Highlight changes (Alt+H)"><input type="checkbox" role="switch" data-hl aria-keyshortcuts="Alt+H"${hl ? ' checked' : ''}><span class="trk" aria-hidden="true"></span><span class="lbl">Highlight changes</span><kbd aria-hidden="true">Alt+H</kbd></label>
        <button type="button" class="ib" data-close aria-label="Close the panel">${D.icon.close}</button>
        <h2 id="d-title" tabindex="-1">${wbr(name)}</h2></div>
      <div class="db"><p class="dsub">${esc(path.slice(0, -name.length - 1))}</p>
        <ul class="files"><li><a href="${githubAt(NAV.targets[target])}" target="_blank" rel="noopener">${D.icon.ext}Open ${lineSpan({start: a, end: b})} on GitHub</a></li></ul>
        <div class="ex" id="${id}"></div></div>`;
    const ex = drawer.querySelector('#' + id);
    rowSources.set(ex, {path, lang, hits: [], first: 1, start: a, end: b, wide: true, short: () => codeHTML(f.text, 1, lang, [], f.new ? {} : f, [a, b])});
    fillCode(ex, false, false);
    drawer.scrollTop = 0;
    showLine(ex, a);
    lastBox = ex;
    walked = null;
    focusLine(ex, a);
  }
  // Follows target number `target` from the code box `ex`. `line` is the line of the name, where focus returns to.
  // With `replay` the history already holds the jump, and a step forward opens it from the box last used
  function follow(target, ex, line, replay = false) {
    const [path, a, b] = NAV.targets[target];
    const here = ex && ex.dataset.path === path && rowAt(ex, a);
    if (!here && !D.files[path]) { if (!replay) window.open(githubAt(NAV.targets[target]), '_blank', 'noopener'); return; }
    land();
    if (ex && line) focusLine(ex, line);
    const step = {target, scroll: drawer.scrollTop, focus: document.activeElement, box: ex, lastBox, walked,
      sideways: ex ? [...drawer.querySelectorAll('.ex')].map(e => [e, e.scrollLeft]) : [], view: trail.length ? trail.at(-1).title : ''};
    step.title = here ? step.view : path.split('/').pop();
    if (!replay) history.pushState({nav: [...trail.map(s => s.target), target]}, '', location.href);
    if (here) {
      step.marked = [...ex.querySelectorAll('.ln[data-l]')].filter(r => +r.dataset.l >= a && +r.dataset.l <= b);
      trail.push(step);
      step.marked.forEach(r => r.classList.add('to'));
      showLine(ex, a);
      focusLine(ex, a);
    } else {
      step.label = step.view || D.nodes[current].title;
      step.nodes = [...drawer.childNodes];
      drawer.replaceChildren();
      trail.push(step);
      fileView(target, step);
    }
  }
  function back() {
    const step = trail.pop();
    if (!step) return;
    land();
    if (step.marked) step.marked.forEach(r => r.classList.remove('to'));
    else {
      drawer.replaceChildren(...step.nodes);
      // Notes saved in the view just left are drawn here too
      drawer.querySelectorAll('.ex').forEach(e => { if (e.childElementCount) excerptReady(e); });
      step.sideways.forEach(([e, left]) => { e.scrollLeft = left; });
      drawer.querySelectorAll('input[data-hl]').forEach(i => { i.checked = hl; });
    }
    drawer.scrollTop = step.scroll;
    ({lastBox, walked} = step);
    if (step.focus && step.focus.isConnected) step.focus.focus({preventScroll: true});
  }
  // Brings the drawer to the jumps a history entry holds
  function retrace(want) {
    let same = 0;
    while (same < trail.length && same < want.length && trail[same].target === want[same]) same++;
    while (trail.length > same) back();
    for (const target of want.slice(trail.length)) follow(target, lastBox && lastBox.isConnected ? lastBox : null, null, true);
  }
  // Leaving the card or the drawer drops the jumps, and the card is drawn anew
  const dropTrail = () => { const had = trail.length; trail.length = 0; return had; };

  // The names are underlined only while the key is held, and a click without it does what it always did
  const held = ev => MAC ? ev.metaKey : ev.ctrlKey;
  const holding = on => document.body.classList.toggle('jumping', on);
  ['keydown', 'keyup', 'mousemove'].forEach(t => document.addEventListener(t, ev => holding(held(ev)), {passive: true}));
  window.addEventListener('blur', () => holding(false));
  document.addEventListener('click', ev => {
    const name = held(ev) && ev.target.closest('.nv');
    if (!name) return;
    ev.preventDefault();
    ev.stopPropagation();
    follow(+name.dataset.t, name.closest('.ex'), +name.closest('.ln').dataset.l);
  }, true);

  function open(id, focus = true) {
    if (!D.nodes[id]) return;
    if (dropTrail() || current !== id) render(id);
    current = id;
    document.querySelectorAll('.node').forEach(n => n.setAttribute('aria-expanded', n.dataset.id === id));
    drawer.classList.add('open');
    // Focus lands on the first card's title, as Alt+Shift+Down from no current card would, and on the drawer title when there are no cards
    if (focus) requestAnimationFrame(() => { walked = null; if (!step(1, true, false)) drawer.querySelector('#d-title').focus({preventScroll: true}); });
    light();
  }
  function close() {
    if (!current) return;
    dropTrail();
    drawer.classList.remove('open');
    document.querySelectorAll('.node').forEach(n => n.setAttribute('aria-expanded', 'false'));
    const back = opener || nodeEls(current)[0];
    current = null; opener = null;
    light();
    back && back.focus({preventScroll: true});
  }
  const go = id => { if (location.hash !== '#' + id || historyTrail().length) history.pushState(null, '', '#' + id); open(id); };
  const shut = () => { if (location.hash) history.pushState(null, '', location.pathname + location.search); close(); };

  // One place flips the switch, whether it was clicked or Alt+H was pressed, so the page, the remembered value and every switch agree
  function setHl(on) {
    hl = on;
    showHl();
    document.querySelectorAll('input[data-hl]').forEach(i => { i.checked = on; });
    try { localStorage.setItem(HL_KEY, hl ? 'on' : 'off'); } catch (_) {}
  }
  document.addEventListener('change', ev => { if (ev.target.matches('input[data-hl]')) setHl(ev.target.checked); });
  // Matched on the key's place, since Alt+H types a different character on a Mac, and left alone while the reviewer types
  const typing = t => !!t && !!t.closest && (t.isContentEditable || !!t.closest('textarea, select, [contenteditable=""], [contenteditable="true"]')
    || (t.tagName === 'INPUT' && !['checkbox', 'radio', 'button', 'submit', 'reset'].includes(t.type)));
  document.addEventListener('keydown', ev => {
    if (ev.code !== 'KeyH' || !ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.repeat || typing(ev.target)) return;
    ev.preventDefault();
    setHl(!hl);
  });
  // Alt+E acts on the caller, test or helper row that holds focus, the innermost one, opening it first when it is closed. Else on the excerpt that holds focus, else on the focused card's, else on the box last clicked in or expanded while it is on screen, else on the card walked to last, else on the one with the most room on screen in the open drawer. A card's hidden lines are shown first.
  const roomOf = ex => { const r = ex.getBoundingClientRect(), d = drawer.getBoundingClientRect(); return Math.min(r.bottom, d.bottom) - Math.max(r.top, d.top); };
  const showing = ex => !ex.hidden && !ex.closest('details:not([open])');
  const onScreen = ex => showing(ex) && roomOf(ex) > 0;
  // The box a card answers Alt+E with, hidden or not. Null when its lines are hidden and it has no whole file, so no other box is acted on, and undefined when another box should be.
  function cardBox(card) {
    const show = card && card.querySelector('.show');
    if (!show) return;
    const own = card.querySelector(':scope > .ex');
    if (rowOf(own)) return own;
    if (show.getAttribute('aria-expanded') !== 'true') return null;
  }
  document.addEventListener('keydown', ev => {
    if (ev.code !== 'KeyE' || !ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.repeat || typing(ev.target) || !current) return;
    // In the file view of a jump, the whole file already shows, so the key goes back as it does from a card's whole file
    if (drawer.querySelector('[data-back]')) { ev.preventDefault(); stepBack(); return; }
    land();
    // The card's own excerpt is left alone while a row holds focus, a link to another file included
    const at = ev.target.closest && ev.target.closest('details.helper, a.helper, details.site');
    if (at) { if (wholeRow(at)) ev.preventDefault(); return; }
    const mine = ev.target.closest && ev.target.closest('.ex');
    const focused = document.activeElement && document.activeElement.closest && document.activeElement.closest('.looks > li');
    const last = lastBox && rowOf(lastBox) && onScreen(lastBox) ? lastBox : undefined;
    let ex = mine && rowOf(mine) && showing(mine) ? mine : focused ? cardBox(focused) : last;
    if (ex === undefined) ex = cardBox(walked);
    if (ex === undefined) ex = [...drawer.querySelectorAll('.ex')].filter(e => rowOf(e) && onScreen(e)).sort((a, b) => roomOf(b) - roomOf(a))[0];
    if (!ex) return;
    ev.preventDefault();
    const hidden = ex.hidden && ex.closest('.looks > li');
    if (hidden) openWhole(hidden, () => { toggleCode(hidden.querySelector('.show'), false); return ex; });
    else toggleWhole(rowOf(ex).querySelector('.xbtn'));
  });
  // False when the row has no whole file to show
  function wholeRow(row) {
    const s = D.sites[row.dataset.s] || D.helpers[row.dataset.h];
    if (!s || !D.files[s.path]) return false;
    if (row.open) toggleWhole(row.querySelector(':scope > .sb > .xp > .xbtn'));
    else openWhole(row, () => { row.open = true; fillRow(row); return row.querySelector(':scope > .sb > .ex'); });
    return true;
  }
  // Alt+Up and Alt+Down walk each card title, then its "Called from" summary, open or closed, then each caller while the list is open, then its "Tested by" summary and tests the same way, an open test followed by its helpers. Alt+Shift+Up and Alt+Shift+Down walk the titles alone and are the only keys that accept Shift.
  // Alt+L, Alt+R and Alt+T act on the current card, Alt+P and Alt+N press Previous and Next. Alt+C is taken by the claude.ai viewer before the page sees it.
  // The current card holds focus, a caller included, else it is the last one walked to, else the first.
  const cardsOf = () => [...drawer.querySelectorAll('.looks > li')];
  const cardHeld = () => {
    const cs = cardsOf(), held = document.activeElement && document.activeElement.closest && document.activeElement.closest('.looks > li');
    return cs.includes(held) ? held : cs.includes(walked) ? walked : null;
  };
  const cardNow = () => cardHeld() || cardsOf()[0];
  const DRAWER_KEYS = {
    ArrowDown: ev => step(1, ev.shiftKey), ArrowUp: ev => step(-1, ev.shiftKey),
    KeyL: () => { const b = cardNow() && cardNow().querySelector('.show'); if (b) toggleCode(b); return !!b; },
    KeyR: () => { const d = cardNow() && cardNow().querySelector('details.callers'); if (d) setRel(d, !d.open); return !!d; },
    KeyT: () => { const d = cardNow() && cardNow().querySelector('details.tested'); if (d) setRel(d, !d.open); return !!d; },
    KeyP: () => { const b = drawer.querySelector('.dn button:not(.nx)'); if (b) b.click(); return !!b; },
    KeyN: () => { const b = drawer.querySelector('.dn .nx'); if (b) b.click(); return !!b; },
  };
  // The toggle event fires later, so fill the list here and an Alt+Down right after finds it
  const setRel = (d, open) => { const was = d.open; d.open = open; if (open) { fillRel(d); if (!was) revealOpened(d); } };
  const fillRow = row => row.classList.contains('helper') ? fillHelper(row) : fillSite(row);
  const openSite = site => { site.open = true; fillRow(site); revealOpened(site); };
  const fillRel = d => FILL[d.classList.contains('tested') ? 'tested' : 'callers'](d);
  const ALT_SHIFT_KEYS = {ArrowDown: 1, ArrowUp: 1};
  // Page order: each card's title, its "Called from" summary, then its callers while the list is open, then its "Tested by" summary and its tests, each open test followed by its helpers
  const HELPERS = 'details.rel[open] > .sites > details.site[open] > .sb > .helpers';
  const STOPS = `details.rel > summary, details.rel[open] > .sites > details.site > summary, ${HELPERS} > details.helper > summary, ${HELPERS} > a.helper`;
  const stopsOf = cardsOnly => cardsOf().flatMap(c => [c.querySelector('h4'),
    ...(cardsOnly ? [] : [...c.querySelectorAll(STOPS)])]);
  function step(d, cardsOnly, scroll = true) {
    const stops = stopsOf(cardsOnly), held = cardHeld(), at = document.activeElement;
    let i = -1;
    if (held) {
      const mine = at && at.closest && at.closest('details.rel > .sites > details.site');
      const helper = at && at.closest && at.closest('.helpers > details.helper, .helpers > a.helper');
      const here = cardsOnly ? held.querySelector('h4')
        : helper ? (helper.matches('a') ? helper : helper.querySelector(':scope > summary'))
        : mine ? mine.querySelector(':scope > summary')
        : at && at.matches && at.matches('details.rel > summary') ? at : held.querySelector('h4');
      i = stops.indexOf(here);
      if (i < 0) i = stops.indexOf(held.querySelector('h4'));
    }
    const to = held ? stops[i + d] : stops[0];
    if (to) { walked = to.closest('.looks > li'); to.focus({preventScroll: true}); if (scroll) to.scrollIntoView({block: 'nearest'}); }
    return stops.length > 0;
  }
  document.addEventListener('keydown', ev => {
    const act = DRAWER_KEYS[ev.code];
    if (!act || !ev.altKey || ev.ctrlKey || ev.metaKey || (ev.shiftKey && !ALT_SHIFT_KEYS[ev.code]) || ev.repeat || typing(ev.target) || !current) return;
    if (!ev.target.closest || ev.target.closest('.nc, #tray') || (ev.shiftKey && !drawer.contains(ev.target))) return;
    ev.preventDefault();
    act(ev);
  });
  // Bare Right and Left act on a card title (show or hide its lines), the "Called from" and "Tested by" summaries (open or close them, and Right on an open list opens its first caller and moves there) and a caller (open or close it, and once it is closed Left closes the whole list). A helper row opens and closes the same way, and Left on a closed one or a link closes its test. Elsewhere the arrows keep scrolling
  document.addEventListener('keydown', ev => {
    if ((ev.key !== 'ArrowRight' && ev.key !== 'ArrowLeft') || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || !current) return;
    const t = ev.target, right = ev.key === 'ArrowRight';
    if (!t.matches || !drawer.contains(t)) return;
    if (t.matches('.helpers > details.helper > summary, .helpers > a.helper')) {
      const row = t.matches('a') ? null : t.parentElement;
      if (right && !row) return;
      ev.preventDefault();
      if (right && !row.open) openSite(row);
      else if (right || (row && row.open)) row.open = right;
      else {
        // Left on a closed helper closes its test, as Left on a closed test closes the list
        const test = t.closest('details.site');
        test.open = false;
        test.querySelector(':scope > summary').focus({preventScroll: true});
      }
    } else if (t.matches('details.site > summary')) {
      ev.preventDefault();
      const site = t.parentElement;
      if (!right && !site.open) {
        const list = site.closest('details.rel');
        list.open = false;
        list.querySelector(':scope > summary').focus({preventScroll: true});
      } else if (right && !site.open) openSite(site);
      else site.open = right;
    } else if (t.matches('details.rel > summary')) {
      ev.preventDefault();
      const list = t.parentElement, wasOpen = list.open;
      setRel(list, right);
      // Right on an open list opens the first caller and moves there
      const first = right && wasOpen && list.querySelector(':scope > .sites > details.site > summary');
      if (first) { openSite(first.parentElement); walked = first.closest('.looks > li'); first.focus({preventScroll: true}); }
    } else if (t.matches('.looks > li > h4')) {
      const b = t.parentElement.querySelector('.show');
      if (!b) return;
      ev.preventDefault();
      if ((b.getAttribute('aria-expanded') === 'true') !== right) toggleCode(b);
    }
  });
  // The toggle event comes after the code that opened a section, so only a click on its summary is left to the listener below. Script that opens one reveals it itself, and a drawer that renders opens none.
  let clicked = null;
  document.addEventListener('click', ev => {
    const box = ev.target.closest('.ex');
    if (box) lastBox = box;
    const sum = ev.target.closest('details.rel > summary, details.site > summary, details.helper > summary');
    if (sum) clicked = sum.parentElement;
    const node = ev.target.closest('.node');
    if (node) { opener = node; go(node.dataset.id); return; }
    const to = ev.target.closest('[data-go]');
    if (to) { go(to.dataset.go); return; }
    if (ev.target.closest('[data-close]')) { shut(); return; }
    if (ev.target.closest('[data-back]')) { stepBack(); return; }
    const show = ev.target.closest('.show');
    if (show) { toggleCode(show); return; }
    const xb = ev.target.closest('.xbtn');
    if (xb) { toggleWhole(xb); return; }
    const a = ev.target.closest('a[href^="#"]');
    if (a && D.nodes[a.getAttribute('href').slice(1)]) { ev.preventDefault(); opener = a; go(a.getAttribute('href').slice(1)); return; }
    // A click outside the drawer closes it, unless it ends a text selection or its target left the page while the click was handled
    if (current && ev.target.isConnected && !drawer.contains(ev.target) && !(ev.target.closest && ev.target.closest('#tray, #grip')) && !String(getSelection())) shut();
  });
  document.addEventListener('toggle', ev => {
    const det = ev.target;
    if (!det.matches || !det.matches('details.rel, details.site, details.helper')) return;
    const byClick = clicked === det;
    clicked = null;
    // A click closes with the pointer already on the summary, so only a key brings it back into view
    if (!det.open) {
      forget(det.querySelector(':scope > .sb > .ex'));
      if (!quiet.delete(det) && !byClick && drawer.contains(det)) showSummary(det);
      return;
    }
    if (det.matches('details.rel')) fillRel(det);
    else { fillRow(det); lastBox = det.querySelector(':scope > .sb > .ex'); }
    if (byClick) revealOpened(det);
  }, true);
  // Esc goes back one jump first. After the jumps it takes a whole file back the way its button does, the focused row's first, then the focused box's, the held card's, and the one expanded last. It closes the drawer when no whole file shows.
  const wholes = scope => [...scope.querySelectorAll('.xp.is-full')].map(x => x.previousElementSibling).filter(showing);
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || !current || (ev.target.closest && ev.target.closest('.nc, #tray'))) return;
    if (trail.length) { ev.preventDefault(); if (!ev.repeat) stepBack(); return; }
    const held = cardHeld(), t = ev.target;
    const row = t.closest && t.closest('details.helper, details.site');
    const own = row && row.querySelector(':scope > .sb > .ex:has(+ .xp.is-full)');
    const near = t.closest && t.closest('.ex:has(+ .xp.is-full)');
    const ex = (own && showing(own) && own) || (near && showing(near) && near) || (held && wholes(held)[0]) || wholes(drawer).sort((a, b) => b.dataset.expansion - a.dataset.expansion)[0];
    if (ex) { ev.preventDefault(); toggleWhole(rowOf(ex).querySelector('.xbtn')); return; }
    shut();
  });
  // Walking the map. One box holds tabindex 0 and follows focus, so Tab reaches the map in one stop. Alt+Shift and an arrow move to the nearest box that way, measured between box centres on screen, and only while focus is outside the drawer, where Alt+Shift+Up and Down keep stepping card titles. Right and Enter open the focused box, Left closes it
  const MAP_KEYS = 'Alt+Shift+ArrowRight Alt+Shift+ArrowLeft Alt+Shift+ArrowUp Alt+Shift+ArrowDown ArrowRight Enter ArrowLeft';
  const MAP_TIP = 'Alt+Shift+arrows move between boxes, Right or Enter opens, Left closes';
  // The "Background reading" and "Docs and config" rows sit outside the map element, so the walk takes boxes from them too, in page order
  const WALK = '.first .node, #map .node, .after .node';
  const walkBoxes = () => [...document.querySelectorAll(WALK)];
  const mapBoxes = () => walkBoxes().filter(n => n.getClientRects().length);
  const rove = to => walkBoxes().forEach(n => { n.tabIndex = n === to ? 0 : -1; });
  walkBoxes().forEach(n => { n.setAttribute('aria-keyshortcuts', MAP_KEYS); n.title = MAP_TIP; });
  rove(walkBoxes()[0]);
  document.addEventListener('focusin', ev => { const n = ev.target.closest && ev.target.closest(WALK); if (n) rove(n); });
  const MAP_DIRS = {ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1]};
  function walkMap(code) {
    const boxes = mapBoxes(), at = document.activeElement && document.activeElement.closest && document.activeElement.closest('.node');
    if (!at || !boxes.includes(at)) { if (boxes[0]) boxes[0].focus({preventScroll: true}), boxes[0].scrollIntoView({block: 'nearest'}); return; }
    const [dx, dy] = MAP_DIRS[code], mid = n => { const r = n.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; };
    const [ax, ay] = mid(at), from = at.getBoundingClientRect();
    let best = null, bestCost = Infinity;
    for (const n of boxes) {
      if (n === at) continue;
      const [x, y] = mid(n), along = (x - ax) * dx + (y - ay) * dy, across = Math.abs((x - ax) * dy - (y - ay) * dx), r = n.getBoundingClientRect();
      // Sideways stays in the row (the boxes overlap vertically), up and down only reach boxes wholly above or below
      const fits = dx ? r.top < from.bottom && r.bottom > from.top : dy > 0 ? r.top >= from.bottom - 2 : r.bottom <= from.top + 2;
      if (!fits || along < 1) continue;
      const cost = along + 3 * across;
      if (cost < bestCost) { best = n; bestCost = cost; }
    }
    if (best) { best.focus({preventScroll: true}); best.scrollIntoView({block: 'nearest', inline: 'nearest'}); }
  }
  document.addEventListener('keydown', ev => {
    const t = ev.target;
    if (!t.closest || typing(t) || drawer.contains(t) || t.closest('.nc, #tray') || ev.ctrlKey || ev.metaKey) return;
    if (MAP_DIRS[ev.code] && ev.altKey && ev.shiftKey) {
      if (ev.repeat) return;
      ev.preventDefault();
      walkMap(ev.code);
      return;
    }
    const node = t.closest('.node');
    if (!node || !node.matches(WALK) || ev.altKey || ev.shiftKey || ev.repeat) return;
    const open = current === node.dataset.id;
    if (ev.key === 'ArrowRight') { ev.preventDefault(); opener = node; go(node.dataset.id); }
    else if (ev.key === 'ArrowLeft' && open) { ev.preventDefault(); opener = node; shut(); }
  });
  map.addEventListener('pointerover', ev => { const n = ev.target.closest('.node'); const id = n ? n.dataset.id : null; if (hovered !== id) { hovered = id; light(); } });
  map.addEventListener('pointerleave', () => { hovered = null; light(); });
  map.addEventListener('focusin', ev => { const n = ev.target.closest('.node'); if (n) { hovered = n.dataset.id; light(); } });
  map.addEventListener('focusout', () => { hovered = null; light(); });
  // Opening a card drops the jumps, so a step within the same card only retraces them
  window.addEventListener('popstate', () => {
    stepping = false;
    const id = location.hash.slice(1);
    if (!D.nodes[id]) { close(); return; }
    if (current !== id) open(id, false);
    retrace(historyTrail());
  });
  // The drawer's width, set by dragging its left edge or with the arrow keys, kept per viewer when the browser lets it
  const W_KEY = 'pr-focus-drawer-width', grip = document.getElementById('grip');
  const dflt = () => Math.min(1200, Math.max(560, innerWidth * .72));
  const wMin = () => Math.min(420, dflt()), wMax = () => Math.max(dflt(), innerWidth - 360);
  const fit = w => Math.round(Math.min(wMax(), Math.max(wMin(), w)));
  let width = null;
  try { const w = parseInt(localStorage.getItem(W_KEY), 10); if (w > 0) width = w; } catch (_) {}
  function setWidth(w, keep = true) {
    width = w === null ? null : fit(w);
    const now = width === null ? Math.round(dflt()) : width;
    if (width === null) document.documentElement.style.removeProperty('--dw'); else document.documentElement.style.setProperty('--dw', width + 'px');
    grip.setAttribute('aria-valuemin', Math.round(wMin())); grip.setAttribute('aria-valuemax', Math.round(wMax())); grip.setAttribute('aria-valuenow', now);
    if (keep) try { width === null ? localStorage.removeItem(W_KEY) : localStorage.setItem(W_KEY, width); } catch (_) {}
  }
  setWidth(width, false);
  addEventListener('resize', () => setWidth(width, false));
  grip.addEventListener('pointerdown', ev => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    grip.setPointerCapture(ev.pointerId);
    document.documentElement.classList.add('resizing');
  });
  grip.addEventListener('pointermove', ev => { if (grip.hasPointerCapture(ev.pointerId)) setWidth(innerWidth - ev.clientX, false); });
  const endDrag = ev => { if (!grip.hasPointerCapture(ev.pointerId)) return; grip.releasePointerCapture(ev.pointerId); document.documentElement.classList.remove('resizing'); setWidth(width === null ? dflt() : width); };
  grip.addEventListener('pointerup', endDrag);
  grip.addEventListener('pointercancel', endDrag);
  grip.addEventListener('dblclick', () => setWidth(null));
  grip.addEventListener('keydown', ev => {
    const step = ev.shiftKey ? 96 : 24, cur = width === null ? dflt() : width;
    if (ev.key === 'ArrowLeft') setWidth(cur + step);
    else if (ev.key === 'ArrowRight') setWidth(cur - step);
    else if (ev.key === 'Home' || ev.key === 'End') setWidth(null);
    else return;
    ev.preventDefault();
  });
  const start = location.hash.slice(1);
  if (D.nodes[start]) open(start, false);
})();
