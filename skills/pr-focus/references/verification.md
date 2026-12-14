# Verifying the page

Verify in a browser at the widths the page ships at. Nothing here is optional: a page that builds can still hide an arrow under a border or scroll sideways at phone width.

Step 7 runs this file in the subagent of the `verifier` entry in `DIR/dispatch.json`, whose prompt is this file's path with `DIR` filled in. It returns, and nothing else: the `failed` list at 1440 px and at 375 px, `results.viewport` of each run, one line per dark-mode screenshot on whether text, arrows and code read, the `impeccable detect` findings, and the checks it could not run with the reason.

## Serve it

A `file://` page cannot be driven by the built-in browser, so serve `DIR` over http and open it there:

```bash
cd DIR && python3 -m http.server 8765 --bind 127.0.0.1
```

Run it in the background, and stop it when the verification is done. `build` writes `page-checks.js` next to `page.html`, so the page can fetch it.

## Run the checks

1. Open `http://127.0.0.1:8765/page.html` in the built-in browser and set the window with `resize_window` `width: 1440, height: 900`.
2. Run this with the `javascript_tool`:
   ```js
   JSON.stringify(await eval(await (await fetch('/page-checks.js')).text()))
   ```
   `failed` must be empty. Each entry names the check and the values that broke it. The checks wait up to 4 seconds for the fonts and the arrows, so they can run straight after the page loads.
3. Set the `mobile` preset, reload and run it again. Use the preset: a raw width of 375 leaves the layout viewport wider, and the page's viewport meta only applies under the preset's mobile emulation. `results.viewport` must read 375.
4. Set `colorScheme: "dark"` and take a screenshot of the map and of an open drawer. Read both: text contrast, arrows and the code theme must all read on the dark background.
5. Reset with `preset: "desktop"` when done.

## Line notes

Open a drawer, show an excerpt, click a line number and shift-click another. A composer must open under the range with the text field focused, and Cmd+Enter must save it into a card under the range and a count in the tray. Reload and the note must still be there. At 375 px the numbers must be at least 24 px tall and the tray must not cover the composer. `sendToClaude` and the database only exist inside a published artifact, so a local check covers the copy path, and the other two are checked with a stub `window.claude`, as a stub answers `canSendToClaude` and records what `sendToClaude` gets, and `claude.use("mcp")` the same way, as `scripts/notes_harness.js` does.

The "Post to" choice is checked at 1440 px and at 375 px with a stub `claude.use("mcp")` whose `callTool` records its calls. With notes in the tray: the segmented control and the main button label must name the destination and stay inside the viewport, the status line must link to the review after a post, and with the stub returning `null`, or a page built without `--github-connector`, the GitHub option must stay enabled, the main button must read "Copy gh command for N notes", and the line under it must name `gh`. Paste one generated command into `bash -n` to check its syntax, and never run it. At 375 px the control's buttons must be at least 24 px tall and the tray must not cover the composer. A post to a real pull request, and a run of a generated `gh` command, are never part of the check, so a live post stays unverified unless the user does it.

## Screenshots

The built-in browser scales a 1440 px screenshot down to its pane, or crops it, so a box that looks cut off may not be. Before calling anything clipped, measure it with the `javascript_tool`, such as `el.getBoundingClientRect().right` against `innerWidth` or `el.scrollWidth` against `el.clientWidth`.

At 1440 px, look at the map with nothing pointed at, then point at one small box. At rest only the arrows between big boxes show, without labels, and after pointing a blue and an amber set shows with its labels. Look for an arrowhead cut by a border, a label over a box title and a band that has an empty column.

## Design gate

```bash
code=0; impeccable=$(python3 "<this skill's directory>/scripts/doctor.py" --impeccable) || code=$?
if [ "$code" -eq 0 ]; then
  "$impeccable" detect "DIR/page.html"
elif [ "$code" -eq 3 ]; then
  echo "design gate not run: Impeccable is not installed, run pr-focus doctor"
else
  echo "design gate not run: doctor.py failed with exit $code"
fi
```

`doctor.py --impeccable` prints where Impeccable is installed, in the skill folder or in a Claude Code plugin, which is the lookup `pr-focus doctor` uses. When it exits 3, Impeccable is not installed. Then report the design gate under the checks you could not run, with the reason "Impeccable is not installed, run pr-focus doctor", and finish the other checks.

`impeccable detect` may report the fonts the page loads from Google Fonts. Anything else is fixed in the assets (`assets/page.css`, `assets/page.js`), and the build runs again. The writing gate ran in step 6 of `SKILL.md`.

## What the report says

List each check and the widths it ran at, and say what was not run. A page checked at one width, or a drawer opened for one box, is reported as that.
