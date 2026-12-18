---
name: event-model
description: Write, check and draw an event model, the slices of screens, commands, events, read models and automations a change runs through, as a `.eventmodel.yml` file linked to its domain story steps. Use when asked to event-model a change or a story, to write or fix an `.eventmodel.yml`, to check one with its validator, or to draw one as a picture.
---

# Event model

An event model says what a change does as a row of slices read left to right in time. Each slice is one decision. A person on a screen asks for a command that records events, a view is built from events, or an automation reacts to events. A slice can point at the domain story sentence it belongs to with `step: {board, n}`.

The model is one YAML file, `<stem>.eventmodel.yml`. Scripts take file paths as arguments and assume no repository layout, so the model can live beside its stories anywhere.

## Steps

1. **Write the model.** Read `references/event-model.md` now. It holds the grammar, the rules, the lane model and a worked example. Start from `examples/order-coffee.eventmodel.yml` when no model exists yet, or when a story exists, from the skeleton `scripts/from_story.py` writes from it. From this directory it validates with `python3 scripts/validate.py examples/order-coffee.eventmodel.yml`, because its story `examples/coffee-order.story.json` sits beside it. A model whose story lives elsewhere needs `--stories`, or in a workshop `--steps`, or R10 reports no story. Check every `stateChange` slice against "what does the system save here?" (the What an event is section of the reference), and rewrite each one that saves nothing as a `stateView` slice, with the choice carried as a field of the next command that saves. Data that exists before the story gets its own event, as Data from before the story says. Put one decision in each slice, define each screen, command, event, readmodel and automation once, and name it everywhere else. Link a slice to its story sentence with `step` when a story exists. Write the read models up front. Add a `stateView` slice for the screen right before each `stateChange` slice whose screen shows data, and a `readmodel` on every automation that reacts to events, so event, read model, automation and command run in that order (rule R15). One event may feed several read models. A system outside the change, such as Google, appears only as the external events in its own lane, as the Outside systems section of the reference says. When the change runs through more than one process, give each its own flow under `flows`, as the Flows section of the reference says.

2. **Validate it.**

   ```bash
   python3 scripts/validate.py MODEL --stories DIR
   ```

   `DIR` holds the `*.story.json` files the `step` entries name. Leave `--stories` out when they sit beside the model. Run it after every edit, since one unquoted colon breaks the whole file. The script owns its usage text, `validate.py --help`.

3. **Fix every finding.** Each finding is one line naming the line number, the rule and the fix. Apply the fix it gives and go back to step 2. The step is done when the script prints `ok: <file>: <N> slices, <L> lanes` and exits 0.

4. **Draw it.**

   ```bash
   python3 scripts/render.py MODEL --stories DIR
   ```

   The script checks the model first, so a model with findings prints them and writes nothing. Otherwise it writes two pictures per flow beside the model, the slices and the scenario grid, named as the Flows section of the reference lists, and prints one `wrote:` line per picture. `examples/order-coffee.eventmodel.svg` and `examples/order-coffee.eventmodel.scenarios.svg` are what it draws for the example. Look at every picture a `wrote:` line names in a headless browser, so the user's browser pane and windows stay where the user left them:

   ```bash
   agent-browser --session em open "file://$PWD/PICTURE.svg"
   agent-browser --session em set viewport 1600 1200
   agent-browser --session em eval "document.documentElement.setAttribute('data-theme','dark')"
   agent-browser --session em screenshot OUT/PICTURE-dark.png
   agent-browser --session em close
   ```

   Take one screenshot in light and one in dark, read each PNG at reading size, and in the same `eval` compare every `<text>` with its box through `getBBox()`, since a clipped label is silent. Keep the pictures beside the model so a reader can open them without running anything, except in workshop mode, which keeps them out. The script owns its usage text, `render.py --help`.

5. **Export it.**

   ```bash
   python3 scripts/export.py MODEL --stories DIR
   ```

   The script checks the model first, so a model with findings prints them and writes nothing. Otherwise it writes `<stem>.eventmodel.json` beside the model, or at `-o OUT`, an eventmodelschema document that a reader with an external tool can open. The document is checked against the schema copy in `references/eventmodelschema/` before the file exists. Read that directory's `README.md` for the mapping, what is not exported and the license caveat. The script owns its usage text, `export.py --help`.

## Workshop mode

When the stories live in a workshop tool and not as `*.story.json` files, the tool exports them as a JSON list (shape in the Workshop mode section of `references/event-model.md`), and the three scripts take it with `--steps FILE` in place of `--stories DIR`. Without it, R10 looks for story files that are not there and the run fails. Every slice must then carry a `step`, and a `step` is never removed or renumbered to make R10 pass. The list's shape, the attributes `render.py` then writes on each picture's root `<svg>` and why the pictures are not kept beside the model are in the Workshop mode section of `references/event-model.md`.

```bash
OUT="$(mktemp -d)"
python3 scripts/validate.py MODEL --steps STEPS
python3 scripts/render.py MODEL --steps STEPS -o "$OUT/story.eventmodel.svg"
python3 scripts/export.py MODEL --steps STEPS -o "$OUT/story.eventmodel.json"
```

Render into a new empty folder every time, since `render.py` never deletes what an earlier run wrote. Do not keep the pictures beside the model, because the workshop's view document is where readers see them. Look at every picture the run writes in that folder as step 4 says, the scenario grids too. Export also checks R10, so it takes `--steps` too, and its JSON goes to the folder as well. In workshop mode there is no story file for `from_story.py` to read, so the skeleton is written by hand from the steps file's titles and sentence numbers.

## Start from a story

When a domain story exists and no model does, write the skeleton first.

```bash
python3 scripts/from_story.py STORY
```

It writes `<story stem>.eventmodel.yml` beside the story, or at `-o OUT`, and never overwrites. Every sentence where a person or a group hands work to a system becomes a `stateChange` slice linked to that sentence, with a `# CHECK` comment, since the script cannot tell a sentence that saves something from one that only looks or picks. Every other sentence is skipped with one line on stderr, and a system that acts on its own is an automation slice for you to write by hand. The names it cannot know are `TODO screen N`, `TODO command N` and `TODO event N`. Replace every one, then continue at step 2, where rule R11 reports each of those three forms still left, and no other text that starts with TODO. The script owns its usage text, `from_story.py --help`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | valid, drawn, exported or written |
| 1 | findings, a refused story, an existing output, a document that breaks the schema, or a bad command line |
| 2 | the file cannot be read or the output cannot be written, or no interpreter has what the script needs |

An exit 2 with an `UNSUPPORTED:` line means no interpreter has PyYAML, or for `export.py` PyYAML and jsonschema. Set `EVENT_MODEL_PYTHON` to one that can import them and run the step again. `from_story.py` needs no PyYAML. The four scripts share the exit codes.
