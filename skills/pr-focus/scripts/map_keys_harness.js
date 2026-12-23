// Runs the real assets/page.js against a small DOM stub to drive the keys that walk the review map.
// Input on stdin: {js, scenario}. scenario.boxes is [{id, x, y, w, h, where}], the on-screen rectangles of the map's boxes in reading order.
// where is "first" (a div.first before the map, the Background reading row), "after" (a div.after after it, the Docs and config row) or absent (the map).
// scenario.edges is [{a, b}], arrows drawn between boxes, a using b. A snapshot's classes lists each box's classes.
// scenario.steps is a list of {point: label} (move the pointer onto an element) or {focus: label} (focus an element like a click would) or {key: {code, key, alt, shift, ctrl, meta, repeat}, target: label}
// (the key goes to the focused element unless target names another). Output on stdout: one snapshot per step.
// A box may also carry cards (how many cards its drawer has, default 2) and code (true gives each card a Show lines button, its excerpt already drawn).
// Labels: node:ID, d-title, card:TITLE (a card heading in the open drawer), field (a text field outside the drawer), body.
// The drawer also gets the Previous and Next buttons of the reading order, and a snapshot's shown lists the excerpts that show.
// A scenario with a payload runs the page's own data instead of the synthetic one: the drawer and every list inside it are drawn by page.js
// from the real markup, parsed into the stub's elements (parseInto). Its steps may also be {open: boxId}, {click: selector}, {openDetails: selector}
// (opens a details element and fires its toggle event) and {focusSel: selector}, and a key step may name {targetSel: selector}. scenario.reads is
// {name: selector}, each snapshot then lists what those selectors match as {cls, id, hidden, open, expanded, text, dl, title, tag, tabindex, focused, kids, tags},
// where kids are the element children as tag.class.class (classes sorted) in page order and tags the tag of every element inside, text nodes left out of both.
// Layout: the stub has none, so a step {layout: [{sel, top, height, content}], scrollTop} feeds the rectangles page.js measures. The first rule whose selector the element
// matches gives its getBoundingClientRect (top, height) and its offsetHeight and clientHeight (height); content true means top is a position in the drawer's scrolling
// content, so the element moves with drawer.scrollTop. The drawer is assumed to sit at top 0 of the page. Rules persist while the drawer redraws its elements.
// Every drawer.scrollTo({top, behavior}) is recorded, and a snapshot's scrolls lists those the step made. Only a smooth scroll leaves scrollTop where it was, as a
// browser does while it moves; any other behavior sets it at once. scenario.reducedMotion false makes page.js ask for smooth (it is true by default, so 'auto').
// {closeDetails: selector} closes a details element the same way, firing its toggle event.
// A step {toggle: selector} fires the toggle event of a details element that script already opened or closed, as the browser does after the code that did it.
// {run: expression} evaluates it in the page and awaits it, and the snapshot's result is its value. scenario.summaryToggles true makes a script's
// summary.click() open or close its details and fire toggle, as a browser does.
// Environment assumption: a key on a focused button follows the browser's own rule, Enter that nothing prevented clicks it.
const vm = require('vm');

// The selectors page.js uses on the map and the drawer: a comma list of chains of compounds joined by a space or >, a compound being
// tag, #id, .class, [attr], [attr="v"], :not(compound), :has(+ compound) (the next sibling matches). Anything else throws so a new selector fails loudly instead of matching nothing.
function parseCompound(s) {
  const c = {tag: null, id: null, classes: [], attrs: [], not: [], hasNext: []};
  const re = /^(?:([a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:(\^?)=(?:"([^"]*)"|([^\]]*)))?\]|:has\(\+\s*([^()]*)\)|:not\(((?:[^()]|\([^)]*\))*)\))/;
  let rest = s;
  while (rest) {
    const m = re.exec(rest);
    if (!m) throw new Error(`stub cannot parse selector part ${JSON.stringify(s)}`);
    if (m[1]) c.tag = m[1].toLowerCase();
    else if (m[2]) c.id = m[2];
    else if (m[3]) c.classes.push(m[3]);
    else if (m[4]) c.attrs.push([m[4], m[6] !== undefined ? m[6] : m[7], m[5]]);
    else if (m[8] !== undefined) c.hasNext.push(parseCompound(m[8].trim()));
    else c.not.push(parseCompound(m[9]));
    rest = rest.slice(m[0].length);
  }
  return c;
}
function parseSelector(sel) {
  return sel.split(/,(?![^\[]*\])/).map(part => {
    const toks = part.trim().match(/(?:\[[^\]]*\]|\([^)]*\)|[^\s>\[(])+|>/g);
    const chain = [];
    let rel = ' ';
    for (const t of toks) { if (t === '>') rel = '>'; else { chain.push({rel, c: parseCompound(t)}); rel = ' '; } }
    return chain;
  });
}

class Fake {
  constructor(tag, label) {
    this.tagName = tag.toUpperCase(); this.label = label || tag; this.attrs = {}; this.dataset = {}; this.cls = new Set();
    this.children = []; this.parent = null; this.listeners = {}; this.hidden = false; this.rect = {left: 0, top: 0, width: 0, height: 0};
    this.tabIndex = tag === 'button' ? 0 : -1; this.title = ''; this.type = ''; this.isContentEditable = false; this.scrollTop = 0; this.focusCalls = 0;
  }
  get textContent() { return this._t !== undefined ? this._t : this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this._t = v; }
  get isConnected() { return true; }
  get id() { return this.attrs.id || ''; }
  get childElementCount() { return this.children.length; }
  get parentElement() { return this.parent; }
  get nextElementSibling() { const s = this.parent && this.parent.children; return s ? s[s.indexOf(this) + 1] || null : null; }
  click() {
    (this.doc.listeners.click || []).forEach(f => f({type: 'click', target: this, preventDefault() {}}));
    if (this.doc.summaryToggles && this.tagName === 'SUMMARY') { const d = this.parent; d.open = !d.open; (this.doc.listeners.toggle || []).forEach(f => f({type: 'toggle', target: d})); }
  }
  get classList() {
    const s = this.cls;
    return {add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c), toggle: (c, on) => { (on === undefined ? !s.has(c) : on) ? s.add(c) : s.delete(c); }};
  }
  set innerHTML(v) { this.children = []; if (this.onHtml) this.onHtml(this, v); }
  get innerHTML() { return ''; }
  get previousElementSibling() { const s = this.parent && this.parent.children; return s ? s[s.indexOf(this) - 1] || null : null; }
  attr(n) {
    if (n.startsWith('data-')) { const k = n.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase()); return this.dataset[k] === undefined ? null : String(this.dataset[k]); }
    if (n === 'hidden') return this.hidden ? '' : null;
    if (n === 'open') return this.open ? '' : null;
    if (n === 'tabindex' && this.attrs[n] !== undefined) return String(this.tabIndex);
    return this.attrs[n] === undefined ? null : this.attrs[n];
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attr(k); }
  add(child) { child.parent = this; this.children.push(child); return child; }
  append(...c) { c.forEach(x => this.add(x)); }
  replaceChildren(...c) { this.children = []; c.forEach(x => this.add(x)); }
  all() { return this.children.flatMap(c => [c, ...c.all()]); }
  one(c) {
    return (!c.tag || c.tag === this.tagName.toLowerCase()) && (!c.id || c.id === this.id) && c.classes.every(k => this.cls.has(k))
      && c.attrs.every(([n, v, op]) => { const a = this.attr(n); return v === undefined ? a !== null : op === '^' ? a !== null && a.startsWith(v) : a === v; }) && !c.not.some(n => this.one(n))
      && c.hasNext.every(n => !!this.nextElementSibling && this.nextElementSibling.one(n));
  }
  // `scope`, for a selector that starts with :scope >, is the element the first compound must be a child of
  chainMatches(chain, i, scope) {
    if (!this.one(chain[i].c)) return false;
    if (i === 0) return !scope || this.parent === scope;
    if (chain[i].rel === '>') return !!this.parent && this.parent.chainMatches(chain, i - 1, scope);
    for (let p = this.parent; p; p = p.parent) if (p.chainMatches(chain, i - 1, scope)) return true;
    return false;
  }
  matches(sel) { return parseSelector(sel).some(ch => this.chainMatches(ch, ch.length - 1)); }
  closest(sel) { for (let e = this; e; e = e.parent) if (e.matches(sel)) return e; return null; }
  contains(o) { for (let e = o; e; e = e.parent) if (e === this) return true; return false; }
  querySelectorAll(sel) {
    const m = /^:scope\s*>\s*(.+)$/.exec(sel.trim());
    return m ? this.all().filter(e => parseSelector(m[1]).some(ch => e.chainMatches(ch, ch.length - 1, this))) : this.all().filter(e => e.matches(sel));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  getClientRects() { return this.hidden ? [] : [this.rect]; }
  getBoundingClientRect() { const r = this.rectOf(); return {left: r.left, top: r.top, width: r.width, height: r.height, right: r.left + r.width, bottom: r.top + r.height}; }
  scrollIntoView() { this.scrolled = (this.scrolled || 0) + 1; }
  scrollTo(o) { (this.scrollCalls ||= []).push({top: o.top, behavior: o.behavior}); if (o.behavior !== 'smooth') this.scrollTop = o.top; }
  rectOf() {
    const rule = this.doc && this.doc.layout && this.doc.layout.find(l => this.matches(l.sel));
    return rule ? {left: 0, top: rule.top - (rule.content ? this.doc.drawerEl.scrollTop : 0), width: 0, height: rule.height} : this.rect;
  }
  get offsetHeight() { return this.rectOf().height; }
  get clientHeight() { return this.rectOf().height; }
  focus() {
    const prev = this.doc.activeElement;
    this.doc.activeElement = this;
    this.focusCalls++;
    // focusin bubbles from the element through its ancestors up to the document
    if (prev !== this) for (let e = this; e; e = e.parent) (e.listeners.focusin || []).forEach(f => f({type: 'focusin', target: this}));
    if (prev !== this) (this.doc.listeners.focusin || []).forEach(f => f({type: 'focusin', target: this}));
  }
}

async function main() {
  let input = '';
  for await (const c of process.stdin) input += c;
  const {js, scenario} = JSON.parse(input);

  const root = new Fake('html', 'root'), body = root.add(new Fake('body', 'body'));
  const mk = (tag, label, parent) => { const e = new Fake(tag, label); e.doc = doc; (parent || body).add(e); return e; };
  const doc = {
    body, activeElement: null, listeners: {}, documentElement: Object.assign(root, {style: {setProperty() {}, removeProperty() {}}}),
    addEventListener(t, f) { (this.listeners[t] ||= []).push(f); },
    getElementById: id => id === 'route-data' ? {textContent: JSON.stringify(data)} : byId[id] || null,
    querySelectorAll: sel => root.querySelectorAll(sel),
    querySelector: sel => root.querySelector(sel),
    createElementNS: (_, t) => mk(t, t, new Fake('div')),
  };
  root.doc = body.doc = doc;
  doc.layout = [];
  doc.summaryToggles = !!scenario.summaryToggles;
  doc.activeElement = body;

  const ids = scenario.boxes.map(b => b.id);
  const cardsOf = Object.fromEntries(scenario.boxes.map(b => [b.id, b.cards === undefined ? 2 : b.cards]));
  const codeOf = Object.fromEntries(scenario.boxes.map(b => [b.id, !!b.code]));
  const data = scenario.payload || {
    layerOf: Object.fromEntries(ids.map(i => [i, 0])), imp: [], edges: [], reading: ids, files: {}, sites: {}, icon: {},
    nodes: Object.fromEntries(ids.map(i => [i, {title: `Box ${i}`, n: null, layer: '', sub: '', status: 'changed', files: [], summary: '', why: '',
      look: ['first', 'second'].slice(0, cardsOf[i]).map((w, k) => ({title: `${i} ${w}`, text: '', why: '', calls: [], ...(codeOf[i] ? {code: {start: 10 + k, end: 12 + k, path: 'f', gh: '#'}} : {})}))}])),
  };

  const byId = {};
  const holders = {};
  holders.first = mk('div', 'first'); holders.first.cls.add('first');
  byId.map = mk('div', 'map');
  holders.after = mk('div', 'after'); holders.after.cls.add('after');
  byId.eg = mk('div', 'eg'); byId.drawer = mk('aside', 'drawer'); byId.grip = mk('div', 'grip');
  byId.map.attrs.id = 'map'; byId.drawer.attrs.id = 'drawer';
  const nodeFor = {};
  for (const b of scenario.boxes) {
    const n = mk('button', `node:${b.id}`, holders[b.where] || byId.map);
    n.cls.add('node'); n.dataset.id = b.id; n.attrs['aria-expanded'] = 'false';
    n.hidden = !!b.hidden;
    n.rect = {left: b.x, top: b.y, width: b.w, height: b.h};
    nodeFor[b.id] = n;
  }
  const field = mk('textarea', 'field');
  // Opening a box fills the drawer from the markup page.js rendered: a heading, the cards with their Show lines buttons, and the reading order buttons
  // The real markup of a drawer, as page.js drew it, becomes stub elements: tags with their attributes, nested, and text as text nodes
  const VOID = new Set(['input', 'br', 'img', 'hr', 'meta', 'link']);
  function parseInto(el, html) {
    const stack = [el];
    for (const t of html.match(/<\/?[a-zA-Z][^>]*>|[^<]+/g) || []) {
      const top = stack[stack.length - 1];
      if (t[0] !== '<') { if (t.trim()) { const x = new Fake('#text'); x.doc = doc; x._t = t; top.add(x); } continue; }
      if (t[1] === '/') { stack.pop(); continue; }
      const m = /^<([a-zA-Z][\w-]*)([^>]*?)(\/?)>$/.exec(t);
      const e = new Fake(m[1]); e.doc = doc; top.add(e);
      for (const a of m[2].matchAll(/([\w:-]+)(?:="([^"]*)")?/g)) {
        const [, n, v = ''] = a;
        if (n === 'class') v.split(/\s+/).filter(Boolean).forEach(c => e.cls.add(c));
        else if (n === 'hidden') e.hidden = true;
        else if (n === 'open') e.open = true;
        else if (n.startsWith('data-')) e.dataset[n.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = v;
        else { e.attrs[n] = v; if (n === 'tabindex') e.tabIndex = +v; if (n === 'type') e.type = v; }
      }
      if (!m[3] && !VOID.has(m[1].toLowerCase())) stack.push(e);
    }
  }
  if (scenario.payload) Fake.prototype.onHtml = parseInto;
  else byId.drawer.onHtml = (d, v) => {
    const add = (parent, tag, label) => { const e = parent.add(new Fake(tag, label)); e.doc = doc; return e; };
    const dh = add(d, 'div'); dh.cls.add('dh');
    const h = add(dh, 'h2', 'd-title'); h.attrs.id = 'd-title'; h.tabIndex = -1;
    const looks = add(d, 'ol'); looks.cls.add('looks');
    for (const m of v.matchAll(/<h4[^>]*>(.*?)<\/h4>/g)) {
      const li = add(looks, 'li');
      add(li, 'h4', `card:${m[1].split(' ')[1]}`).tabIndex = -1;
    }
    for (const m of v.matchAll(/class="show"[^>]*data-k="(\d+)"/g)) {
      const li = looks.children[+m[1]];
      const b = add(li, 'button'); b.cls.add('show'); b.dataset.k = m[1]; b.attrs['aria-expanded'] = 'false'; add(b, 'span').textContent = '';
      const ex = add(li, 'div'); ex.cls.add('ex'); ex.attrs.id = `ex-${m[1]}`; ex.hidden = true; add(ex, 'div');
    }
    const dn = add(d, 'nav'); dn.cls.add('dn');
    for (const m of v.matchAll(/<button type="button"( class="nx")? data-go="([^"]+)"/g)) {
      const b = add(dn, 'button'); if (m[1]) b.cls.add('nx'); b.dataset.go = m[2];
    }
  };

  const sandbox = {
    document: doc, navigator: {platform: 'MacIntel'}, console, JSON, Promise, Date, Math, Map, Set, CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
    localStorage: {getItem: () => null, setItem() {}, removeItem() {}},
    location: {hash: '', pathname: '/', search: ''},
    history: {pushState: (_, __, url) => { sandbox.location.hash = url.includes('#') ? url.slice(url.indexOf('#')) : ''; }},
    matchMedia: () => ({matches: scenario.reducedMotion !== false, addEventListener() {}}), addEventListener() {}, innerWidth: 1400,
    requestAnimationFrame: cb => { cb(); return 0; }, ResizeObserver: class { observe() {} }, getSelection: () => '',
    parseInt, String, Object, Array, Number, Error,
  };
  sandbox.window = sandbox;
  doc.dispatchEvent = () => {};
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);

  doc.drawerEl = byId.drawer;
  for (const e of scenario.edges || []) { const p = mk('path', 'edge', byId.eg); p.dataset.a = e.a; p.dataset.b = e.b; }
  const label = e => e ? e.label : null;
  const snapshot = (prevented, extra) => ({
    focus: label(doc.activeElement),
    open: ids.filter(i => nodeFor[i].attrs['aria-expanded'] === 'true'),
    prevented,
    tabIndex: Object.fromEntries(ids.map(i => [i, nodeFor[i].tabIndex])),
    keyshortcuts: Object.fromEntries(ids.map(i => [i, nodeFor[i].attrs['aria-keyshortcuts'] || null])),
    title: Object.fromEntries(ids.map(i => [i, nodeFor[i].title])),
    hash: sandbox.location.hash,
    shown: byId.drawer.all().filter(e => /^ex-/.test(e.id) && !e.hidden).map(e => e.id),
  });
  const labelled = l => {
    if (l === 'body') return body;
    if (l === 'field') return field;
    return root.all().find(e => e.label === l) || (() => { throw new Error(`no element ${l}`); })();
  };
  const press = (k, target) => {
    const ev = {type: 'keydown', code: k.code, key: k.key || k.code, altKey: !!k.alt, shiftKey: !!k.shift, ctrlKey: !!k.ctrl, metaKey: !!k.meta, repeat: !!k.repeat, target, prevented: false,
      preventDefault() { this.prevented = true; }};
    (doc.listeners.keydown || []).forEach(f => f(ev));
    if (!ev.prevented && ev.key === 'Enter' && target.tagName === 'BUTTON') {
      const click = {type: 'click', target, preventDefault() {}};
      (doc.listeners.click || []).forEach(f => f(click));
    }
    return ev.prevented;
  };

  const tagOf = e => e.tagName.toLowerCase(), isElement = e => e.tagName !== '#TEXT';
  const shape = e => [tagOf(e), ...[...e.cls].sort()].join('.');
  const out = [];
  for (const step of scenario.steps) {
    let prevented = false;
    const pick = sel => root.querySelector(sel) || (() => { throw new Error(`no element ${sel}`); })();
    byId.drawer.scrollCalls = [];
    if (step.layout) doc.layout = step.layout;
    if (step.scrollTop !== undefined) byId.drawer.scrollTop = step.scrollTop;
    if (step.open) labelled(`node:${step.open}`).click();
    if (step.click) pick(step.click).click();
    if (step.openDetails) { const d = pick(step.openDetails); d.open = true; (doc.listeners.toggle || []).forEach(f => f({type: 'toggle', target: d})); }
    if (step.closeDetails) { const d = pick(step.closeDetails); d.open = false; (doc.listeners.toggle || []).forEach(f => f({type: 'toggle', target: d})); }
    if (step.toggle) { const d = pick(step.toggle); (doc.listeners.toggle || []).forEach(f => f({type: 'toggle', target: d})); }
    if (step.point) (byId.map.listeners.pointerover || []).forEach(f => f({type: 'pointerover', target: labelled(step.point)}));
    if (step.focusSel) pick(step.focusSel).focus();
    if (step.focus) labelled(step.focus).focus();
    if (step.key) prevented = press(step.key, step.targetSel ? pick(step.targetSel) : step.target ? labelled(step.target) : doc.activeElement);
    const result = step.run ? await vm.runInContext(step.run, sandbox) : undefined;
    const snap = snapshot(prevented);
    snap.result = result;
    snap.classes = Object.fromEntries(ids.map(i => [i, [...nodeFor[i].cls]]));
    snap.scrolls = byId.drawer.scrollCalls;
    snap.drawerOpen = byId.drawer.cls.has('open');
    snap.focusSel = doc.activeElement && doc.activeElement.cls ? [...doc.activeElement.cls].join(' ') : null;
    snap.reads = Object.fromEntries(Object.entries(scenario.reads || {}).map(([k, sel]) => [k, root.querySelectorAll(sel).map(e => ({
      cls: [...e.cls], id: e.id, hidden: e.hidden, open: !!e.open, expanded: e.attr('aria-expanded'), text: e.textContent, dl: e.dataset.l, title: e.attrs.title || null,
      tag: tagOf(e), tabindex: e.attr('tabindex'), focused: e === doc.activeElement, kids: e.children.filter(isElement).map(shape), tags: e.all().filter(isElement).map(tagOf)}))]));
    out.push(snap);
  }
  process.stdout.write(JSON.stringify(out));
}
main().catch(e => { console.error(e.stack || e); process.exit(1); });
