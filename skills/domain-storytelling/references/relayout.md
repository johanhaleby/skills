# Re-layout

`scripts/relayout.py` lays out an existing Egon v3 `.egn` file again and changes nothing but its geometry.

```bash
python3 scripts/relayout.py story.egn --out story.egn
python3 scripts/relayout.py story.egn --patch
```

Without `--out` the file goes to stdout. `--patch` prints only the geometry that moved, as JSON keyed by element id:

```json
{
 "actor_1": {"x": 40, "y": 120},
 "activity_3": {"waypoints": [
  {"original": {"x": 78, "y": 158}, "x": 78, "y": 196},
  {"original": {"x": 248, "y": 158}, "x": 210, "y": 196}
 ]}
}
```

An element whose geometry did not move is left out of the patch, so a story that is already laid out prints `{}`.

## What changes

| Element | Fields written |
| --- | --- |
| Actor, work object | `x`, `y` |
| Activity, note line | `waypoints` |
| Note | `x`, `y`, `width`, `height` |
| Frame | `x`, `y`, `width`, `height` |

Ids, names, types, icons, activity numbers and the order of the elements stay as they were. A link to a step by its element id still points at the same step afterwards. Two actors with the same name stay two actors.

A story that `story2egn.py` generated comes back byte for byte unchanged, so `--patch` on it prints `{}`. Two kinds of story are exceptions, because the `.egn` does not record what the layout used:

- A shape the spec pins with `at` is placed like any other.
- An unnumbered relation from a work object to an actor, such as "notifies", can be read as the arrow that ends a sentence, so the sentence is laid out differently.

Run `--patch` first and read it before writing over such a story.

`--patch` with `--out` naming the story itself exits with status 1 and does not write the file.

## How the story is read

The layout needs the sentences, and an `.egn` stores only arrows. A sentence starts at an arrow with a number and runs through the unnumbered arrows that follow it from one work object to the next. It ends at the first arrow back to an actor, preferring a label that opens with a preposition such as "to" or "from".

An unnumbered arrow whose label opens with a relation verb, such as "references" or "belongs", is a relation between work objects and never part of a sentence.

## Frames and notes

A shape is an actor or a work object.

| Element | How it is read | Where it goes |
| --- | --- | --- |
| Frame | A shape belongs to the smallest frame its centre is inside | Drawn round its members, their names and their notes |
| Frame with no members | Keeps its size | In a row under the story |
| Note with a line | Anchored to the shape its first line reaches | Beside that shape, inside the shape's frame |
| Note without a line | Anchored to the nearest shape | Beside that shape |

A shape outside a frame never ends up inside it, and two frames never overlap.

## Warnings

An element the layout does not place keeps its geometry, and the command prints a warning line naming its id on stderr. A file that is not an Egon v3 story exits with status 1 and an `error:` line.
