// Record from a built page with node docs/pr-focus/record.mjs /path/to/page.html
// Install Playwright and its Chromium headless shell, and install Pillow for Python 3.
// Set NODE_PATH for a separate Playwright install or GIF_PYTHON for a Python virtualenv.
//
// To rebuild page.html, run these commands from the skills repository.
//   demo=$(mktemp -d)
//   git clone https://github.com/johanhaleby/occurrent.git "$demo/occurrent"
//   git -C "$demo/occurrent" fetch origin refs/pull/1560/head
//   python3 skills/pr-focus/scripts/pr_focus.py facts --out "$demo" --repo "$demo/occurrent" --pr 1560 --head c5472fc536f4c7d3e020a8bf07b74d88c7845a82 --base 249ce958807e18e06d996e6d16ae9ce51c1ccbb8
//   cp docs/pr-focus/content.json "$demo/content.json"
//   PR_FOCUS_STATE_DIR="$demo/state" python3 skills/pr-focus/scripts/pr_focus.py build --out "$demo"
//   node docs/pr-focus/record.mjs "$demo/page.html"

import { execFileSync } from 'node:child_process';
import { copyFile, mkdtemp, rm, stat } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const pageFile = process.argv[2];
if (!pageFile) {
  throw new Error('Usage: node docs/pr-focus/record.mjs /path/to/page.html');
}

const { chromium } = createRequire(import.meta.url)('playwright');
const output = dirname(fileURLToPath(import.meta.url));
const budget = 3_000_000;
const interval = 100;
const pageUrl = pathToFileURL(resolve(pageFile)).href;
const workspace = await mkdtemp(join(tmpdir(), 'pr-focus-record-'));

const encode = String.raw`
import io
import json
import sys
from PIL import Image

def verify_gif(data):
    stream = io.BytesIO(data)

    def read(size):
        block = stream.read(size)
        if len(block) != size:
            raise ValueError("Truncated GIF")
        return block

    def skip_palette(flags):
        if flags & 0x80:
            read(3 * (2 << (flags & 7)))

    if read(6) != b"GIF89a":
        raise ValueError("Expected GIF89a")
    skip_palette(read(7)[4])
    frames = 0
    loop = False
    while True:
        marker = read(1)
        if marker == b"\x2c":
            skip_palette(read(9)[8])
            read(1)  # LZW minimum code size
            while size := read(1)[0]:
                read(size)
            frames += 1
        elif marker == b"\x21":
            label = read(1)
            if label == b"\xf9":
                if read(1) != b"\x04" or read(5)[-1] != 0:
                    raise ValueError("Invalid graphic control extension")
            elif label == b"\xff" and not loop:
                if read(12) != b"\x0bNETSCAPE2.0" or read(5) != b"\x03\x01\x00\x00\x00":
                    raise ValueError("Expected NETSCAPE2.0 infinite looping")
                loop = True
            else:
                raise ValueError(f"Unexpected GIF extension: {label.hex()}")
        elif marker == b"\x3b":
            if stream.read(1) or not loop or frames < 2:
                raise ValueError("Expected a complete looping animation")
            return frames
        else:
            raise ValueError(f"Unexpected GIF block: {marker.hex()}")

paths, durations = json.load(sys.stdin)
frames = []
for path in paths:
    with Image.open(path) as image:
        frames.append(image.convert("RGB").resize((832, 468), Image.Resampling.BOX))

# A shared palette without dithering keeps unchanged pixels identical across frames.
sample = Image.new("RGB", (192, 108 * len(frames)))
for index, frame in enumerate(frames):
    sample.paste(frame.resize((192, 108), Image.Resampling.NEAREST), (0, 108 * index))
palette = sample.quantize(colors=24)
indexed = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
gif = io.BytesIO()
indexed[0].save(gif, format="GIF", save_all=True, append_images=indexed[1:],
                duration=durations, loop=0, optimize=True)
data = gif.getvalue()
print(verify_gif(data))
with open(sys.argv[1], "wb") as file:
    file.write(data)
`;

async function record(page, name, play) {
  await page.goto(pageUrl);
  await page.evaluate(() => document.fonts.ready);
  await page.evaluate(() => {
    const pointer = document.createElement('div');
    pointer.id = 'recording-pointer';
    pointer.style.cssText = 'position:fixed;left:0;top:0;z-index:2147483647;pointer-events:none';
    pointer.innerHTML = `<svg width="26" height="30" viewBox="0 0 26 30" aria-hidden="true">
      <path d="M1 1L2 23L8 17L13 27L18 24L13 15L22 14Z"
        fill="#121619" stroke="#fff" stroke-width="2" stroke-linejoin="round"/>
    </svg>`;
    document.body.append(pointer);
  });
  const paths = [];
  const durations = [];
  async function frame(duration = interval) {
    const path = join(workspace, `${name}-${paths.length}.png`);
    await page.screenshot({ path, caret: 'hide' });
    paths.push(path);
    durations.push(duration);
  }
  async function animate(count, step) {
    for (let index = 1; index <= count; index++) {
      await step(index / count);
      await frame();
    }
  }
  const hold = (duration) => { durations[durations.length - 1] += duration; };
  let position = { x: 28, y: 30 };
  async function move(x, y) {
    await page.mouse.move(x, y);
    await page.locator('#recording-pointer').evaluate((pointer, { x, y }) => {
      pointer.style.transform = `translate(${x}px, ${y}px)`;
    }, { x, y });
    position = { x, y };
  }
  async function pointAt(target) {
    const { x, y, width, height } = await target.boundingBox();
    const start = position;
    const end = { x: x + Math.min(width / 2, 80), y: y + height / 2 };
    if (!await target.evaluate((element, { x, y }) => element.contains(document.elementFromPoint(x, y)), end)) {
      throw new Error(`The cursor cannot reach ${await target.textContent()} at (${end.x}, ${end.y})`);
    }
    await animate(7, (progress) => move(
      interpolate(start.x, end.x, ease(progress)),
      interpolate(start.y, end.y, ease(progress)),
    ));
  }
  async function click() {
    await page.mouse.click(position.x, position.y);
  }
  async function scrollTo(target, margin = 24, count = 8, container = null) {
    const { start, end } = await target.evaluate((element, { margin, container }) => {
      const scroller = container ? element.closest(container) : document.scrollingElement;
      const start = container ? scroller.scrollTop : window.scrollY;
      const height = container ? scroller.clientHeight : window.innerHeight;
      const destination = start + element.getBoundingClientRect().top - margin;
      return { start, end: Math.max(0, Math.min(destination, scroller.scrollHeight - height)) };
    }, { margin, container });
    const scroll = (progress) => page.evaluate(({ container, top }) => {
      const scroller = container ? document.querySelector(container) : window;
      scroller.scrollTo({ top, behavior: 'instant' });
    }, { container, top: interpolate(start, end, ease(progress)) });
    if (count === 0) await scroll(1);
    else if (start !== end) await animate(count, scroll);
  }
  await move(position.x, position.y);
  await play({ frame, animate, hold, pointAt, click, scrollTo });
  const gif = join(workspace, name);
  const frames = Number(execFileSync(process.env.GIF_PYTHON || 'python3', [
    '-c', encode, gif,
  ], { input: JSON.stringify([paths, durations]), encoding: 'utf8' }));
  return { name, gif, frames, bytes: (await stat(gif)).size };
}

function interpolate(start, end, progress) {
  return start + (end - start) * progress;
}

function ease(progress) {
  return progress * progress * (3 - 2 * progress);
}

try {
  const browser = await chromium.launch();
  const scenes = [];
  try {
    const page = await browser.newPage({
      viewport: { width: 1120, height: 630 },
      colorScheme: 'light',
    });
    page.setDefaultTimeout(10_000);
    const admission = page.locator('#map button[data-id="startupwriteadmission"]');
    const drawer = page.locator('#drawer');

    scenes.push(await record(page, 'map-and-drawer.gif', async ({ frame, animate, hold, pointAt, click, scrollTo }) => {
      const mapHeading = page.getByRole('heading', { name: 'Each class in its layer' });
      await scrollTo(mapHeading, 24, 0);
      await frame(1000);
      await scrollTo(page.locator('#map'));
      hold(450);
      await scrollTo(admission, 240, 10);
      await pointAt(admission);
      await page.waitForTimeout(250);
      await frame(900);
      await click();
      // Pause the drawer transition so each screenshot shows a different position.
      const slide = await drawer.evaluateHandle((element) => {
        const transition = element.getAnimations().find((animation) => animation.transitionProperty === 'transform');
        transition.pause();
        return transition;
      });
      await animate(6, (progress) => slide.evaluate((transition, progress) => {
        transition.currentTime = transition.effect.getTiming().duration * progress;
      }, progress));
      await slide.dispose();
      hold(2100);
    }));

    scenes.push(await record(page, 'look-closely.gif', async ({ frame, hold, pointAt, click, scrollTo }) => {
      await admission.click();
      const card = drawer.locator('.looks > li').first();
      const show = card.getByRole('button', { name: /^Show lines/ });
      await show.scrollIntoViewIfNeeded();
      await frame(1000);
      await pointAt(show);
      hold(350);
      await click();
      const clicked = performance.now();
      for (let index = 0; index < 6; index++) {
        const delay = clicked + index * interval - performance.now();
        if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
        await frame();
      }
      hold(2100);
      const callers = card.getByText(/^Called from /).first();
      await scrollTo(callers, 365, 7, '#drawer');
      await pointAt(callers);
      hold(350);
      await click();
      await frame();
      await scrollTo(callers, 275, 7, '#drawer');
      hold(2400);
    }));

    scenes.push(await record(page, 'tests.gif', async ({ frame, hold, pointAt, scrollTo }) => {
      // Wrap long test links in the recording so they fit in their columns.
      await page.addStyleTag({ content: '.tests a { overflow-wrap: anywhere; }' });
      const heading = page.getByRole('heading', { name: 'Tests to look at' });
      const lateHandler = page.getByText('Late handler across both Spring Boot starters', { exact: true });
      const startPosition = page.getByText('Start position through subscription wrappers', { exact: true });
      await scrollTo(heading, 24, 0);
      await frame(700);
      await pointAt(page.getByText('Replay across both Spring Boot starters', { exact: true }));
      hold(1800);
      await scrollTo(lateHandler, 24, 10);
      await pointAt(lateHandler);
      hold(2200);
      await scrollTo(startPosition, 24, 10);
      await pointAt(startPosition);
      hold(2400);
    }));
  } finally {
    await browser.close();
  }

  const total = scenes.reduce((bytes, scene) => bytes + scene.bytes, 0);
  for (const { name, frames, bytes } of scenes) {
    console.log(`${name}: ${frames} frames, ${bytes} bytes`);
  }
  if (total > budget) {
    throw new Error(`GIFs total ${total} bytes. Limit is ${budget} bytes.`);
  }
  for (const { name, gif } of scenes) {
    await copyFile(gif, join(output, name));
  }
  console.log(`Total: ${total} bytes`);
} finally {
  await rm(workspace, { recursive: true, force: true });
}
