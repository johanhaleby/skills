// Runs the notes script of a built pr-focus page against a small DOM stub and a stubbed claude.use.
// Input on stdin: {html, scenario}. Output on stdout: one JSON object of what the tray showed and what the comments stub saw.
const vm = require('vm');

class Fake {
  constructor(tag) { this.tag = tag; this.dataset = {}; this.attrs = {}; this.reg = new Map(); this.hidden = false; this.isConnected = true; this.textContent = ''; this.children = []; }
  get classList() { return {toggle() {}, add() {}, remove() {}, contains: () => false}; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; }
  querySelector(sel) { if (!this.reg.has(sel)) this.reg.set(sel, new Fake('x')); return this.reg.get(sel); }
  querySelectorAll() { return []; }
  append(...c) { this.children.push(...c); }
  after() {}
  remove() {}
  replaceChildren(...c) { this.children = c; }
  addEventListener() {}
  focus() {}
  select() {}
  getClientRects() { return [1]; }
  getBoundingClientRect() { return this.rect || {right: 0, top: 0, height: 0}; }
  closest() { return null; }
}

// One excerpt of src/A.java showing 20 lines from `start`. A row's shell path is its index in the excerpt, so the same file shown from another line gives other paths.
// A row's rect is set by its file line alone, so a pin tells which line it sits on.
const rectOf = l => ({right: 500, top: l * 10, height: 10});
function makeExcerpt(start) {
  const ex = new Fake('div');
  ex.dataset = {path: 'src/A.java', start: String(start), lang: 'java'};
  const rows = [];
  for (let i = 0; i < 20; i++) { const r = new Fake('div'); r.dataset = {l: String(start + i)}; r.index = i; r.rect = rectOf(start + i); rows.push(r); }
  ex.querySelectorAll = sel => sel === '.ln[data-l]' ? rows : [];
  ex.querySelector = sel => { const m = /^\.ln\[data-l="(\d+)"\]$/.exec(sel); return m ? rows[+m[1] - start] || null : null; };
  return ex;
}

const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r)); };

function seedNotes(head) {
  const mk = (id, a, b, body, quote) => ({id, node: 'n', path: 'src/A.java', lang: 'java', a, b, body, quote});
  return [
    mk(1, 3, 3, 'Rename this.', ['int a = 1;']),
    mk(2, 5, 9, 'Why a loop?', ['for (;;) {', '  x++;', '  y++;', '  z++;', '}']),
    mk(3, 12, 12, 'Missing null check.', ['return a.b();']),
  ];
}

// comments: 'null' or a way for canSendToClaude and create to behave
// Also captures the callbacks the page gives customAnchors and every placed(map) it reports
function makeComments(opt, calls, cb) {
  return {
    canSendToClaude: async () => opt.can,
    anchorFor: async r => ({path: `dom:${r.index}`, x: 0, y: 0}),
    customAnchors: async callbacks => { cb.callbacks = callbacks; return {placed: m => { calls.placed.push(m); }, domAnchor: r => [`dom:${r.index}`]}; },
    sendToClaude: async a => { calls.sends.push(a); if (opt.sendFails) throw new Error('send failed'); },
    create: async a => {
      calls.creates.push(a);
      const fail = opt.createFails && opt.createFails[calls.creates.length];
      if (fail) throw {code: fail};
      return {};
    },
  };
}

async function main() {
  let input = '';
  for await (const c of process.stdin) input += c;
  const {html, scenario} = JSON.parse(input);
  const scripts = [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  const data = scripts.find(t => t.trim().startsWith('{'));
  const js = scripts.find(t => t.trimStart().startsWith('// Line notes'));
  const head = JSON.parse(data).notes.head;

  const calls = {sends: [], creates: [], placed: []}, cb = {};
  const store = Object.assign({[`pr-focus-notes:${head}`]: JSON.stringify(scenario.noNotes ? [] : seedNotes(head))}, scenario.store || {});
  const ex = makeExcerpt(scenario.start || 1);
  const body = new Fake('body');
  const read = {'read-btn': new Fake('button'), 'read-status': new Fake('span')};
  read['read-btn'].hidden = true;
  const clipboard = [];
  const doc = {
    body,
    getElementById: id => id === 'route-data' ? {textContent: data} : (id === 'read-btn' || id === 'read-status') && html.includes(`id="${id}"`) ? read[id] : null,
    createElement: t => new Fake(t),
    querySelectorAll: sel => sel === '.ex[data-path]' ? [ex] : [],
    querySelector: () => null,
    addEventListener() {},
  };
  const sandbox = {
    document: doc, console, TextEncoder, JSON, Promise, Date, Math, Map,
    localStorage: {getItem: k => k in store ? store[k] : null, setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; }},
    location: {protocol: 'http:', pathname: '/', hash: ''},
    matchMedia: () => ({matches: false}), addEventListener() {}, requestAnimationFrame: cb => setImmediate(cb),
    navigator: scenario.clipboard === 'none' ? {} : {clipboard: {writeText: async t => { if (scenario.clipboard === 'fail') throw new Error('denied'); clipboard.push(t); }}},
    setTimeout: () => 0, clearTimeout() {}, scrollX: 0, scrollY: 0,
    claude: scenario.noComments ? {use: async () => null} : {use: async name => name === 'comments' ? makeComments(scenario, calls, cb) : null},
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);
  await settle();

  // The tray is the one element appended to the body
  const t = body.children[0];
  const q = s => t.querySelector(s);
  const snap = () => ({
    mode: q('.tr-send').textContent, sendHidden: q('.tr-bar').hidden, sendDisabled: q('.tr-send').disabled,
    postHidden: q('.tr-post').hidden, postText: q('.tr-post').textContent, copyHidden: q('.tr-copy').hidden,
    status: q('.tr-status').textContent, listed: q('.tr-list').children.length,
  });
  const out = {initial: snap(), calls};
  for (const step of scenario.clicks || []) {
    await q(step).onclick();
    await settle();
    (out.after = out.after || []).push(snap());
  }
  out.final = snap();
  if (scenario.readClick) { await read['read-btn'].onclick(); await settle(); }
  const rb = read['read-btn'];
  out.read = {text: rb.textContent, hidden: rb.hidden, clipboard, status: read['read-status'].textContent};
  if (scenario.threads && cb.callbacks) { cb.callbacks.threads(scenario.threads); await settle(); }
  out.store = store;
  out.placedLast = calls.placed[calls.placed.length - 1] || null;
  process.stdout.write(JSON.stringify(out));
}
main().catch(e => { console.error(e); process.exit(1); });
