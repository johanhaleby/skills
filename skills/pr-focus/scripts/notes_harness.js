// Runs the notes script of a built pr-focus page against a small DOM stub and a stubbed claude.use.
// Input on stdin: {html, scenario}. Output on stdout: one JSON object of what the tray showed and what the comments stub saw.
// scenario.pick {line, composerBottom, trayTop, viewport, scrollTop, outsideDrawer} clicks that line number and reports, as out.pick, where the drawer
// scrolled to and what it padded to keep the composer that opened clear of the tray. The stub has no layout, so both rectangles are given.
const vm = require('vm');

const markup = [];
class Fake {
  constructor(tag) { this.tag = tag; this.dataset = {}; this.attrs = {}; this.reg = new Map(); this.hidden = false; this.isConnected = true; this.text = ''; this.children = []; this.style = {}; }
  // Like the DOM, setting the text drops the children, and innerHTML is the one way to put markup in, so it is recorded
  get textContent() { return this.text; }
  set textContent(v) { this.text = v; this.children = []; }
  set innerHTML(v) { markup.push(String(v)); }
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
  focus() { this.focused = true; }
  select() {}
  getClientRects() { return [1]; }
  getBoundingClientRect() { return this.rect || {right: 0, top: 0, height: 0}; }
  closest(sel) { return this.ancestors && this.ancestors[sel] || null; }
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

// user: the owner answer follows scenario.can === 'available' unless scenario.notOwner (false), scenario.noUser (use('user') resolves null) or scenario.userThrows is set.
// mcp: scenario.mcp is null (no connector grant) or {servers: {NAME: {sha, fails: {tool: {error, nth}}}}}. A server not listed is not connected and rejects every call.
// fails[tool].nth is the 1-based call of that tool that fails (every call when absent). Every attempt is recorded in calls.mcp.
function makeMcp(opt, calls) {
  const count = {};
  return {
    callTool: async (server, tool, input) => {
      calls.mcp.push({server, tool, input});
      const cfg = opt.servers[server];
      if (!cfg) throw {code: 'server_not_connected', message: `${server} is not connected`};
      count[tool] = (count[tool] || 0) + 1;
      const fail = cfg.fails && cfg.fails[tool];
      if (fail && (!fail.nth || fail.nth === count[tool])) throw fail.error;
      if (tool === 'pull_request_read') return {payload: JSON.stringify({pull_request: {head: {sha: cfg.sha}}})};
      if (tool === 'pull_request_review_write' && input.method === 'submit_pending') return {payload: cfg.review || {html_url: 'https://github.com/acme/widgets/pull/106#pullrequestreview-9'}};
      return {payload: {}};
    },
  };
}

// comments: 'null' or a way for canSendToClaude and create to behave
// An anchor's path is el:<id> for an element with an id and dom:<index> for a row. scenario.anchorFails makes anchorFor reject,
// sendFails every sendToClaude and sendFailsAt {N: code} the N-th one, each with the given code (no code for true).
// Also captures the callbacks the page gives customAnchors and every placed(map) it reports
function makeComments(opt, calls, cb) {
  // sendToClaude takes exactly {anchor, text} with an object anchorFor returned, or {threadId, text} with a thread it opened
  const anchors = new Set(), threads = new Set();
  const invalid = a => {
    const keys = Object.keys(a || {}).sort().join();
    if (keys !== 'anchor,text' && keys !== 'text,threadId') return true;
    if (typeof a.text !== 'string' || !a.text) return true;
    return keys === 'anchor,text' ? !anchors.has(a.anchor) : !threads.has(a.threadId);
  };
  const reject = (what, code) => Object.assign(new Error(what), code === true ? {} : {code});
  return {
    canSendToClaude: async () => opt.can,
    anchorFor: async r => {
      if (opt.anchorFails) throw reject('anchorFor failed', opt.anchorFails);
      const anchor = {path: r.id ? `el:${r.id}` : `dom:${r.index}`, x: 0, y: 0};
      anchors.add(anchor);
      return anchor;
    },
    customAnchors: async callbacks => { cb.callbacks = callbacks; return {placed: m => { calls.placed.push(m); }, domAnchor: r => [`dom:${r.index}`]}; },
    sendToClaude: async a => {
      calls.sends.push(a);
      if (invalid(a)) throw Object.assign(new Error('sendToClaude takes {anchor, text} or {threadId, text}'), {code: 'invalid'});
      const fails = opt.sendFails || (opt.sendFailsAt && opt.sendFailsAt[calls.sends.length]);
      if (fails) throw reject('send failed', fails);
      const threadId = a.threadId || `thread-${threads.size + 1}`;
      threads.add(threadId);
      return {threadId, commentId: `comment-${calls.sends.length}`};
    },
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

  const calls = {sends: [], creates: [], placed: [], mcp: []}, cb = {};
  const store = Object.assign({[`pr-focus-notes:${head}`]: JSON.stringify(scenario.noNotes ? [] : seedNotes(head))}, scenario.store || {});
  const ex = makeExcerpt(scenario.start || 1);
  const body = new Fake('body');
  const read = {'read-btn': new Fake('button'), 'read-status': new Fake('span')};
  read['read-btn'].id = 'read-btn';
  read['read-btn'].hidden = true;
  const clipboard = [];
  const listeners = {}, created = [];
  const doc = {
    body,
    getElementById: id => id === 'route-data' ? {textContent: data} : (id === 'read-btn' || id === 'read-status') && html.includes(`id="${id}"`) ? read[id] : null,
    createElement: t => { const e = new Fake(t); created.push(e); return e; },
    querySelectorAll: sel => sel === '.ex[data-path]' ? [ex] : [],
    querySelector: () => null,
    addEventListener(t, f) { (listeners[t] ||= []).push(f); },
  };
  const sandbox = {
    document: doc, console, TextEncoder, JSON, Promise, Date, Math, Map,
    localStorage: {getItem: k => k in store ? store[k] : null, setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; }},
    location: {protocol: scenario.protocol || 'http:', pathname: '/', hash: ''},
    matchMedia: () => ({matches: false}), addEventListener() {}, requestAnimationFrame: cb => setImmediate(cb),
    navigator: scenario.clipboard === 'none' ? {} : {clipboard: {writeText: async t => { if (scenario.clipboard === 'fail') throw new Error('denied'); clipboard.push(t); }}},
    setTimeout: () => 0, clearTimeout() {}, scrollX: 0, scrollY: 0,
    claude: {use: async name => {
      if (name === 'mcp') { if (scenario.mcpDeclined) throw {code: 'consent_declined'}; return scenario.mcp ? makeMcp(scenario.mcp, calls) : null; }
      if (name === 'user') {
        if (scenario.userThrows) throw new Error('user unavailable');
        if (scenario.noUser) return null;
        return {isOwner: async () => scenario.notOwner ? false : scenario.can === 'available'};
      }
      return name === 'comments' && !scenario.noComments ? makeComments(scenario, calls, cb) : null;
    }},
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox);
  await settle();

  // The tray is the one element appended to the body
  const t = body.children[0];
  const q = s => t.querySelector(s);
  // The banner is the element appended right after the tray. The state is unset until it has been shown.
  const banner = () => { const b = body.children[1]; return b ? {state: b.dataset.state || null, text: b.querySelector('.cl-txt').textContent, hidden: b.hidden} : null; };
  q('.tr-prompt').hidden = true; // the markup has it hidden; the stub does not parse markup
  const snap = () => ({
    mode: q('.tr-send').textContent, sendHidden: q('.tr-bar').hidden, sendDisabled: q('.tr-send').disabled,
    postHidden: q('.tr-post').hidden, postText: q('.tr-post').textContent, copyHidden: q('.tr-copy').hidden,
    status: q('.tr-status').textContent, listed: q('.tr-list').children.length,
    links: q('.tr-status').children.map(a => ({href: a.href, target: a.target, rel: a.rel, text: a.textContent})),
    destHidden: q('.tr-dest').hidden,
    page: {checked: q('.tr-page').getAttribute('aria-checked'), disabled: q('.tr-page').disabled},
    github: {checked: q('.tr-github').getAttribute('aria-checked'), disabled: q('.tr-github').disabled},
    ghHidden: q('.tr-gh').hidden, promptHidden: q('.tr-prompt').hidden, promptValue: q('.tr-prompt').value, outdatedHidden: q('.tr-outdated').hidden,
    filesHidden: q('.tr-files').hidden, files: q('.tr-files').textContent, banner: banner(),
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
  out.banner = banner();
  out.read = {text: rb.textContent, hidden: rb.hidden, clipboard, status: read['read-status'].textContent};
  if (scenario.threads && cb.callbacks) { cb.callbacks.threads(scenario.threads); await settle(); }
  if (scenario.pick) out.pick = pickLine(scenario.pick);
  out.store = store;
  out.markup = markup;
  out.placedLast = calls.placed[calls.placed.length - 1] || null;
  process.stdout.write(JSON.stringify(out));

  function pickLine(p) {
    const drawer = new Fake('aside');
    drawer.scrollTop = p.scrollTop || 0;
    sandbox.innerHeight = p.viewport;
    t.rect = {top: p.trayTop};
    const gutter = {dataset: {l: String(p.line)}};
    gutter.closest = sel => sel === '.ex' ? ex : gutter;
    const before = created.length;
    // The composer is created while the click is handled, so its place is given to every element the click creates
    const make = doc.createElement;
    doc.createElement = tag => { const e = make(tag); e.rect = {bottom: p.composerBottom}; if (!p.outsideDrawer) e.ancestors = {'.drawer': drawer}; return e; };
    listeners.click.forEach(f => f({type: 'click', detail: 1, target: {closest: () => gutter}}));
    doc.createElement = make;
    const composer = created.slice(before).find(e => e.className === 'nc compose');
    return {opened: !!composer, focused: !!composer && !!composer.querySelector('textarea').focused, trayHidden: t.hidden,
      scrollTop: drawer.scrollTop, paddingBottom: drawer.querySelector('.db').style.paddingBottom || null};
  }
}
main().catch(e => { console.error(e); process.exit(1); });
