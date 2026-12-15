// Runs the real assets/page.js against a small DOM stub to drive the keys that walk the review map.
// Input on stdin: {js, scenario}. scenario.boxes is [{id, x, y, w, h, where}], the on-screen rectangles of the map's boxes in reading order.
// where is "first" (a div.first before the map, the Background reading row), "after" (a div.after after it, the Docs and config row) or absent (the map).
// scenario.steps is a list of {focus: label} (focus an element like a click would) or {key: {code, key, alt, shift, ctrl, meta, repeat}, target: label}
// (the key goes to the focused element unless target names another). Output on stdout: one snapshot per step.
// A box may also carry cards (how many cards its drawer has, default 2) and code (true gives each card a Show lines button, its excerpt already drawn).
// Labels: node:ID, d-title, card:TITLE (a card heading in the open drawer), field (a text field outside the drawer), body.
// The drawer also gets the Previous and Next buttons of the reading order, and a snapshot's shown lists the excerpts that show.
// Environment assumption: a key on a focused button follows the browser's own rule, Enter that nothing prevented clicks it.
const vm = require('vm');

// The selectors page.js uses on the map and the drawer: a comma list of chains of compounds joined by a space or >, a compound being
// tag, #id, .class, [attr], [attr="v"], :not(compound). Anything else throws so a new selector fails loudly instead of matching nothing.
function parseCompound(s) {
  const c = {tag: null, id: null, classes: [], attrs: [], not: []};
  const re = /^(?:([a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:=(?:"([^"]*)"|([^\]]*)))?\]|:not\(((?:[^()]|\([^)]*\))*)\))/;
  let rest = s;
  while (rest) {
    const m = re.exec(rest);
    if (!m) throw new Error(`stub cannot parse selector part ${JSON.stringify(s)}`);
    if (m[1]) c.tag = m[1].toLowerCase();
    else if (m[2]) c.id = m[2];
    else if (m[3]) c.classes.push(m[3]);
    else if (m[4]) c.attrs.push([m[4], m[5] !== undefined ? m[5] : m[6]]);
    else c.not.push(parseCompound(m[7]));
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
  get id() { return this.attrs.id || ''; }
  get childElementCount() { return this.children.length; }
  get parentElement() { return this.parent; }
  get nextElementSibling() { const s = this.parent && this.parent.children; return s ? s[s.indexOf(this) + 1] || null : null; }
  click() { (this.doc.listeners.click || []).forEach(f => f({type: 'click', target: this, preventDefault() {}})); }
  get classList() {
    const s = this.cls;
    return {add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c), toggle: (c, on) => { (on === undefined ? !s.has(c) : on) ? s.add(c) : s.delete(c); }};
  }
  set innerHTML(v) { this.children = []; if (this.onHtml) this.onHtml(this, v); }
  get innerHTML() { return ''; }
  attr(n) {
    if (n.startsWith('data-')) { const k = n.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase()); return this.dataset[k] === undefined ? null : String(this.dataset[k]); }
    if (n === 'hidden') return this.hidden ? '' : null;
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
      && c.attrs.every(([n, v]) => { const a = this.attr(n); return v === undefined ? a !== null : a === v; }) && !c.not.some(n => this.one(n));
  }
  chainMatches(chain, i) {
    if (!this.one(chain[i].c)) return false;
    if (i === 0) return true;
    if (chain[i].rel === '>') return !!this.parent && this.parent.chainMatches(chain, i - 1);
    for (let p = this.parent; p; p = p.parent) if (p.chainMatches(chain, i - 1)) return true;
    return false;
  }
  matches(sel) { return parseSelector(sel).some(ch => this.chainMatches(ch, ch.length - 1)); }
  closest(sel) { for (let e = this; e; e = e.parent) if (e.matches(sel)) return e; return null; }
  contains(o) { for (let e = o; e; e = e.parent) if (e === this) return true; return false; }
  querySelectorAll(sel) { return this.all().filter(e => e.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  getClientRects() { return this.hidden ? [] : [this.rect]; }
  getBoundingClientRect() { const r = this.rect; return {left: r.left, top: r.top, width: r.width, height: r.height, right: r.left + r.width, bottom: r.top + r.height}; }
  scrollIntoView() { this.scrolled = (this.scrolled || 0) + 1; }
  scrollTo() {}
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
    activeElement: null, listeners: {}, documentElement: Object.assign(root, {style: {setProperty() {}, removeProperty() {}}}),
    addEventListener(t, f) { (this.listeners[t] ||= []).push(f); },
    getElementById: id => id === 'route-data' ? {textContent: JSON.stringify(data)} : byId[id] || null,
    querySelectorAll: sel => root.querySelectorAll(sel),
    querySelector: sel => root.querySelector(sel),
    createElementNS: (_, t) => mk(t, t, new Fake('div')),
  };
  root.doc = body.doc = doc;
  doc.activeElement = body;

  const ids = scenario.boxes.map(b => b.id);
  const cardsOf = Object.fromEntries(scenario.boxes.map(b => [b.id, b.cards === undefined ? 2 : b.cards]));
  const codeOf = Object.fromEntries(scenario.boxes.map(b => [b.id, !!b.code]));
  const data = {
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
  byId.drawer.onHtml = (d, v) => {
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
    document: doc, console, JSON, Promise, Date, Math, Map, Set, CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
    localStorage: {getItem: () => null, setItem() {}, removeItem() {}},
    location: {hash: '', pathname: '/', search: ''},
    history: {pushState: (_, __, url) => { sandbox.location.hash = url.includes('#') ? url.slice(url.indexOf('#')) : ''; }},
    matchMedia: () => ({matches: true, addEventListener() {}}), addEventListener() {}, innerWidth: 1400,
    requestAnimationFrame: cb => { cb(); return 0; }, ResizeObserver: class { observe() {} }, getSelection: () => '',
    parseInt, String, Object, Array, Number, Error,
  };
  sandbox.window = sandbox;
  doc.dispatchEvent = () => {};
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);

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

  const out = [];
  for (const step of scenario.steps) {
    let prevented = false;
    if (step.focus) labelled(step.focus).focus();
    if (step.key) prevented = press(step.key, step.target ? labelled(step.target) : doc.activeElement);
    out.push(snapshot(prevented));
  }
  process.stdout.write(JSON.stringify(out));
}
main().catch(e => { console.error(e.stack || e); process.exit(1); });
