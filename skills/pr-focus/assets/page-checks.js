// Checks of the review map page, run in the browser. Paste the file into the page's console, or pass it to the browser tool's
// javascript action, at 1440 px and again at 375 px. It returns {failed: [...], results: {...}}, and an empty `failed` is a pass.
// It waits up to 4 seconds for the arrows to be drawn, so it can run straight after the page loads.
(async () => {
  const results = {}, failed = [];
  const check = (name, ok, detail) => { results[name] = detail === undefined ? ok : {ok, detail}; if (!ok) failed.push(name + (detail === undefined ? '' : ': ' + JSON.stringify(detail))); };
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const map = document.getElementById('map'), drawer = document.getElementById('drawer'), eg = document.getElementById('eg');
  const wide = innerWidth > 1100;
  const D = JSON.parse(document.getElementById('route-data').textContent);
  results.viewport = innerWidth;
  check('the page is read as UTF-8', document.characterSet.toUpperCase() === 'UTF-8', {characterSet: document.characterSet});

  // 1. No horizontal scroll, on the page and in every figure and table
  const scrollW = document.documentElement.scrollWidth;
  check('no horizontal scroll', scrollW <= innerWidth, {scrollWidth: scrollW, innerWidth});
  if (screen.width <= 640) check('the page is laid out at the phone\'s width', innerWidth === screen.width, {innerWidth, screenWidth: screen.width});
  const overflowing = [...document.querySelectorAll('main *, section *')].filter(el => el.getBoundingClientRect().right > innerWidth + 1 && !el.closest('.drawer, svg, .code, pre, .pic')).slice(0, 5).map(el => el.tagName + '.' + el.className);
  check('nothing sticks out past the viewport', overflowing.length === 0, overflowing);

  // 2. The map: one box per class, big boxes for the important ones
  const nodes = [...map.querySelectorAll('.node')];
  const ids = nodes.map(n => n.dataset.id);
  check('one box per class on the map', new Set(ids).size === ids.length, {boxes: ids.length});
  const big = nodes.filter(n => n.classList.contains('big'));
  check('at least one big box', big.length >= 1, {big: big.length});
  const small = nodes.filter(n => n.classList.contains('skim'));
  check('small boxes carry no reading number', small.every(n => !n.querySelector('.n')), {small: small.length});
  const h = n => n.getBoundingClientRect().height;
  if (big.length && small.length) check('big boxes are taller than small ones', Math.min(...big.map(h)) > Math.max(...small.map(h)), {big: Math.min(...big.map(h)), small: Math.max(...small.map(h))});
  results.bands = map.querySelectorAll('.band, .layer').length;

  // 3. Arrows: only the important classes' arrows show at rest, and no end sits under a border
  if (wide) {
    // The page draws the arrows again once the fonts load, so wait for both
    if (document.fonts) await document.fonts.ready;
    for (let t = 0; t < 40 && eg.querySelectorAll('path.e').length < D.edges.length; t++) await wait(100);
    await wait(100);
    const paths = [...eg.querySelectorAll('path.e')];
    check('every arrow is drawn', paths.length === D.edges.length, {drawn: paths.length, edges: D.edges.length});
    const m = map.getBoundingClientRect();
    const rect = id => { const r = map.querySelector(`.node[data-id="${id}"]`).getBoundingClientRect(); return {l: r.left - m.left, r: r.right - m.left, t: r.top - m.top, b: r.bottom - m.top}; };
    const rects = Object.fromEntries(ids.map(i => [i, rect(i)]));
    const inside = (p, r, pad = 0.5) => p.x > r.l + pad && p.x < r.r - pad && p.y > r.t + pad && p.y < r.b - pad;
    const bad = [];
    // Arrows that share a slot end in a stretch of their own, and that stretch carries the head
    const trunks = [...eg.querySelectorAll('path.tr')];
    const ends = [];
    for (const p of paths.concat(trunks)) {
      const len = p.getTotalLength(), end = p.getPointAtLength(len), start = p.getPointAtLength(0);
      if (p.dataset.merged) continue;
      ends.push({p, end});
      const target = rects[p.dataset.b], source = rects[p.dataset.a] || {l: 0, r: 0, t: 0, b: 0};
      const gap = Math.max(target.l - end.x, end.x - target.r, target.t - end.y, end.y - target.b, 0);
      if (inside(end, target, -0.5) || gap < 2 || gap > 12) bad.push(`${p.dataset.a}->${p.dataset.b} end gap ${gap.toFixed(1)}`);
      for (const [id, r] of Object.entries(rects)) if (id !== p.dataset.a && id !== p.dataset.b && inside(end, r)) bad.push(`${p.dataset.a}->${p.dataset.b} ends inside ${id}`);
      if (p.dataset.a && inside(start, source, 1)) bad.push(`${p.dataset.a}->${p.dataset.b} starts inside its box`);
    }
    // Two heads on one box are at least a head width and a gap apart
    const crowded = [];
    ends.forEach(({p, end}, i) => ends.slice(i + 1).forEach(({p: q, end: f}) => {
      if (p.dataset.b === q.dataset.b && Math.hypot(end.x - f.x, end.y - f.y) < 12) crowded.push(`${p.dataset.a || 'shared'}->${p.dataset.b} and ${q.dataset.a || 'shared'}->${q.dataset.b} heads ${Math.hypot(end.x - f.x, end.y - f.y).toFixed(1)} apart`);
    }));
    check('arrowheads on one box are at least a head width and a gap apart', crowded.length === 0, crowded.slice(0, 6));
    check('arrow ends sit in the gap before the box they point at', bad.length === 0, bad.slice(0, 6));
    const shown = paths.filter(p => !p.classList.contains('hide'));
    const imp = new Set(big.map(n => n.dataset.id));
    const rest = p => imp.size > 1 ? imp.has(p.dataset.a) && imp.has(p.dataset.b) : imp.has(p.dataset.a) || imp.has(p.dataset.b);
    check('at rest only the arrows between big boxes show', shown.every(rest), {shown: shown.length, all: paths.length});
    // No label shows at rest, and while a box is pointed at no shown label covers another label or a box title
    const box = r => ({l: r.left - m.left, r: r.right - m.left, t: r.top - m.top, b: r.bottom - m.top});
    const hits = (a, b) => a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b;
    const nameRects = nodes.map(n => [n.dataset.id, box(n.querySelector('.name').getBoundingClientRect())]);
    // A label also stays off every box and every head of an arrow that shows
    const boxRects = nodes.map(n => [n.dataset.id, box(n.getBoundingClientRect())]);
    check('no arrow label shows at rest', eg.querySelectorAll('text.vl.show').length === 0, {shown: eg.querySelectorAll('text.vl.show').length});
    const overlaps = [];
    const labelled = nodes.filter(n => [...eg.querySelectorAll('text.vl')].some(t => t.dataset.a === n.dataset.id || t.dataset.b === n.dataset.id)).slice(0, 12);
    for (const n of labelled) {
      n.dispatchEvent(new PointerEvent('pointerover', {bubbles: true}));
      await wait(30);
      const shownLabels = [...eg.querySelectorAll('text.vl.show')].map(t => [t.textContent, box(t.getBoundingClientRect())]);
      shownLabels.forEach(([text, r], i) => {
        shownLabels.slice(i + 1).forEach(([other, q]) => { if (hits(r, q)) overlaps.push(`${n.dataset.id}: "${text}" covers "${other}"`); });
        nameRects.forEach(([id, q]) => { if (hits(r, q)) overlaps.push(`${n.dataset.id}: "${text}" covers the title of ${id}`); });
        boxRects.forEach(([id, q]) => { if (hits(r, q)) overlaps.push(`${n.dataset.id}: "${text}" covers ${id}`); });
        ends.filter(x => x.p.classList.contains('on')).forEach(({p, end}) => { if (hits(r, {l: end.x - 4, r: end.x + 4, t: end.y - 6, b: end.y + 6})) overlaps.push(`${n.dataset.id}: "${text}" covers a head at ${p.dataset.b}`); });
      });
      map.dispatchEvent(new PointerEvent('pointerleave'));
    }
    await wait(30);
    check('no shown arrow label covers another label, a box or an arrowhead', overlaps.length === 0, {boxes: labelled.length, overlaps: overlaps.slice(0, 6)});
    // Pointing at a box shows all its arrows, blue out and amber in
    const probe = nodes.find(n => !n.classList.contains('big') && paths.some(p => p.dataset.a === n.dataset.id || p.dataset.b === n.dataset.id));
    if (probe) {
      probe.dispatchEvent(new PointerEvent('pointerover', {bubbles: true}));
      await wait(50);
      const mine = [...eg.querySelectorAll('path.e')].filter(p => p.dataset.a === probe.dataset.id || p.dataset.b === probe.dataset.id);
      check('pointing at a box shows all its arrows', mine.every(p => p.classList.contains('on')), {box: probe.dataset.id, arrows: mine.length});
      check('arrows out are marked uses and arrows in used-by', mine.every(p => p.classList.contains(p.dataset.a === probe.dataset.id ? 'uses' : 'usedby')));
      map.dispatchEvent(new PointerEvent('pointerleave'));
      await wait(50);
    }
    const via = [...eg.querySelectorAll('path.e.via')];
    const typed = [...eg.querySelectorAll('path.e[data-through]')];
    const label = p => [...eg.querySelectorAll('text.vl')].find(t => t.dataset.a === p.dataset.a && t.dataset.b === p.dataset.b);
    check('an arrow that exists only through a name from another class\'s file is solid and labelled "uses"', typed.every(p => getComputedStyle(p).strokeDasharray === 'none' && label(p)?.textContent.startsWith('uses ')), {uses: typed.length});
    check('a call through a port is dashed and labelled "through"', via.every(p => getComputedStyle(p).strokeDasharray !== 'none' && label(p)?.textContent.startsWith('through ')), {via: via.length});
  } else {
    check('arrows are left out at phone width', eg.children.length === 0);
  }

  // 4. The drawer
  // A doc box in the "Background reading" row has no arrows and so no chips, so the checked box is one that uses or is used by another
  const linked = nodes.find(n => D.edges.some(e => e.a === n.dataset.id || e.b === n.dataset.id));
  const first = linked || nodes[0];
  first.scrollIntoView({block: 'center'});
  first.click();
  await wait(150);
  check('a click on a box opens the drawer', drawer.classList.contains('open'));
  check('the drawer has a summary, looks, chips, and previous or next', !!drawer.querySelector('.sum') && drawer.querySelectorAll('.looks > li').length > 0 && (!linked || drawer.querySelectorAll('.chips .chip').length > 0) && (ids.length < 2 || !!drawer.querySelector('.nx, button[data-go] > span')));
  document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
  await wait(100);
  check('Escape closes the drawer', !drawer.classList.contains('open'));
  first.click();
  await wait(150);
  const para = [...document.querySelectorAll('main p, section p')].find(p => !drawer.contains(p) && p.textContent.length > 40);
  const range = document.createRange(); range.selectNodeContents(para);
  getSelection().removeAllRanges(); getSelection().addRange(range);
  para.dispatchEvent(new MouseEvent('click', {bubbles: true}));
  await wait(100);
  check('a click that ends a text selection keeps the drawer open', drawer.classList.contains('open'));
  getSelection().removeAllRanges();
  para.dispatchEvent(new MouseEvent('click', {bubbles: true}));
  await wait(100);
  check('a click outside closes the drawer', !drawer.classList.contains('open'));
  location.hash = '';

  // 5. Prose: no dash the writing gate bans, and every why names its source or says none is written down
  const text = document.body.innerText;
  check('no em-dash or en-dash on the page', !/[–—]/.test(text), (text.match(/.{20}[–—].{20}/g) || []).slice(0, 3));
  // Every why of every box, read from the page's data, since the drawer holds only the open box's
  const tpl = document.createElement('template');
  tpl.innerHTML = Object.values(D.nodes).flatMap(n => [n.why, ...n.look.map(l => l.why)]).join('');
  const whys = [...tpl.content.querySelectorAll('.why')];
  const unsourced = whys.filter(w => !w.querySelector('.src a') && !w.querySelector('.none')).map(w => w.textContent.slice(0, 60));
  check('every why has a source link or says no reason is written down', unsourced.length === 0, {whys: whys.length, unsourced: unsourced.slice(0, 3)});
  return {failed, results};
})()
