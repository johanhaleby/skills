#!/usr/bin/env python3
"""Write a skeleton event model from a domain story, one stateChange slice per sentence a person hands to a system."""
import argparse
import json
import os
import re
import sys
from pathlib import Path

import model
from validate import Parser

EPILOG = """\
Writes <story stem>.eventmodel.yml beside STORY (coffee-order.story.json gives
coffee-order.eventmodel.yml), or at -o OUT. An existing file is never overwritten.

The story is read the way story2egn reads it, so it refuses what story2egn refuses. A sentence
becomes one stateChange slice when its `from` actor is a person or a group and its `to` actor is
not, since a person on a screen asks a system to record something. The slice is named with the
sentence's words, links back with `step: {board, n}`, puts the screen with the `from` actor and the
event in the `to` actor's stream. Every other sentence is skipped with one line on stderr naming its
number and why. A system that acts on its own needs a trigger, so write that slice by hand.

Handing work to a system does not mean the system saves something, and the script cannot tell from
the words. Each slice therefore carries a `# CHECK` comment. Answer "what does the system save
here?" for every slice, and rewrite one that saves nothing as a stateView slice (a screen and its
read model), with the choice as a field of the next command that does save, then delete the comment.

The screen, command and event names are unknown here and are written as `TODO screen N`,
`TODO command N` and `TODO event N`, N being the sentence's position. Replace every one, then check
the model with validate.py, whose rule R11 reports each of those three forms still left, and no other text that starts with TODO. The skeleton can also carry R4 findings,
because actor names are copied verbatim, so an emoji-only actor gives an empty id and `Till` beside
`till` gives two names for one stream.

Writes the `slices` form, one flow named after the story's title. Move the slices under `flows`
by hand when the change runs through more than one process.

Needs no PyYAML. The file is written as text, each value as a double-quoted JSON string.

exit codes:
  0  written
  1  the story is refused, no sentence qualifies, OUT exists, or a bad command line
  2  STORY cannot be read or OUT cannot be written
"""

HEADER = "# Skeleton from a domain story. Name each screen, command and event, replace every TODO screen N, TODO command N and TODO event N, then run validate.py."

# PyYAML refuses what is not printable, and folds a double-quoted scalar at NEL, LS and PS
UNSAFE = re.compile("[^\t\n\r\x20-\x7e\xa0-퟿-�\U00010000-\U0010ffff]|[\x85  ]")


def scalar(value):
    """One YAML value. A JSON string is a double-quoted YAML scalar, so quotes, colons, `on` and the like stay text."""
    text = json.dumps(value, ensure_ascii=False)
    return UNSAFE.sub(lambda match: f"\\u{ord(match.group()):04x}", text)


def default_out(story):
    name = story.name
    stem = name[: -len(".story.json")] if name.endswith(".story.json") else story.stem
    return story.with_name(stem + ".eventmodel.yml")


def words(sentence):
    """The sentence in its own words, from verb object prep to."""
    obj = sentence.get("object") or {}
    parts = [sentence["from"], sentence.get("verb"), obj.get("name") if isinstance(obj, dict) else None,
             sentence.get("prep"), sentence.get("to")]
    return " ".join(str(part) for part in parts if part)


def skeleton(spec, self_starting):
    """The skeleton text and the skip notes, as (lines, skipped, count)."""
    icons = {actor["name"]: actor["icon"] for actor in spec["actors"]}
    slices, skipped, taken = [], [], set()
    for position, sentence in enumerate(spec["sentences"], 1):
        n = sentence.get("n", position)
        source, target = sentence["from"], sentence.get("to")
        if icons[source] not in self_starting:
            reason = f"{source} is not a person or a group, so it needs a trigger. Write an automation slice by hand"
        elif target is None:
            reason = "it has no `to` actor to record an event"
        elif icons[target] in self_starting:
            reason = f"{target} is a person or a group, not a system that records an event"
        else:
            reason = None
        if reason:
            skipped.append(f"sentence {n} skipped: {reason}")
            continue
        name = words(sentence)
        if not model.ident(name) or model.ident(name) in taken:
            name = f"{name} (sentence {position})"
        taken.add(model.ident(name))
        slices += [
            "  # CHECK: what does the system save here? If nothing (the person only looks or picks), make this a stateView slice",
            f"  - name: {scalar(name)}",
            "    type: stateChange",
            f"    step: {{board: {scalar(spec['title'])}, n: {json.dumps(n)}}}",
            "    screen:",
            f"      name: {scalar(f'TODO screen {position}')}",
            f"      to: {scalar(str(source))}",
            "    command:",
            f"      name: {scalar(f'TODO command {position}')}",
            "    events:",
            f"      - name: {scalar(f'TODO event {position}')}",
            f"        stream: {scalar(str(target))}",
        ]
    head = [HEADER, "eventmodel: 1", f"title: {scalar(spec['title'])}", "slices:"]
    return head + slices, skipped, len(taken)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = Parser(prog="from_story.py", description=__doc__.strip(), epilog=EPILOG,
                    formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("story", metavar="STORY", help="the .story.json file to start from")
    parser.add_argument("-o", "--out", metavar="OUT", help="where to write the model, default beside STORY")
    args = parser.parse_args(argv)

    story = Path(args.story)
    try:
        story.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        print(f"{story}: cannot read: {getattr(error, 'strerror', None) or error}", file=sys.stderr)
        return 2
    spec, reason, _ = model.read_story(story, model.story_icons())
    if reason:
        print(f"{story}: {reason}", file=sys.stderr)
        return 1
    lines, skipped, count = skeleton(spec, model.self_starting_icons())
    for note in skipped:
        print(note, file=sys.stderr)
    if not count:
        print(f"{story}: no sentence hands work from a person or a group to a system, so there is no slice to start. "
              "Write the model by hand from examples/order-coffee.eventmodel.yml", file=sys.stderr)
        return 1

    out = Path(args.out) if args.out else default_out(story)
    try:
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except FileExistsError:
        print(f"{out}: exists, so it is not overwritten. Pass -o OUT for another file or remove it", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"{out}: cannot write: {error.strerror or error}", file=sys.stderr)
        return 2
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as error:
        out.unlink(missing_ok=True)
        print(f"{out}: cannot write: {error.strerror or error}", file=sys.stderr)
        return 2
    print(f"wrote: {out}: {count} slices, {len(skipped)} sentences skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
