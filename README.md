# Skills


| Skill | What it does |
| --- | --- |
| [`domain-storytelling`](skills/domain-storytelling/SKILL.md) | Turns a described business process into one or more [Domain Stories](https://domainstorytelling.org), written as Egon.io files that open at [egon.io](https://egon.io) and as pictures. |
| [`egn-to-text`](skills/egn-to-text/SKILL.md) | Reads an Egon.io file (`.egn`, `.egn.svg`, and the older `.dst` and `.dst.svg`) and prints the story as text, so an agent can read a diagram it was handed. |
| [`event-model`](skills/event-model/SKILL.md) | Writes, checks and draws an event model, the slices of screens, commands, events, read models and automations a change runs through, as a `.eventmodel.yml` file linked to its domain story steps. Draws it as pictures and exports it as [eventmodelschema](https://github.com/JamesTryand/eventmodelschema) JSON. |
| [`executive-summary`](skills/executive-summary/SKILL.md) | Writes a short summary of what a piece of work does and why, such as a pull request or a step in a plan, for a reader who never saw the code, so the person who asked for it can explain the work to others. |
| [`pr-focus`](skills/pr-focus/SKILL.md) | Builds an interactive guide to a pull request. You can see which files changed, how they depend on each other and where to start reading. |

`domain-storytelling` uses `egn-to-text` to read stories that already exist, so install both. `event-model` reads the steps of a domain story through `domain-storytelling`, so install it too.

This is what `domain-storytelling` draws for [`coffee-order.story.json`](skills/domain-storytelling/examples/coffee-order.story.json), a five-sentence story about ordering a coffee. The matching [`.egn`](skills/domain-storytelling/examples/Order%20coffee.egn) file opens at [egon.io](https://egon.io) for further editing.

![Order coffee drawn as a domain story. The customer orders a flat white from the barista, who rings up the order, the customer taps a card on the point of sale, which prints a receipt, and the barista brews the coffee](skills/domain-storytelling/examples/Order%20coffee.egn.svg)

## Installing

In Claude Code, add this repository as a plugin marketplace and install the plugins you want:

```sh
/plugin marketplace add johanhaleby/skills
/plugin install domain-storytelling@johanhaleby-skills
/plugin install event-model@johanhaleby-skills
/plugin install executive-summary@johanhaleby-skills
/plugin install pr-focus@johanhaleby-skills
```

To use the other skills in Codex or another agent, copy or symlink their folders from `skills/` into the agent's skills directory, for example `~/.claude/skills`, `~/.agents/skills` or `~/.codex/skills`. Keep `domain-storytelling` and `egn-to-text` next to each other, because `domain-storytelling` finds `egn-to-text` as a sibling folder, and keep `event-model` next to `domain-storytelling` for the same reason.

The `domain-storytelling` and `egn-to-text` scripts need Python 3 and nothing outside the standard library. `event-model` also needs [PyYAML](https://pypi.org/project/PyYAML/), and `jsonschema` for its export, so run `pip install pyyaml jsonschema`. `executive-summary` has no scripts.

## pr-focus

`pr-focus` turns a pull request into an interactive review guide. It maps the changed files into architecture layers with what each uses, points out what to look at closely and why, lists the tests to read and shows the domain stories the change touches. A reviewer sees where to start and what matters, and loses less time in the diff.

Setup and details are in the [pr-focus docs](docs/pr-focus/README.md). This example uses [Occurrent PR 1560](https://github.com/johanhaleby/occurrent/pull/1560).

[![Hovering over StartupWriteAdmission on the map and opening its drawer](docs/pr-focus/map-and-drawer.gif)](docs/pr-focus/map-and-drawer.gif)

[![Opening the code excerpt and its callers from the Look closely at card](docs/pr-focus/look-closely.gif)](docs/pr-focus/look-closely.gif)

[![Reading the test notes for startup replay, subscription registration and catch-up reads](docs/pr-focus/tests.gif)](docs/pr-focus/tests.gif)

`pr-focus` works in Claude Code only. It publishes the guide as a Claude artifact and sends review notes back to Claude. It needs `python3`, `node`, `git`, `gh` and `jq`, plus the `impeccable` skill to verify the page.

## Running the tests

The tests need Python 3 and Node, and the `event-model` tests need PyYAML and jsonschema. CI runs them with Python 3.12 and Node 24.

```sh
python3 skills/domain-storytelling/scripts/test_story2egn.py
python3 skills/domain-storytelling/scripts/test_story_board.py
node skills/domain-storytelling/scripts/test-story-board.cjs
python3 skills/egn-to-text/scripts/test_egn2text.py
pip install pyyaml jsonschema
python3 skills/event-model/scripts/test_validate.py
python3 skills/event-model/scripts/test_from_story.py
python3 skills/event-model/scripts/test_export.py
python3 skills/event-model/scripts/test_render.py
```

## License

MIT, see [`LICENSE`](LICENSE).
