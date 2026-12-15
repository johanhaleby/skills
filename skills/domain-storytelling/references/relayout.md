# Re-layout

`scripts/relayout.py` arranges an existing Egon v3 `.egn` file and changes nothing but its geometry. A shape is an actor or a work object.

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

## Tidy or redraw

| The story | What `relayout.py` does |
| --- | --- |
| Drawn by hand, with no more than a quarter of its shapes stacked on another shape, and at least half of its arrows and note lines reaching their ends | Keeps every shape where it is. Pushes a shape that overlaps another to the nearest free spot in its own frame. Moves a note that is on top of something or under an arrow, or a note with a line that is more than 120 px from its shape or nearer another shape, to the nearest free spot beside its shape that no arrow crosses. A note without a line belongs to the nearest shape. Keeps every shape it moves wholly inside its frame, and grows a frame round a shape that sticks out of it unless the frame would then reach another frame or a shape outside it. Draws again, straight, each arrow and note line whose end moved or that doesn't reach its ends |
| Stacked or undrawn, the way a page leaves shapes it adds with no position and arrows it adds with no route | Draws the whole story from blank with `story2egn.py`'s layout |

## The score

`scripts/layout_score.py story.egn` prints the measurements of a layout as drawn and its `cost`, lower being better:

| Measurement | What it counts | Cost of one |
| --- | --- | --- |
| `undrawn` | Arrows and note lines that don't reach their ends | 10000 |
| `overlaps` | Pairs of shapes, with their names, and notes that overlap | 1500 |
| `through_shapes` | Arrows and note lines drawn through a shape or a note other than their own ends | 400 |
| `outside_frames` | Shapes whose icon or name sticks out of their frame, and notes outside the frame of the shape their line joins | 400 |
| `crossings` | Pairs of arrows, or an arrow and a note line, that cross and share no shape | 250 |
| `against_order` | Pairs of numbered steps drawn against the direction most pairs run in, right, left, down or up | 100 |
| `longest_arrow` | Pixels of the longest arrow | 2 |
| `note_distance` | Pixels between each note and the shape its line joins | 2 |
| `arrow_length` | Pixels of all arrows together | 1 |

`relayout.py` scores the story before and after. When the arranged story doesn't cost less, it returns the story unchanged, `--patch` prints `{}`, and stderr gets a line `kept: <file>: the drawing is already tidy` followed by both costs when the layout changed. The exit status is 0.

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

| Element | How it is read | Where it goes |
| --- | --- | --- |
| Frame | A shape belongs to the smallest frame its centre is inside | Drawn round its members, their names and their notes |
| Frame with no members | Keeps its size | In a row under the story |
| Note with a line | Anchored to the shape its first line reaches | Beside that shape, inside the shape's frame |
| Note without a line | Anchored to the nearest shape | Beside that shape |

A shape outside a frame never ends up inside it, and two frames never overlap.

## Warnings

The `kept:` line above is not a failure. An element the layout does not place keeps its geometry, and the command prints a warning line naming its id on stderr. A file that is not an Egon v3 story exits with status 1 and an `error:` line.
