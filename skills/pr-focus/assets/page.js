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
    const rel = new Set();
    for (const p of eg.children) {
      const uses = on && (p.dataset.srcs ? p.dataset.srcs.split(',').includes(id) : p.dataset.a === id), usedBy = on && p.dataset.b === id;
      p.classList.toggle('on', uses || usedBy);
      p.classList.toggle('uses', uses);
      p.classList.toggle('usedby', usedBy);
      if (uses) rel.add(p.dataset.b);
      if (usedBy && p.dataset.a) rel.add(p.dataset.a);
    }
    for (const n of map.querySelectorAll('.node')) {
      n.classList.toggle('lit', n.dataset.id === id);
      n.classList.toggle('rel', rel.has(n.dataset.id));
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
  const TESTED_SCAN = 'Found by name and receiver in the test files at the head. A test that reaches the code another way is not listed, and one that only shares a name may be. Tests listed as through a caller come from the callers shown above.';
  const places = n => `${n} ${n === 1 ? 'place' : 'places'}`;
  const LEVELS = {api: 'API', integration: 'integration', unit: 'unit'};
  // A test row names its level, and how it reaches the code when that is not a direct call: through a caller of the code, or by naming the controller
  const VIA = {through: via => `through ${esc(via)}`, controller: () => 'names the controller'};
  function siteHTML(k, how, via) {
    const s = D.sites[k];
    const where = s.kind === 'file' ? '' : s.lines.length === 1 ? `line ${s.lines[0]}` : `lines ${s.lines.join(', ')}`;
    const name = s.kind === 'file' ? `<b>${wbr(s.name)}</b>` : `${esc(s.cls)}.<b>${wbr(s.name)}</b>`;
    return `<details class="site" data-s="${k}"><summary aria-keyshortcuts="ArrowRight ArrowLeft">
        <span class="sn">${name}</span>
        ${s.level ? `<span class="entry lv-${s.level}">${LEVELS[s.level]}</span>` : ''}
        ${VIA[how] ? `<span class="in">${VIA[how](via)}</span>` : ''}
        ${s.within.length ? `<span class="in">inside ${s.within.map(w => `<code>${esc(w)}</code>`).join(', ')}</span>` : ''}
        ${s.entry ? `<span class="entry">${esc(s.entry)}</span>` : ''}
        <span class="ln">${where}</span></summary><div class="sb"></div></details>`;
  }
  let testBoxes = 0;
  function fillSite(det) {
    const s = D.sites[det.dataset.s], sb = det.querySelector(':scope > .sb');
    if (sb.childElementCount) return;
    // A caller shows its own code and where its call starts, never its callers, so the list stays one level deep
    const next = s.calls.length || s.level ? ''
      : s.entry ? `<p class="start">The call starts here, at a ${esc(s.entry)}.</p>` : '<p class="start">No caller found in the main code.</p>';
    const w = s.whole && D.methods[s.whole], id = `t${++testBoxes}`;
    sb.innerHTML = `<div class="ex"${w ? ` id="ex-${id}" data-site="${det.dataset.s}"` : ''} ${exAttrs(s.path, s.start, s.lang)}>${codeHTML(s.text, s.start, s.lang, s.lines, s)}</div>
      ${w ? `<div class="xp">${expander(id, false, w.n, s.start, s.end, 'test')}</div>` : ''}
      <p class="gh">${s.new ? '<span class="newfile">New file</span>' : ''}<a href="${s.gh}" target="_blank" rel="noopener">${D.icon.ext}Open lines ${s.start} to ${s.end} on GitHub</a></p>${w && w.gh ? `<p class="gh rest" hidden><a href="${w.gh}" target="_blank" rel="noopener">${D.icon.ext}Open the other ${w.rest} ${w.rest === 1 ? 'line' : 'lines'} of the test on GitHub</a></p>` : ''}${next}`;
    excerptReady(sb.querySelector('.ex'));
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
  function testedSummary(t) {
    if (!t.total) return `No test names this function${t.entry ? ' or its controller' : ''}`;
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
      </div><div class="ex" id="ex-${k}" hidden></div>${D.files[l.code.path] ? '<div class="xp" hidden></div>' : ''}
      ${l.calls && l.calls.length ? `<details class="rel callers" data-k="${k}"><summary aria-keyshortcuts="Alt+R ArrowRight ArrowLeft" title="Alt+R">${D.icon.flow}<span>Called from ${places(l.calls.length)}${reach(l.calls)}</span><kbd aria-hidden="true">Alt+R</kbd></summary><div class="sites"></div></details>` : ''}
      ${l.tests ? `<details class="rel tested" data-k="${k}"><summary aria-keyshortcuts="Alt+T ArrowRight ArrowLeft" title="Alt+T">${D.icon.check}<span>${testedSummary(l.tests)}</span><kbd aria-hidden="true">Alt+T</kbd></summary><p class="scan">${TESTED_SCAN}</p><div class="sites"></div></details>` : ''}` : ''}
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
  }
  // The control under a code card's excerpt, and above the whole file, that swaps one for the other.
  // The row under a code card's excerpt box, outside its horizontal scroll, that swaps the excerpt and the whole file.
  const expander = (k, full, count, a, b, what = 'file') => `<button type="button" class="xbtn" aria-expanded="${full}" aria-controls="ex-${k}" aria-keyshortcuts="Alt+E" title="Alt+E" data-x="${k}">${D.icon[full ? 'collapse' : 'expand']}<span>${
    full ? `Show lines ${a} to ${b} only` : `Show the whole ${what} (${count} lines)`}</span><kbd aria-hidden="true">Alt+E</kbd></button>`;
  const rowOf = ex => ex.nextElementSibling && ex.nextElementSibling.matches('.xp') ? ex.nextElementSibling : null;
  // Draws a card's excerpt, or its whole file when `full`, into the card's box and tells the line notes about it.
  // The rows of the first excerpt line keep their place on screen, so the code the card is about does not jump.
  // What an excerpt box draws: its own lines `c`, the whole `f` they swap with, the lines tinted as a hit, and what `f` is
  function sourceOf(ex) {
    if (ex.dataset.site) { const s = D.sites[ex.dataset.site]; return {c: s, f: D.methods[s.whole], hits: s.lines, what: 'test'}; }
    const c = D.nodes[current].look[+ex.id.slice(3)].code;
    return {c, f: D.files[c.path], hits: [], what: 'file'};
  }
  function fillCode(ex, full, keep) {
    const {c, f, hits, what} = sourceOf(ex), k = ex.id.slice(3);
    const mark = () => ex.querySelector(`.ln[data-l="${c.start}"]`);
    const top = keep && mark() ? mark().getBoundingClientRect().top : null;
    const m = f ? (f.new ? {} : f) : c;
    if (full) {
      ex.innerHTML = codeHTML(f.text, f.start || 1, c.lang, hits, m, [c.start, c.end], what === 'test');
      ex.dataset.start = f.start || 1;
    } else {
      ex.innerHTML = codeHTML(c.text, c.start, c.lang, hits, c);
      ex.dataset.start = c.start;
    }
    ex.classList.toggle('full', !!full);
    const row = rowOf(ex);
    if (row) { row.innerHTML = expander(k, !!full, f.n, c.start, c.end, what); row.classList.toggle('is-full', !!full); row.hidden = ex.hidden; }
    const rest = ex.parentElement.querySelector(':scope > .rest');
    if (rest) rest.hidden = !full;
    ex.dataset.path = c.path; ex.dataset.lang = c.lang;
    ex.setAttribute('role', 'group'); ex.setAttribute('aria-label', `Code of ${c.path.split('/').pop()}, line numbers add a note`);
    if (top !== null && mark()) drawer.scrollTop += mark().getBoundingClientRect().top - top;
    excerptReady(ex);
  }
  // Expanding remembers where the card sat in the drawer and scrolls to the card's lines when too little of them shows. Collapsing scrolls the card back to where it sat.
  let expansions = 0;
  function toggleWhole(btn) {
    land();
    const ex = drawer.querySelector('#ex-' + btn.dataset.x), {c} = sourceOf(ex);
    // A test row sits back where it was, a card's file the same
    const card = ex.closest('details.site') || ex.closest('li');
    const full = btn.getAttribute('aria-expanded') !== 'true';
    const sat = card.getBoundingClientRect().top - drawer.getBoundingClientRect().top;
    fillCode(ex, full, true);
    if (full) {
      ex.dataset.sat = sat; ex.dataset.expansion = ++expansions;
      const g = ex.querySelector(`.gl[data-l="${c.start}"]`); ex.querySelectorAll('.gl[tabindex="0"]').forEach(b => b.tabIndex = -1); g.tabIndex = 0; g.focus({preventScroll: true});
      const first = ex.querySelector(`.ln[data-l="${c.start}"]`);
      // A test that fits in the drawer shows from its own first line, a longer one or a file shows its lines
      if (ex.dataset.site && ex.getBoundingClientRect().height <= visibleHeight() - 12) reveal(ex.querySelector('.ln'), ex, ex, true);
      else reveal(first, first, ex.querySelector(`.ln[data-l="${c.end}"]`));
    } else {
      rowOf(ex).querySelector('.xbtn').focus({preventScroll: true});
      if (ex.dataset.sat) scrollDrawer(drawer.scrollTop + card.getBoundingClientRect().top - drawer.getBoundingClientRect().top - ex.dataset.sat);
      delete ex.dataset.sat;
    }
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
  const revealOpened = det => { const s = det.querySelector(':scope > summary'); reveal(s, det, det); };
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
    btn.setAttribute('aria-expanded', open);
    btn.querySelector('span').textContent = `${open ? 'Hide' : 'Show'} lines ${l.code.start} to ${l.code.end}`;
    if (open && reveal) revealCode(btn);
  }
  function open(id, focus = true) {
    if (!D.nodes[id]) return;
    if (current !== id) render(id);
    current = id;
    document.querySelectorAll('.node').forEach(n => n.setAttribute('aria-expanded', n.dataset.id === id));
    drawer.classList.add('open');
    // Focus lands on the first card's title, as Alt+Shift+Down from no current card would, and on the drawer title when there are no cards
    if (focus) requestAnimationFrame(() => { walked = null; if (!step(1, true, false)) drawer.querySelector('#d-title').focus({preventScroll: true}); });
    light();
  }
  function close() {
    if (!current) return;
    drawer.classList.remove('open');
    document.querySelectorAll('.node').forEach(n => n.setAttribute('aria-expanded', 'false'));
    const back = opener || nodeEls(current)[0];
    current = null; opener = null;
    light();
    back && back.focus({preventScroll: true});
  }
  const go = id => { if (location.hash !== '#' + id) history.pushState(null, '', '#' + id); open(id); };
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
  // Alt+E acts on the excerpt that holds focus, else on the held card's, showing its lines first when they are hidden, else on the one with the most room on screen in the open drawer
  const roomOf = ex => { const r = ex.getBoundingClientRect(), d = drawer.getBoundingClientRect(); return Math.min(r.bottom, d.bottom) - Math.max(r.top, d.top); };
  document.addEventListener('keydown', ev => {
    if (ev.code !== 'KeyE' || !ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.repeat || typing(ev.target) || !current) return;
    land();
    // On a test row, or inside its excerpt, Alt+E presses that row's button, opening the row first when it is closed
    const row = ev.target.closest && ev.target.closest('details.site');
    if (row && row.closest('details.tested') && D.sites[row.dataset.s].whole) {
      ev.preventDefault();
      if (!row.open) { row.open = true; fillSite(row); }
      toggleWhole(row.querySelector('.xp .xbtn'));
      return;
    }
    const mine = ev.target.closest && ev.target.closest('.ex');
    const cards = [...drawer.querySelectorAll('.looks > li > .ex:not([hidden])')].filter(rowOf);
    // On a held card whose lines are still hidden, one press shows them and swaps to the whole file
    const held = cardHeld(), show = held && held.querySelector('.show');
    if (show && show.getAttribute('aria-expanded') !== 'true' && !mine) {
      const ex = held.querySelector('.ex');
      if (!rowOf(ex)) return;
      ev.preventDefault();
      toggleCode(show, false);
      toggleWhole(rowOf(ex).querySelector('.xbtn'));
      return;
    }
    const own = held && held.querySelector(':scope > .ex:not([hidden])');
    const ex = mine && rowOf(mine) ? mine : own && rowOf(own) ? own : cards.map(e => [roomOf(e), e]).filter(([r]) => r > 0).sort((a, b) => b[0] - a[0]).map(([, e]) => e)[0];
    if (!ex) return;
    ev.preventDefault();
    toggleWhole(rowOf(ex).querySelector('.xbtn'));
  });
  // Alt+Up and Alt+Down walk each card title, then its "Called from" summary, open or closed, then each caller while the list is open, then its "Tested by" summary and tests the same way. Alt+Shift+Up and Alt+Shift+Down walk the titles alone and are the only keys that accept Shift.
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
  const openSite = site => { site.open = true; fillSite(site); revealOpened(site); };
  const fillRel = d => FILL[d.classList.contains('tested') ? 'tested' : 'callers'](d);
  const ALT_SHIFT_KEYS = {ArrowDown: 1, ArrowUp: 1};
  // Page order: each card's title, its "Called from" summary, then its callers while the list is open, then its "Tested by" summary and its tests
  const stopsOf = cardsOnly => cardsOf().flatMap(c => [c.querySelector('h4'),
    ...(cardsOnly ? [] : [...c.querySelectorAll('details.rel > summary, details.rel[open] > .sites > details.site > summary')])]);
  function step(d, cardsOnly, scroll = true) {
    const stops = stopsOf(cardsOnly), held = cardHeld(), at = document.activeElement;
    let i = -1;
    if (held) {
      const mine = at && at.closest && at.closest('details.rel > .sites > details.site');
      const here = cardsOnly ? held.querySelector('h4')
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
  // Bare Right and Left act on a card title (show or hide its lines), the "Called from" and "Tested by" summaries (open or close them, and Right on an open list opens its first caller and moves there) and a caller (open or close it, and once it is closed Left closes the whole list). Elsewhere the arrows keep scrolling
  document.addEventListener('keydown', ev => {
    if ((ev.key !== 'ArrowRight' && ev.key !== 'ArrowLeft') || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || !current) return;
    const t = ev.target, right = ev.key === 'ArrowRight';
    if (!t.matches || !drawer.contains(t)) return;
    if (t.matches('details.site > summary')) {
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
    const sum = ev.target.closest('details.rel > summary, details.site > summary');
    if (sum) clicked = sum.parentElement;
    const node = ev.target.closest('.node');
    if (node) { opener = node; go(node.dataset.id); return; }
    const to = ev.target.closest('[data-go]');
    if (to) { go(to.dataset.go); return; }
    if (ev.target.closest('[data-close]')) { shut(); return; }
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
    if (!det.matches || !det.matches('details.rel, details.site')) return;
    const byClick = clicked === det;
    clicked = null;
    // A click closes with the pointer already on the summary, so only a key brings it back into view
    if (!det.open) { if (!byClick && drawer.contains(det)) showSummary(det); return; }
    if (det.matches('details.rel')) fillRel(det);
    else fillSite(det);
    if (byClick) revealOpened(det);
  }, true);
  // Esc collapses a whole file back to the card's lines, the held card's first, else the one expanded last, and closes the drawer when no whole file shows
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || !current || (ev.target.closest && ev.target.closest('.nc, #tray'))) return;
    const held = cardHeld(), wide = '.ex.full:not([hidden])';
    const ex = (ev.target.closest && ev.target.closest('.ex.full')) || (held && held.querySelector(wide)) || [...drawer.querySelectorAll(wide)].sort((a, b) => b.dataset.expansion - a.dataset.expansion)[0];
    if (ex && rowOf(ex)) { ev.preventDefault(); toggleWhole(rowOf(ex).querySelector('.xbtn')); return; }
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
  window.addEventListener('popstate', () => { const id = location.hash.slice(1); D.nodes[id] ? open(id, false) : close(); });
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
