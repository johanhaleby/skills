// Loads a whole built pr-focus page in jsdom and runs steps in it, for the Cmd+click jumps: a real DOM, History and popstate.
// Input on stdin: {html, platform, highlight, steps}. Each step is the body of an async function run in the page, its return value
// is that step's output. popstate arrives asynchronously, as in a browser: code after history.back() in the same step runs before it,
// and by the next step it has arrived. window.backs counts the steps back the page or a step asked for, by back() or go(-n).
// Assumptions, jsdom having no layout: a code row sits at 20px per line number inside the drawer's scrolling content, window.open
// is recorded instead of opening, and the highlighter (loaded from a CDN) is absent unless highlight is true, when a stand-in
// wraps each word in its own span as highlight.js does with keywords and titles.
// Exit status 3 says jsdom cannot be loaded, so the test skips without paying for a second node start to find out.
let JSDOM, VirtualConsole;
try { ({JSDOM, VirtualConsole} = require('jsdom')); } catch (e) { console.error(e.message); process.exit(3); }

async function main() {
  let input = '';
  for await (const c of process.stdin) input += c;
  const {html, platform, highlight, steps} = JSON.parse(input);
  const errors = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', e => errors.push(String((e.cause && e.cause.stack) || e.message)));
  let pending = false, onPop = null;
  const dom = new JSDOM(html, {
    url: 'https://example.invalid/review.html', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole,
    beforeParse(w) {
      Object.defineProperty(w.navigator, 'platform', {value: platform});
      w.matchMedia = () => ({matches: true, addEventListener() {}});
      w.ResizeObserver = class { observe() {} disconnect() {} };
      w.opened = [];
      w.open = (...args) => { w.opened.push(args); return null; };
      const scrolls = new WeakMap(), E = w.Element.prototype;
      Object.defineProperty(E, 'scrollTop', {configurable: true, get() { return scrolls.get(this) || 0; }, set(v) { scrolls.set(this, v); }});
      E.scrollTo = function (o) { this.scrollTop = o.top; };
      E.scrollIntoView = () => {};
      E.getBoundingClientRect = function () {
        const drawer = w.document.getElementById('drawer');
        const row = this.classList.contains('ln') && this.dataset.l;
        const top = row ? +row * 20 - drawer.scrollTop : 0, height = row ? 20 : 0;
        return {left: 0, right: 0, width: 0, top, height, bottom: top + height};
      };
      w.backs = 0;
      for (const way of ['back', 'forward', 'go']) {
        const real = w.history[way].bind(w.history);
        w.history[way] = delta => {
          pending = true;
          if (way === 'back') w.backs++;
          if (way === 'go' && delta < 0) w.backs -= delta;
          real(delta);
        };
      }
      w.addEventListener('popstate', () => { pending = false; if (onPop) onPop(); });
      if (highlight) w.hljs = {highlight: s => ({value: s.replace(/&[a-z]+;|[A-Za-z_]\w*/g, m => m[0] === '&' ? m : `<span class="hljs-w">${m}</span>`)})};
    },
  });
  const w = dom.window;
  const settle = async () => {
    if (pending) await new Promise((done, fail) => {
      const limit = setTimeout(() => fail(new Error('no popstate followed history.back()')), 5000);
      onPop = () => { clearTimeout(limit); done(); };
    });
    // traversals queued behind the first one, so a page that asked for too many is seen where it ends up
    for (let i = 0; i < 10; i++) await new Promise(done => setTimeout(done, 0));
    // the frame in which opening a card moves focus
    await new Promise(done => w.requestAnimationFrame(() => w.requestAnimationFrame(done)));
  };
  const out = [];
  await settle();
  for (const step of steps) {
    const result = await w.eval(`(async () => { ${step} })()`);
    await settle();
    if (errors.length) throw new Error(errors.join('\n'));
    out.push(result === undefined ? null : JSON.parse(JSON.stringify(result)));
  }
  process.stdout.write(JSON.stringify(out));
  w.close();
}
main().catch(e => { console.error(e.stack || e); process.exit(1); });
