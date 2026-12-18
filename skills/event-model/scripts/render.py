#!/usr/bin/env python3
"""Draw each flow of an event model as a static SVG, lanes down and slices across, and its scenario grid."""
import argparse
import itertools
import json
import math
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path
from xml.sax.saxutils import escape

import model
from validate import Parser, add_steps_argument, steps_from

EPILOG = """\
Writes two pictures per flow, the event model and its scenario grid. A model with `slices` has
one flow, drawn at <stem>.eventmodel.svg beside MODEL (order-coffee.eventmodel.yml gives
order-coffee.eventmodel.svg) or at -o OUT, and its scenario grid has .scenarios before .svg,
order-coffee.eventmodel.scenarios.svg. A model with `flows` puts the flow's id before .svg
instead, order-coffee.eventmodel.pay-by-card.svg and
order-coffee.eventmodel.pay-by-card.scenarios.svg for the flow `Pay by card`. When OUT does not
end in .svg, the parts go after OUT, OUT.pay-by-card.svg. MODEL is validated first with the
rules R1 to R15. An invalid model prints the validator's findings, writes nothing and exits 1.
No picture is written when any of the paths is the model or a symbolic link.

Lanes come from the flow, top to bottom: one per screen actor, Automations, Commands and views, one
per event stream, for the screens and events the flow draws in the order the file defines them. One
column per slice in file order, except a stateView and the stateChange right after it on the same
screen, which share a column and one page. A box a slice names but does not define, another flow's
included, is drawn again with a dashed outline, except an event or read model an earlier slice of the
flow defines. That one gets an arrow from the earlier slice's box, through a corridor under the last
stream lane. No arrow runs left anywhere along its path, since time runs left to right. A read model also hears each dashed copy a later slice draws of an event it records again, so every slice that records the event has an arrow into it. A slice runs from its input
events to the read models and the screen, then the automation, the command and the events the
command records. Every read model has an arrow from each event it is built `on` that is recorded
before its slice. An event the slice itself records and its read model is built on gets no box or arrow
in the read model's column. No arrow runs from an event into an automation, so an automation slice's own read model
has the only arrow into it, dashed, and the
arrow into a command sent from a screen leaves the screen's button. Each slice is one
<g class="em-slice"> group, also where two slices share a column. Each command, event,
read model, automation and screen box is a focusable <g class="em-el" data-element="<kind>:<name>"> group
with role button and a title naming it, and a dashed copy has the same data-element as the box it copies, so
a viewer page can open one panel for both. A screen draws no more than the model gives it. An event with `class` has a D or I badge and the class under its name, an integration event
also a darker band along the bottom, and an event without `class` a paler fill and neither. A dashed
copy and a scenario grid sticky look like the event's definition, and each picture's legend has a row
for each of the three it draws.
When none of the
stacking orders it tries keeps the arrows from crossing, the picture is still written and a warning
line on stderr names each column where arrows cross, a shared column as both slice names joined by
" / ", counting the crossings inside it apart from those where
arrows between slices pass over it.

The picture has a viewBox and no width or height, so it scales to its container. Colours are
classes prefixed em- reading the host page's colour tokens, and for the four stickies their own palette, with
light fallbacks, and the file carries its own dark halves. Open it at reading size in light and
dark before trusting it, and compare each text with its box through getBBox().

The scenario grid has a heading per slice in file order and one row per scenario under it. A row
holds the scenario's name, then its given events, its command and what it ends with, in the
columns Given, When and Then. A row without `when` shows the slice's command, and a stateView row
has no command and ends in its read model with the answer. Data on an entry is listed under its
name as `key: value` lines, and a sticky shows at most 8 lines, then a +N more line counting
the name lines and data lines left out, a data line counting once however far it wraps.

stdout gets one line per picture in flow order, each flow's event model first and its scenario
grid second:
  wrote: <path>: <n> slices, <m> lanes
  wrote: <path>: <n> scenarios

Story steps (`step: {board, n}`) are looked up among *.story.json in --stories, by default
the directory holding MODEL. Their sentences head the columns.

With --steps FILE they are looked up in the workshop's JSON list of stories instead,
  [{"title": ..., "key": ..., "sentences": [{"n": 1, "text": ...}]}]
as validate.py reads it, and every slice must carry a `step`. The columns are headed from the list, and
each model picture's root <svg> (not the scenario grid's) gets five attributes:
  data-em-steps        JSON [{"board", "n", "text"}], the sentences the whole model is drawn against,
                       each once in the order the slices first name it, the same on every picture
  data-em-story-steps  JSON [{"board", "n", "text"}], EVERY sentence of every board the model names, as the
                       --steps list gives them, in board order then `n` order, the same on every picture.
                       Compare with data-em-steps by (board, n): a sentence whose (board, n) is not in
                       data-em-steps was not drawn. Two sentences may share a number, and data-em-steps
                       joins their texts where this lists each
  data-em-flow         the flow's id, empty for a `slices` model
  data-em-flow-index   the flow's place in the YAML from 1, not its place in the file names
  data-em-flow-count   how many flows the model has
Without --steps the root carries none of them. Render into a new empty folder with -o each time, since
a picture left by an earlier render of other flows stays where it was.

PyYAML is needed. Without it here, the script relaunches once through
scripts/run_with_yaml.py, which tries EVENT_MODEL_PYTHON first.

exit codes:
  0  drawn
  1  findings, or a bad command line
  2  MODEL cannot be read, OUT cannot be written, or no interpreter has PyYAML
"""

# colour tokens as (light, dark) literals, as the host page defines them, then the sticky palette below it
TOKENS = {
    "surface": ("#fcfcfb", "#1a1a19"),
    "panel": ("#ffffff", "#222221"),
    "panel-2": ("#f4f4f2", "#2b2b29"),
    "line": ("#dcdcd6", "#3a3a37"),
    "ink": ("#0b0b0b", "#ffffff"),
    "ink-2": ("#52514e", "#c3c2b7"),
    "ink-3": ("#78776f", "#96958c"),
    "accent": ("#2a78d6", "#3987e5"),
    # the event modeling and event storming palette for the four sticky kinds. A host page has no
    # such tokens, so the literals below are the colours and the dark pair is declared under the same name
    "em-event-fill": ("#FFD9A6", "#4A2F0F"),
    "em-event-line": ("#E8890C", "#F0A24A"),
    # an event named only in this model, paler than a published event's fill in both schemes
    "em-event-made-fill": ("#FFF0DC", "#2E2416"),
    "em-command-fill": ("#CFE6FF", "#10304F"),
    "em-command-line": ("#2F80ED", "#6FB3FF"),
    "em-readmodel-fill": ("#CFF2D2", "#113A1F"),
    "em-readmodel-line": ("#2E9E4B", "#5FCF7C"),
    "em-automation-fill": ("#E6D9FA", "#2D1F4A"),
    "em-automation-line": ("#8E5CD9", "#B48CF5"),
    # a screen's button, darker than the accent so its white words read at 4.5:1 in both schemes
    "em-button-fill": ("#2468c4", "#2a6dc9"),
    "em-button-text": ("#ffffff", "#ffffff"),
    # a screen's page, lighter than its title bar in both schemes, and the grey lines standing in for its values
    "em-paper": ("#ffffff", "#34342f"),
    "em-chrome": ("#f4f4f2", "#262624"),
    "em-placeholder": ("#d6d6cf", "#4c4c47"),
}
SANS = 'font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif'
MONO = "font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
# class -> colour properties by token, then the rest of the rule
COLOURS = [
    ("em-bg", {"fill": "surface"}, ""),
    ("em-lane-a", {"fill": "surface"}, ""),
    ("em-lane-b", {"fill": "panel-2"}, ""),
    ("em-sep", {"stroke": "line"}, "stroke-width:1"),
    ("em-event", {"fill": "em-event-fill", "stroke": "em-event-line"}, "stroke-width:1.5"),
    # after em-event, so an event without `class` keeps the outline and takes the paler fill
    ("em-event-made", {"fill": "em-event-made-fill"}, ""),
    ("em-event-band", {"fill": "em-event-line"}, ""),
    ("em-badge", {"fill": "panel", "stroke": "em-event-line"}, "stroke-width:1"),
    ("em-badge-text", {"fill": "ink"}, f"font-size:11px;font-weight:700;{SANS}"),
    ("em-readmodel", {"fill": "em-readmodel-fill", "stroke": "em-readmodel-line"}, "stroke-width:1.5"),
    ("em-command", {"fill": "em-command-fill", "stroke": "em-command-line"}, "stroke-width:1.5"),
    ("em-automation", {"fill": "em-automation-fill", "stroke": "em-automation-line"}, "stroke-width:1.5"),
    # an automation's inner outline, in the grey of the gear because the automation's own line token belongs to
    # its sticky class alone
    ("em-automation-ring", {"stroke": "ink-3"}, "stroke-width:1.5"),
    ("em-error", {"fill": "panel", "stroke": "ink"}, "stroke-width:1.5"),
    ("em-screen", {"fill": "em-paper", "stroke": "line"}, "stroke-width:1.5"),
    ("em-key-ref", {"fill": "panel", "stroke": "ink-3"}, "stroke-width:1.5"),
    ("em-ref", {}, "stroke-dasharray:5 3"),
    ("em-wf-title", {"fill": "em-chrome"}, ""),
    ("em-wf-dot", {"fill": "ink-3"}, ""),
    ("em-wf-address", {"fill": "em-paper", "stroke": "line"}, "stroke-width:1"),
    ("em-wf-placeholder", {"fill": "em-placeholder"}, ""),
    ("em-wf-input", {"fill": "panel", "stroke": "ink-3"}, "stroke-width:1"),
    ("em-wf-button", {"fill": "em-button-fill"}, ""),
    ("em-edge", {"stroke": "ink-3"}, "stroke-width:1.5;stroke-linejoin:round"),
    ("em-edge-reads", {}, "stroke-dasharray:4 3"),
    ("em-arrow", {"fill": "ink-3"}, ""),
    ("em-gear", {"fill": "ink-3"}, "fill-rule:evenodd"),
    ("em-timeline", {"stroke": "ink-3"}, "stroke-width:1.5"),
    ("em-name", {"fill": "ink"}, f"font-size:14px;{SANS}"),
    ("em-head", {"fill": "ink"}, f"font-size:14px;font-weight:600;{SANS}"),
    ("em-lane-label", {"fill": "ink-2"}, f"font-size:14px;font-weight:600;{SANS}"),
    ("em-sub", {"fill": "ink-2"}, f"font-size:11px;{MONO}"),
    ("em-note", {"fill": "ink-2"}, f"font-size:11px;{SANS}"),
    ("em-wf-heading", {"fill": "ink"}, f"font-size:14px;font-weight:600;{SANS}"),
    ("em-wf-url", {"fill": "ink-2"}, f"font-size:11px;{SANS}"),
    ("em-wf-text", {"fill": "ink-2"}, f"font-size:11px;{SANS}"),
    ("em-wf-label", {"fill": "ink-2"}, f"font-size:11px;{SANS}"),
    ("em-wf-btn", {"fill": "em-button-text"}, f"font-size:14px;font-weight:600;{SANS}"),
]

W = 150  # sticky width
DX = 30  # diagonal step between flow positions
PADX, PADY = 8, 8
LABEL_W = 124
LANE_PAD, ROW_GAP, MIN_LANE = 12, 18, 56
PAD_L, PAD_R = 18, 20
LANE_DX = 6  # gap between two arrows running side by side in a column's left or right margin
TRUNK_GAP = 8  # least gap between the trunk of the arrows down to a command's events and a box beside it
MARGIN_LANES = 2  # arrow lanes in each margin of a column, for the pieces of arrows between slices
TEXT_W = W - 2 * PADX
WAIT_W = 100
GEAR = 22  # an automation's gear, drawn left of its first name line
GEAR_GAP = 6  # between the gear and the name
RING = 3  # the inset of an automation's inner outline from its border
BADGE = 16  # a published event's D or I badge in its top right corner
BADGE_IN = 5  # the badge's inset from the sticky's top and right edges
BAND = 6  # the darker band along the bottom of an integration event
BADGE_LETTER = {"domain": "D", "integration": "I"}
EVENT_LABEL = {"domain": "Domain event", "integration": "Integration event", "made": "Event named only in this model"}
TIMELINE_H = 28  # the band holding the time arrow, between the top lanes and Commands and views
CORRIDOR_H = 16  # the band under the last stream lane holding one arrow between slices, LANE_DX taller per extra arrow
UNIT = {14: 8.0, 11: 6.6}  # estimated px per character
LH = {14: 18, 11: 14}
# characters XML 1.0 cannot hold, a stray control character or a lone surrogate
XML_BAD = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
KINDS_LABEL = {"screen": "Screen", "command": "Command", "event": "Event",
               "readmodel": "Read model", "automation": "Automation (processor)", "error": "Error"}


# ----------------------------------------------------------------------------- text


def esc(text):
    """TEXT for an attribute value or a text node. A tab, LF or CR goes out as a character reference,
    which an XML parser keeps as written in an attribute where it would turn the literal into a space."""
    clean = XML_BAD.sub("\ufffd", str(text))
    return escape(clean, {'"': "&quot;", "\t": "&#9;", "\n": "&#10;", "\r": "&#13;"})


def json_attribute(value):
    """VALUE as compact JSON text for an attribute, a character XML cannot hold written as a \\u escape so esc
    leaves it alone and a reader gets the text back as given."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return XML_BAD.sub(lambda each: f"\\u{ord(each.group()):04x}", text)


def measure(text, size):
    total = 0.0
    for c in text:
        total += 2.0 if unicodedata.east_asian_width(c) in "WF" else 1.15 if c.isupper() else 1.0
    return total * UNIT[size]


def _chunks(word, size, width):
    """Pieces of one over-wide word, cut after a dot where one fits and between characters otherwise."""
    out, cur = [], ""
    for piece in re.findall(r"[^.]*\.|[^.]+", word):
        if cur and measure(cur + piece, size) <= width:
            cur += piece
            continue
        if cur:
            out.append(cur)
            cur = ""
        for c in piece:
            if cur and measure(cur + c, size) > width:
                out.append(cur)
                cur = c
            else:
                cur += c
    return out + [cur]


def wrap(text, size, width):
    """Lines of text that fit width by estimate. A word wider than a line is broken, there is no line limit."""
    lines, line = [], ""
    for word in str(text).split():
        if measure(word, size) > width:
            if line:
                lines.append(line)
                line = ""
            *head, word = _chunks(word, size, width)
            lines += head
        trial = f"{line} {word}" if line else word
        if line and measure(trial, size) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    return lines or [""]


CAMEL_JOIN = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def wrap_class(name, size, width):
    """Lines of a class name broken at its camel-case joins, as many parts per line as fit, and a part
    wider than a line cut as wrap cuts a word."""
    lines, line = [], ""
    for part in CAMEL_JOIN.split(name):
        if line and measure(line + part, size) <= width:
            line += part
            continue
        if line:
            lines.append(line)
        if measure(part, size) > width:
            *head, part = _chunks(part, size, width)
            lines += head
        line = part
    return lines + [line]


def block(text, cls, size, width):
    return [(t, cls, size, LH[size]) for t in wrap(text, size, width)]


# ----------------------------------------------------------------------------- cells and links


class Cell:
    def __init__(self, kind, lane, step, rank, ref, lines, wire=None):
        self.kind, self.lane, self.step, self.rank, self.ref = kind, lane, step, rank, ref
        self.lines, self.wire = lines, wire
        self.look = None  # an event's look_of, None for every other kind
        self.slice = 0  # which slice of its column the box belongs to, 1 for a stateChange drawn with its view
        self.x = self.y = self.dx = 0
        self.w = wire["w"] if wire else W
        self.h = wire["h"] if wire else 2 * PADY + sum(line[3] for line in lines)

    @property
    def cx(self):
        return self.x + self.w // 2

    @property
    def cy(self):
        return self.y + self.h // 2


class Link:
    """An arrow. With `part`, the y of its corridor track, it is the piece of an arrow between slices that
    one column routes, and the end outside that column is None."""

    def __init__(self, src, dst, reads=False, label=None, part=None, button=False):
        self.src, self.dst, self.reads, self.label, self.part = src, dst, reads, label, part
        self.button = button  # it leaves the button at the bottom of its screen
        self.points = None


SCREEN_W = 2 * W  # a screen drawn as a page
UNDER = (SCREEN_W - W) // DX  # steps from a page to the command its button sends, so the command lines up with the page's right edge, under the button
SCREEN_IN = SCREEN_W - 2 * PADX
DOTS_W = 30  # the window dots before a screen's address
CHROME_H = 24
INPUT_H = 18
BAR_H, BAR_GAP = 7, 5  # a grey line standing in for a value
ROW_SEP = 8
BUTTON_PAD = 12


def slug(name):
    """The address in a screen's title bar, its name in lower case without a last word page or screen."""
    words = name.lower().split()
    if len(words) > 1 and "".join(ch for ch in words[-1] if ch.isalnum()) in ("page", "screen"):
        words = words[:-1]
    out, dash = "", False
    for ch in " ".join(words):
        if ch.isalnum():
            out += ("-" if dash and out else "") + ch
            dash = False
        else:
            dash = True
    return out


def address(name):
    """The slug on one line of the pill, cut with an ellipsis when it is wider than the pill."""
    text, width = slug(name), SCREEN_IN - DOTS_W - 14
    if measure(text, 11) > width:
        while text and measure(text + "…", 11) > width:
            text = text[:-1]
        text = text.rstrip("-") + "…"
    return [(text, "em-wf-url", 11, LH[11])]


def placeholders(item, lines):
    """Widths of the grey lines under a `shows` item, two for an item starting with Each since that
    reads as a list, the first three quarters as long as its label so a model always draws the same."""
    first = min(SCREEN_IN, max(48, round(0.75 * max(measure(t, 11) for t, *_ in lines))))
    return [first, round(0.85 * first)] if item.strip().lower().startswith("each ") else [first]


def wireframe(name, shows, asks, button):
    """A screen drawn as a page, a title bar with window dots and an address, the name as its heading,
    what it `shows` as a label over grey lines, what it `asks` as a label over an empty input and one
    filled button sized to its words at the bottom right."""
    url = address(name)
    heading = block(name, "em-wf-heading", 14, SCREEN_IN)
    rows = []
    for t in shows:
        lines = block(t, "em-wf-text", 11, SCREEN_IN)
        bars = placeholders(t, lines)
        rows.append(("text", lines, sum(line[3] for line in lines) + 3 + len(bars) * (BAR_H + BAR_GAP) - BAR_GAP, bars))
    for t in asks:
        lines = block(t, "em-wf-label", 11, SCREEN_IN)
        rows.append(("input", lines, sum(line[3] for line in lines) + 2 + INPUT_H, None))
    btn, bw = None, 0
    if button:
        btn = block(button, "em-wf-btn", 14, SCREEN_IN - 2 * BUTTON_PAD)
        bw = math.ceil(measure(button, 14)) + 2 * BUTTON_PAD if len(btn) == 1 else SCREEN_IN
    bh = sum(line[3] for line in btn) + 10 if btn else 0
    top = CHROME_H + 10 + sum(line[3] for line in heading) + ROW_SEP
    h = top + sum(r[2] + ROW_SEP for r in rows) + (bh + 8 if btn else 0)
    return {"url": url, "heading": heading, "top": top, "rows": rows, "button": btn, "bw": bw, "bh": bh,
            "w": SCREEN_W, "h": h}


def recorded_names(raw):
    """The names of the events a slice records, defined or referenced."""
    return [e if isinstance(e, str) else e["name"] for e in raw.get("events", []) if isinstance(e, (str, dict))]


def button_words(m, change):
    """The words on a stateChange's button, its `action` or else its command's name."""
    command = change["command"]
    return change.get("action") or (m.elements["command"][command] if isinstance(command, str) else command)["name"]


class Builder:
    """Turns one slice of a flow into cells and the links between them."""

    def __init__(self, m, flow):
        self.m = m
        self.ix = {(lane.kind, lane.name): i for i, lane in enumerate(m.lanes(flow))}
        self.defined = {}  # by kind and name, the box of each element an earlier slice of the flow defines
        self.echoes = {}  # by event name, the dashed copies earlier slices of the flow drew of an event they record
        # the events the flow records and those its earlier slices recorded, so a read model leaves out
        # those this slice or a later one records
        self.recorded = {n for raw in flow.slices for n in recorded_names(raw)}
        self.done = set()

    def lane_of(self, kind, d):
        if kind == "screen":
            return self.ix[("actor", d["to"])]
        if kind == "automation":
            return self.ix[("automations", "Automations")]
        if kind in ("command", "readmodel"):
            return self.ix[("commands", "Commands and views")]
        return self.ix[("stream", d["stream"])]

    def cell(self, kind, value, step, rank=None, button=None):
        """A referenced screen is a plain box where it is shown, and the whole page where the user
        acts on it, since `button` is given only for a stateChange slice."""
        ref = isinstance(value, str)
        d = self.m.elements[kind][value] if ref else value
        lane = self.lane_of(kind, d)
        rank = step if rank is None else rank
        if kind == "screen" and (not ref or button):
            wire = wireframe(d["name"], d.get("shows", []), d.get("asks", []), button)
            cell = Cell(kind, lane, step, rank, ref, [], wire)
        elif kind == "event":
            cell = Cell(kind, lane, step, rank, ref, event_lines(d))
        else:
            cell = Cell(kind, lane, step, rank, ref, self.name_lines(kind, d) + ([] if ref else self.sub_lines(d)))
        cell.name = d["name"]
        cell.look = look_of(d) if kind == "event" else None
        if cell.look == "integration":
            cell.h += BAND
        return cell

    @staticmethod
    def name_lines(kind, d):
        """The name, narrowed on an automation to the room right of its gear. A one-line automation name
        is as tall as the gear, so a cron line below it starts under the gear."""
        if kind != "automation":
            return block(d["name"], "em-name", 14, TEXT_W)
        lines = block(d["name"], "em-name", 14, TEXT_W - GEAR - GEAR_GAP)
        return [(*lines[0][:3], GEAR)] if len(lines) == 1 else lines

    @staticmethod
    def sub_lines(d):
        """The line under the name, a scheduled automation's cron."""
        return block(f"cron {d['schedule']}", "em-sub", 11, TEXT_W) if "schedule" in d else []

    def definition(self, kind, value):
        return self.m.elements[kind][value] if isinstance(value, str) else value

    def build(self, raw, then=None):
        """Cells and links of one slice, left to right from the input events through the read models
        and the screen, the automation and the command to the events it records. An event or read model
        an earlier slice of the flow defines gets a link from that slice's box, and any other input event
        recorded before the slice or in it is drawn once per slice as a dashed copy. `then`, the stateChange right
        after a stateView on the same screen, is drawn in the view's column, its command sent from the
        button of the page the view fills, and its boxes get `slice` 1. An automation's read model stacks
        below its command, unless render_svg finds another order of the lane that crosses fewer arrows."""
        cells, links, heard = [], [], {}

        def put(cell):
            cells.append(cell)
            return cell

        def copies(names):
            for name in names:
                if name not in heard and ("event", name) not in self.defined:
                    heard[name] = put(self.cell("event", name, 0))

        def hear(names, reader, label=None):
            for i, name in enumerate(names):
                src = self.defined.get(("event", name)) or heard[name]
                links.append(Link(src, reader, label=label if i == 0 else None))
                # a slice that records the event again draws it dashed, and the reader hears that record too
                for echo in self.echoes.get(name, []):
                    links.append(Link(echo, reader))

        own = set(recorded_names(raw))

        def so_far(names):
            """The events recorded before this slice or in it, an earlier slice's, its own or another flow's.
            A view shows the state at its point in time, so an event a later slice records, the stateChange
            sharing its column included, is not drawn into it."""
            return [name for name in names if name in self.done or name in own or name not in self.recorded]

        def view(value, step, below=None):
            # an event this slice records and its own read model is built on gets no box or arrow here
            ons = [name for name in so_far(self.definition("readmodel", value)["on"]) if name not in own]
            copies(ons)
            cell = put(self.cell("readmodel", value, step, rank=below))
            hear(ons, cell)
            return cell

        def act(change, screen):
            """The stateChange's command sent from the button on `screen`, and the events it records. The command
            sits under the button at the page's right edge, so the arrow from the button runs straight down."""
            at = screen.step + UNDER
            cmd = put(self.cell("command", change["command"], at))
            events = [put(self.cell("event", e, at + 1)) for e in change["events"]]
            links.append(Link(screen, cmd, button=True))
            links.extend(Link(cmd, e) for e in events)

        kind = raw["type"]
        if kind == "stateChange":
            screen = put(self.cell("screen", raw["screen"], 0, button=button_words(self.m, raw)))
            act(raw, screen)
        elif kind == "stateView":
            shown = view(raw["readmodel"], 1)
            button = button_words(self.m, then) if then else None
            # either slice of a pair may define the page, and the definition is what gets drawn
            page = then["screen"] if then and isinstance(raw["screen"], str) and isinstance(then["screen"], dict) \
                else raw["screen"]
            screen = put(self.cell("screen", page, 2, button=button))
            links.append(Link(shown, screen))
            if then:
                # the stateChange that follows on the same screen is drawn in this column, so the page the
                # view fills is the page the user acts on
                seen = len(cells)
                act(then, screen)
                for c in cells[seen:]:
                    c.slice = 1
        else:
            auto = self.definition("automation", raw["automation"])
            slot = raw.get("readmodel")
            # the slot reaches the command through the automation, which reads it and issues the command
            slot_view = view(slot, 1, below=3.5) if slot and ("readmodel", self.definition("readmodel", slot)["name"]) \
                not in self.defined else None
            au = put(self.cell("automation", raw["automation"], 2))
            cmd = put(self.cell("command", raw["command"], 3))
            events = [put(self.cell("event", e, 4)) for e in raw["events"]]
            # an event reaches the automation only through its to-do list, so the one arrow into it is the
            # list's, and a wait label hangs on that arrow
            if slot:
                links.append(Link(slot_view or self.defined[("readmodel", self.definition("readmodel", slot)["name"])],
                                  au, reads=True, label=wait_label(auto.get("wait"))))
            links.append(Link(au, cmd))
            links += [Link(cmd, e) for e in events]
        self.defined.update(((c.kind, c.name), c) for c in cells if not c.ref)
        for c in cells:
            if c.kind == "event" and c.name in self.m.before:
                self.defined[("event", c.name)] = c
            elif c.ref and c.kind == "event":
                self.echoes.setdefault(c.name, []).append(c)
        self.done.update(n for each in (raw, then) if each for n in recorded_names(each))
        return cells, links


def wait_label(wait):
    if not wait:
        return None
    label = block(wait["until"], "em-note", 11, WAIT_W)
    if wait.get("unless"):
        label += block("unless " + ", ".join(wait["unless"]), "em-note", 11, WAIT_W)
    return label or None


class Column:
    """The slices drawn in one column, one or a stateView with the stateChange on its screen, with the note
    lines of each."""

    def __init__(self, raws, cells, links, notes, label):
        self.raws, self.cells, self.notes, self.label = raws, cells, notes, label
        self.name = " / ".join(raw["name"] for raw in raws)
        # a link from a box an earlier slice drew crosses into this column through the corridor
        self.cross = [k for k in links if k.src not in cells]
        self.links = [k for k in links if k.src in cells]
        base = min(c.step for c in cells)
        self.span = max(c.step for c in cells) - base
        # the input events at the left end of the slice and the output events at its right end, each from
        # the one nearest the boxes it joins, the lowest input and the highest output first
        ends = [[c for c in cells if c.kind == "event" and c.step == step] for step in (base, base + self.span)]
        inputs = sorted(ends[0], key=lambda c: (-c.lane, -cells.index(c)))
        outputs = sorted(ends[1], key=lambda c: (c.lane, cells.index(c)))
        self.pad_l = PAD_L + (math.ceil(max(measure(t, 11) for t, *_ in label)) + 10 if label else 0)
        self.x = 0
        self.budget = [SEARCH_BUDGET]
        # each further input event sits one step right of the one before it, since it happened earlier, and
        # the rest of the slice moves right past the inputs, so the arrow up from each input has a channel
        # clear of the inputs stacked above it and no arrow has to run left
        shift = DX * max(len(inputs) - 1, 0)
        for c in cells:
            c.dx = int((c.step - base) * DX) + shift
        for k, c in enumerate(inputs):
            c.dx = k * DX
        self._stack(cells, outputs)
        self.outputs = outputs
        self.width = self.pad_l + max(c.dx + c.w for c in cells) + PAD_R

    @staticmethod
    def _stack(cells, outputs):
        """The events one command records happen at the same time, so they stack at one x. The arrows down
        to them share one trunk 15 pixels left of them, and the events move right until that trunk clears
        every other box between the command and the lowest event, as long as it still leaves the command's
        bottom."""
        commands = [c for c in cells if c.kind == "command" and c.dx < outputs[0].dx] if len(outputs) > 1 else []
        if not commands:
            return
        command = max(commands, key=lambda c: c.dx)
        bottom = max(c.lane for c in outputs)
        others = [c for c in cells if c is not command and c not in outputs and command.lane <= c.lane <= bottom]
        trunk = outputs[0].dx - 15
        while blocker := next((c for c in others if c.dx - TRUNK_GAP <= trunk <= c.dx + c.w + TRUNK_GAP), None):
            trunk = blocker.dx + blocker.w + TRUNK_GAP + 1
        if trunk <= command.dx + command.w - 15:
            for c in outputs:
                c.dx = trunk + 15


# ----------------------------------------------------------------------------- headers


def sentence_text(spec, n):
    found = []
    for number, s in zip(model.sentence_numbers(spec), spec["sentences"]):
        if number == n:
            obj = s.get("object")
            obj = obj.get("name") if isinstance(obj, dict) else obj
            found.append(" ".join(str(p) for p in (s.get("from"), s.get("verb"), obj, s.get("prep"), s.get("to")) if p))
    return " / ".join(found)


def head_notes(slices, stories_dir, workshop=None):
    """Per slice, the note lines under its name. The board shows only when the slices link more than one.
    `workshop`, a model.Steps, gives the sentences in place of the story files."""
    steps = [raw["step"] for raw in slices if "step" in raw]
    if workshop is not None:
        by_title = {entry["title"]: entry for entry in workshop.entries}
    else:
        titles = model.load_stories(stories_dir)[0] if steps else {}
    many = len({step["board"] for step in steps}) > 1
    notes = []
    for raw in slices:
        step = raw.get("step")
        note = []
        if step:
            if many:
                note.append(step["board"])
            if workshop is not None:
                note.append(f"{step['n']}. {model.steps_text(by_title[step['board']], step['n'])}")
            else:
                spec = titles[step["board"]][0][1]
                note.append(f"{step['n']}. {sentence_text(spec, step['n'])}")
        notes.append(note)
    return notes


# ----------------------------------------------------------------------------- routing


def _segs(points):
    return list(zip(points, points[1:]))


def _widened(cell, margin=2):
    return cell.x - margin, cell.x + cell.w + margin, cell.y - margin, cell.y + cell.h + margin


def _hits(segs, boxes):
    """Whether any of segs overlaps any of boxes, which come from _widened."""
    for (x1, y1), (x2, y2) in segs:
        lo_x, hi_x = min(x1, x2), max(x1, x2)
        lo_y, hi_y = min(y1, y2), max(y1, y2)
        for left, right, top, bottom in boxes:
            if hi_x > left and lo_x < right and hi_y > top and lo_y < bottom:
                return True
    return False


def _clash(a, b, overlap=True):
    (ax1, ay1), (ax2, ay2) = a
    (bx1, by1), (bx2, by2) = b
    a_vert, b_vert = ax1 == ax2, bx1 == bx2
    if a_vert != b_vert:
        (vx, vy1), (_, vy2) = a if a_vert else b
        (hx1, hy), (hx2, _) = b if a_vert else a
        return (hx1 < vx < hx2 or hx2 < vx < hx1) and (vy1 < hy < vy2 or vy2 < hy < vy1)
    if not overlap:
        return False
    if a_vert and ax1 == bx1:
        return min(max(ay1, ay2), max(by1, by2)) > max(min(ay1, ay2), min(by1, by2))
    if not a_vert and ay1 == by1:
        return min(max(ax1, ax2), max(bx1, bx2)) > max(min(ax1, ax2), min(bx1, bx2))
    return False


PORT = 6  # a side arrow meets a box this far from its middle, on the half facing the other end, and an arrow
# to a later slice leaving through the right side can take either half
LAST = 10  # shortest last segment of an arrow, long enough to hold its head


def _box(segs):
    xs = [x for seg in segs for x, _ in seg]
    ys = [y for seg in segs for _, y in seg]
    return min(xs), min(ys), max(xs), max(ys)


def _apart(a, b):
    return a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1]


def candidates(s, t, gaps=(), left_first=False):
    """Paths from box s to box t that never run left, since time runs left to right and an arrow pointing
    back reads as going back in time. Straight between their facing edges, out of the top or bottom of s
    near its left end or just left of t and into the left side of t, out of the right side of s and into
    the top or bottom of t, or out of the top or bottom of s, along a gap between stacked boxes and into the
    top or bottom of t.
    `left_first`, for an arrow with a wait label, puts the paths into the left side of t first, so the
    arrow rises near the label in the column's left margin."""
    down = t.y > s.y
    sy = s.y + s.h if down else s.y
    ty = t.y if down else t.y + t.h
    sp = s.cy + (PORT if t.cy > s.cy else -PORT)
    tp = t.cy + (PORT if s.cy > t.cy else -PORT)
    out = []
    lo, hi = max(s.x, t.x) + 15, min(s.x + s.w, t.x + t.w) - 15
    if lo <= hi:
        for x in sorted({lo, (lo + hi) // 2, hi}):
            out.append([(x, sy), (x, ty)])
    drops = sorted({x for x in (s.x + 15, t.x - 15) if s.x + 15 <= x <= s.x + s.w - 15 and x + 12 <= t.x})
    corner = [[(x, sy), (x, tp), (t.x, tp)] for x in drops]
    out = corner + out if left_first else out + corner
    lo, hi = max(s.x + s.w + 12, t.x + 15), t.x + t.w - 15
    for x in sorted({lo, hi} if lo <= hi else set()):
        out.append([(s.x + s.w, sp), (x, sp), (x, ty)])
    between = [gy for gy in gaps if min(s.cy, t.cy) < gy < max(s.cy, t.cy)]
    for gy in between:
        edge = t.y + t.h if gy > t.cy else t.y
        start = s.y + s.h if gy > s.cy else s.y
        if abs(gy - edge) < LAST:
            continue
        for sx in (s.x + 15, s.x + s.w - 15):
            for ex in (t.x + 15, t.x + t.w - 15):
                if sx <= ex:
                    out.append([(sx, start), (sx, gy), (ex, gy), (ex, edge)])
    return out


def button_box(c):
    """The left, right, top and bottom of the button at the bottom right of a screen drawn as a page."""
    right = c.x + c.w - PADX
    bottom = c.y + c.h - 8
    return right - c.wire["bw"], right, bottom - c.wire["bh"], bottom


def button_paths(s, t, gaps=()):
    """Paths from the bottom of screen s's button down to the command t below it, as the blueprint draws a
    command sent by the control the user clicks: straight down into its top, down and right into its left
    side, or down to a gap between stacked boxes and right into its top. None runs left, and the command
    sits under the button, so the straight paths are always there."""
    left, right, _, bottom = button_box(s)
    mid = (left + right) // 2
    tp = t.cy - PORT
    out = []
    lo, hi = max(left + 8, t.x + 15), min(right - 8, t.x + t.w - 15)
    if lo <= hi:
        out += [[(x, bottom), (x, t.y)] for x in sorted({(lo + hi) // 2, lo, hi})]
    if mid <= t.x - LAST:
        out.append([(mid, bottom), (mid, tp), (t.x, tp)])
    for gy in gaps:
        if bottom + LAST <= gy <= t.y - LAST:
            out += [[(mid, bottom), (mid, gy), (ex, gy), (ex, t.y)] for ex in (t.x + 15, t.x + t.w - 15) if mid <= ex]
    return out


def _spots(cell):
    """Where an arrow between slices can meet the top or bottom of a box, left to right a lane apart."""
    return list(range(cell.x + 15, cell.x + cell.w - 14, 2 * LANE_DX))


def corridor_paths(link, col, left, right):
    """Paths of the piece of an arrow between slices inside one column. Leaving its box, the piece goes
    straight down from the box's bottom edge to its corridor track, or round through a right margin lane,
    and runs along the track out of the column's right edge. The box's right side has two ports, so two
    pieces leaving an event with another event stacked under it go round apart. Arriving, it runs along
    the track from the column's left edge and rises into the bottom of its box, or goes up a left margin
    lane into the box's left side, the only way in for an arrow with a wait label."""
    ty = link.part
    if link.dst is None:
        s, edge = link.src, col.x + col.width
        sy = s.y + s.h
        out = [[(x, sy), (x, ty), (edge, ty)] for x in reversed(_spots(s))]
        sides = (s.cy + PORT, s.cy - PORT)
        return out + [[(s.x + s.w, side), (x, side), (x, ty), (edge, ty)] for side in sides for x in right]
    t = link.dst
    ey, tp = t.y + t.h, t.cy + PORT
    out = [] if link.label else [[(col.x, ty), (x, ty), (x, ey)] for x in _spots(t)]
    return out + [[(col.x, ty), (x, ty), (x, tp), (t.x, tp)] for x in left]


SEARCH_BUDGET = 1_000_000  # pairs checked per column over every stacking order and both passes, a path against a box or
# two paths against each other, before the fewest crossings found so far is kept
ORDERS = 24  # stacking orders of a column tried, from the rank order, so a long lane permutes only its last boxes.
# The lanes of a command's stacked events vary slowest, so the read model lanes get their orders first,
# and read model lanes with 24 orders or more leave those events in rank order


def _reorders(group, free):
    """The orders of a lane's stacked boxes in which only the boxes in `free` swap places among themselves."""
    slots = [i for i, c in enumerate(group) if c in free]
    for moved in itertools.permutations([group[i] for i in slots]):
        order = list(group)
        for i, c in zip(slots, moved):
            order[i] = c
        yield order


def route(col):
    """Picks one path per link that crosses no box, so that no two links between four different
    boxes cross or run along one line, and two links leaving or entering one box may share a line
    but never cross. Returns 0 then. Paths along the gaps between stacked boxes are tried only when
    the straight, corner and side paths cross and the column has budget left, and kept only when
    they cross less. A gap pass that runs out of budget while checking its paths against the boxes
    is dropped. When the search finds no clean choice within the column's budget, it picks each
    link's path with the fewest crossings so far and returns how many that left. A link whose every path
    runs through a box counts as one crossing too, so the stacking orders and the gap paths are tried
    for it."""
    gaps = sorted({y for c in col.cells for y in (c.y - ROW_GAP // 2, c.y + c.h + ROW_GAP // 2)})
    plain = _route(col, ())
    if not plain or col.budget[0] <= 0:
        return plain
    points = [k.points for k in col.links]
    crossings = _route(col, gaps)
    if crossings is None or crossings >= plain:
        for k, kept in zip(col.links, points):
            k.points = kept
        return plain
    return crossings


def _route(col, gaps):
    cells = col.cells
    xl = min(c.x for c in cells) - LAST
    xr = max(c.x + c.w for c in cells) + LAST
    links = sorted(col.links, key=lambda k: k.label is None)
    budget = col.budget
    widened = [(c, _widened(c)) for c in cells]
    options = []
    through = 0  # links with no path clear of the boxes, each drawn through one and counted as a crossing
    for link in links:
        others = [w for c, w in widened if c is not link.src and c is not link.dst]
        left, right = [xl - LANE_DX * i for i in range(MARGIN_LANES)], [xr + LANE_DX * i for i in range(MARGIN_LANES)]
        if link.part is not None:
            every = corridor_paths(link, col, left, right)
        elif link.button:
            every = button_paths(link.src, link.dst, gaps)
        else:
            every = candidates(link.src, link.dst, gaps, left_first=link.label is not None)
        assert every, f"no path at all from {link.src.name} to {link.dst.name if link.dst else 'the corridor'}"
        budget[0] -= len(every) * len(others)
        # gap paths multiply with the boxes stacked in the column, so checking them against the boxes
        # alone can spend many times the budget, and the plain pass has already drawn every link
        if gaps and budget[0] <= 0:
            return None
        clean = [segs for segs in map(_segs, every)
                 if (link.dst is None or abs(segs[-1][1][0] - segs[-1][0][0]) + abs(segs[-1][1][1] - segs[-1][0][1]) >= LAST)
                 and not _hits(segs, others)]
        through += not clean
        options.append(clean or [_segs(every[-1])])
    n = len(links)
    # a piece of an arrow between slices shares a line with no other arrow, so each one reads on its own
    related = [[a.part is b.part is None and (a.src is b.src or a.dst is b.dst) for b in links] for a in links]
    boxes = [[_box(segs) for segs in opts] for opts in options]
    seen = {}

    def clash(i, p, j, q):
        key = (i, p, j, q) if i < j else (j, q, i, p)
        budget[0] -= 1
        if key not in seen:
            seen[key] = not _apart(boxes[i][p], boxes[j][q]) and any(
                _clash(x, y, not related[i][j]) for x in options[i][p] for y in options[j][q])
        return seen[key]

    def solve(chosen, domains):
        """Each still open link with the paths that clash with no chosen path, the link with the
        fewest of them tried first. None when no clean choice is found within the budget."""
        if not domains:
            return chosen
        i = min(domains, key=lambda k: len(domains[k]))
        for p in domains[i]:
            if budget[0] <= 0:
                return None
            rest = {j: [q for q in qs if not clash(i, p, j, q)] for j, qs in domains.items() if j != i}
            if all(rest.values()):
                found = solve({**chosen, i: p}, rest)
                if found is not None:
                    return found
        return None

    picked = solve({}, {i: list(range(len(options[i]))) for i in range(n)})
    crossings = 0
    if picked is None:
        picked = {}
        for i in range(n):
            picked[i] = min(range(len(options[i])),
                            key=lambda p: sum(clash(i, p, j, q) for j, q in picked.items()))
        # a link picked early can box in one picked after it, so each link is picked again against all the
        # others until no change takes a crossing away
        better = True
        while better and budget[0] > 0:
            better = False
            for i in range(n):
                cost = [sum(clash(i, p, j, q) for j, q in picked.items() if j != i) for p in range(len(options[i]))]
                if cost[picked[i]] > min(cost):
                    picked[i], better = cost.index(min(cost)), True
        crossings = sum(clash(i, picked[i], j, picked[j]) for i in range(n) for j in range(i + 1, n))
    for i, link in enumerate(links):
        segs = options[i][picked[i]]
        link.points = [segs[0][0]] + [b for _, b in segs]
    return crossings + through


# ----------------------------------------------------------------------------- the picture


def text(x, top, line, anchor=None):
    t, cls, size, lh = line
    y = top + round((lh + size * 0.7) / 2)
    end = ' text-anchor="end"' if anchor == "end" else ""
    return f'<text class="{cls}" x="{x}" y="{y}"{end}>{esc(t)}</text>'


def stack(x, top, lines, anchor=None):
    out = []
    for line in lines:
        out.append(text(x, top, line, anchor))
        top += line[3]
    return out


def css():
    base, dark = [], []
    for cls, colours, rest in COLOURS:
        decl = ";".join([f"{p}:var(--{tok},{TOKENS[tok][0]})" for p, tok in colours.items()] + ([rest] if rest else []))
        base.append(f".{cls}{{{decl}}}")
        changed = [f"{p}:var(--{tok},{TOKENS[tok][1]})" for p, tok in colours.items() if TOKENS[tok][0] != TOKENS[tok][1]]
        if changed:
            dark.append((cls, ";".join(changed)))
    media = "".join(f":root:not([data-theme=\"light\"]) .{c}{{{d}}}" for c, d in dark)
    toggled = "".join(f":root[data-theme=\"dark\"] .{c}{{{d}}}" for c, d in dark)
    return "\n".join(base) + f"\n@media (prefers-color-scheme:dark){{{media}}}\n{toggled}"


def num(v):
    return f"{round(v, 1):g}"


def gear(cx, cy):
    """The usual settings cog, eight square teeth on a round body around a hole, one path filled even-odd."""
    outer, root, hole = GEAR / 2, GEAR / 2 * 0.72, GEAR / 2 * 0.34
    points = []
    for k in range(8):
        for r, da in ((root, -17), (outer, -11), (outer, 11), (root, 17)):
            a = math.radians(45 * k + da)
            points.append(f"{num(cx + r * math.cos(a))} {num(cy + r * math.sin(a))}")
    teeth = "M" + "L".join(points) + "Z"
    ring = (f"M{num(cx + hole)} {num(cy)}A{hole} {hole} 0 1 0 {num(cx - hole)} {num(cy)}"
            f"A{hole} {hole} 0 1 0 {num(cx + hole)} {num(cy)}Z")
    return f'<path class="em-gear" d="{teeth}{ring}"/>'


def look_of(event):
    """How an event definition is drawn, model.event_kind's `domain` or `integration`, or `made` for an
    event named only in this model. None, for an event a grid cannot find, keeps the plain event look."""
    return model.event_kind(event) or "made"


def event_lines(d):
    """An event's name, and for a published event its class under it, the name narrowed to the room left
    of its badge."""
    if look_of(d) == "made":
        return block(d["name"], "em-name", 14, TEXT_W)
    return (block(d["name"], "em-name", 14, TEXT_W - BADGE - BADGE_IN)
            + [(t, "em-sub", 11, LH[11]) for t in wrap_class(d["class"], 11, TEXT_W)])


def event_class(look):
    return "em-event em-event-made" if look == "made" else "em-event"


def event_marks(x, y, w, h, look):
    """An integration event's band along the bottom, rounded with the sticky's corners, and a published
    event's badge holding D or I. A made-up event and a plain one have neither."""
    out = []
    if look == "integration":
        x1, y0, y1 = x + w, y + h - BAND, y + h
        out.append(f'<path class="em-event-band" d="M{x} {y0}H{x1}V{y1 - 4}A4 4 0 0 1 {x1 - 4} {y1}'
                   f'H{x + 4}A4 4 0 0 1 {x} {y1 - 4}Z"/>')
    if look in BADGE_LETTER:
        bx, by = x + w - BADGE_IN - BADGE, y + BADGE_IN
        out.append(f'<rect class="em-badge" x="{bx}" y="{by}" width="{BADGE}" height="{BADGE}" rx="3"/>')
        out.append(f'<text class="em-badge-text" x="{bx + BADGE // 2}" y="{by + 12}" '
                   f'text-anchor="middle">{BADGE_LETTER[look]}</text>')
    return out


def draw_cell(c):
    cls = (event_class(c.look) if c.kind == "event" else f"em-{c.kind}") + (" em-ref" if c.ref else "")
    if not c.wire:
        out = [f'<rect class="{cls}" x="{c.x}" y="{c.y}" width="{c.w}" height="{c.h}" rx="4"/>']
        if c.kind == "event":
            return out + event_marks(c.x, c.y, c.w, c.h, c.look) + stack(c.x + PADX, c.y + PADY, c.lines)
        if c.kind != "automation":
            return out + stack(c.x + PADX, c.y + PADY, c.lines)
        names = [line for line in c.lines if line[1] == "em-name"]
        out += stack(c.x + PADX + GEAR + GEAR_GAP, c.y + PADY, names)
        out += stack(c.x + PADX, c.y + PADY + sum(line[3] for line in names), c.lines[len(names):])
        out.append(gear(c.x + PADX + GEAR / 2, c.y + PADY + c.lines[0][3] / 2))
        x0, y0, x1, y1 = c.x + RING, c.y + RING, c.x + c.w - RING, c.y + c.h - RING
        ring = "em-automation-ring" + (" em-ref" if c.ref else "")
        # a path and not a rect, so the painted rect under each text stays the sticky itself, and rx 1 at the corners
        d = (f"M{num(x0 + 1)} {num(y0)}H{num(x1 - 1)}A1 1 0 0 1 {num(x1)} {num(y0 + 1)}V{num(y1 - 1)}"
             f"A1 1 0 0 1 {num(x1 - 1)} {num(y1)}H{num(x0 + 1)}A1 1 0 0 1 {num(x0)} {num(y1 - 1)}"
             f"V{num(y0 + 1)}A1 1 0 0 1 {num(x0 + 1)} {num(y0)}Z")
        out.append(f'<path class="{ring}" fill="none" d="{d}"/>')
        return out
    wf = c.wire
    left, right = c.x + PADX, c.x + c.w - PADX
    pill = CHROME_H - 10
    out = [f'<rect class="{cls}" x="{c.x}" y="{c.y}" width="{c.w}" height="{c.h}" rx="4"/>',
           f'<rect class="em-wf-title" x="{c.x + 1}" y="{c.y + 1}" width="{c.w - 2}" height="{CHROME_H - 1}" rx="3"/>']
    out += [f'<circle class="em-wf-dot" cx="{left + 3 + 9 * i}" cy="{c.y + CHROME_H // 2}" r="3"/>' for i in range(3)]
    out.append(f'<rect class="em-wf-address" x="{left + DOTS_W}" y="{c.y + 5}" width="{right - left - DOTS_W}" '
               f'height="{pill}" rx="{pill // 2}"/>')
    out += stack(left + DOTS_W + 7, c.y + 5, wf["url"])
    out += stack(left, c.y + CHROME_H + 10, wf["heading"])
    y = c.y + wf["top"]
    for kind, lines, h, bars in wf["rows"]:
        out += stack(left, y, lines)
        if kind == "text":
            bar_y = y + sum(line[3] for line in lines) + 3
            for width in bars:
                out.append(f'<rect class="em-wf-placeholder" x="{left}" y="{bar_y}" width="{width}" '
                           f'height="{BAR_H}" rx="{BAR_H / 2}"/>')
                bar_y += BAR_H + BAR_GAP
        else:
            out.append(f'<rect class="em-wf-input" x="{left}" y="{y + h - INPUT_H}" width="{right - left}" '
                       f'height="{INPUT_H}" rx="3"/>')
        y += h + ROW_SEP
    if wf["button"]:
        bx, _, by, _ = button_box(c)
        out.append(f'<rect class="em-wf-button" x="{bx}" y="{by}" width="{wf["bw"]}" height="{wf["bh"]}" rx="4"/>')
        out += stack(bx + BUTTON_PAD, by + 5, wf["button"])
    return out


def element_group(c, title_id):
    """A box as a focusable button whose `data-element` names its kind and name, a dashed copy the same
    as its definition, and whose title, at `title_id`, names it for a screen reader. A screen is one too,
    though it draws only what the model says of it."""
    return ([f'<g class="em-el" data-element="{esc(c.kind + ":" + c.name)}" role="button" tabindex="0" '
             f'aria-labelledby="{title_id}">',
             f'<title id="{title_id}">{esc(title_label(c) + ": " + c.name)}</title>'] + draw_cell(c) + ["</g>"])


def title_label(c):
    """What a screen reader hears before the name, a published event's kind included since its badge is not read."""
    return EVENT_LABEL[c.look] if c.look in BADGE_LETTER else KINDS_LABEL[c.kind]


def draw_legend(y, present, has_ref, looks=None, has_before=False):
    """One swatch and label per kind present. `looks`, the looks of the events a picture draws, turns the
    Event row into one row per look, domain, integration and made up in that order, and keeps the plain
    Event row only for an event drawn without a look."""
    looks = looks or {None}
    items = []
    for k in KINDS_LABEL:
        if k not in present:
            continue
        if k == "event":
            items += [(event_class(look), EVENT_LABEL[look], look)
                      for look in ("domain", "integration", "made") if look in looks]
            if None in looks:
                items.append(("em-event", KINDS_LABEL[k], None))
        else:
            items.append((f"em-{k}", KINDS_LABEL[k], None))
    if has_ref:
        items.append(("em-key-ref em-ref", "Named here, defined in another slice", None))
    if has_before:
        items.append(("em-key-ref em-ref", "Recorded before this story", None))
    out, x = [], 12
    for cls, label, look in items:
        out.append(f'<rect class="{cls}" x="{x}" y="{y}" width="20" height="12" rx="2"/>')
        # an integration swatch's letter sits higher and its band is thinner, so 1.5px clear the band
        if look == "integration":
            out.append(f'<rect class="em-event-band" x="{x}" y="{y + 10}" width="20" height="2"/>')
        if look in BADGE_LETTER:
            base = y + (8.5 if look == "integration" else 9)
            out.append(f'<text class="em-badge-text" x="{x + 10}" y="{base}" text-anchor="middle">'
                       f'{BADGE_LETTER[look]}</text>')
        out.append(text(x + 26, y - 1, (label, "em-note", 11, 14)))
        x += 26 + math.ceil(measure(label, 11)) + 22
    return out, x


def _where(a, b):
    """The x where two clashing segments meet."""
    for seg in (a, b):
        if seg[0][0] == seg[1][0]:
            return seg[0][0]
    return max(min(a[0][0], a[1][0]), min(b[0][0], b[1][0]))


def crossings_by_slice(cols):
    """(slice name, crossings inside it, crossings where arrows pass over it) for each slice where drawn
    arrows cross, counted over the whole picture so an arrow between slices that crosses a slice it passes
    over counts in that slice. A crossing is inside the slice when both arrows belong to it, and the other
    kind when an arrow between slices is one of the two. Two arrows of one slice that leave or enter one
    box may share a line, as route allows."""
    drawn = [(k, _segs(k.points), True) for col in cols for k in col.links if k.part is None]
    drawn += [(k, _segs(k.pieces[0].points[:-1] + k.pieces[1].points[1:]), False) for col in cols for k in col.cross]
    counts = [[0, 0] for _ in cols]
    for (a, sa, ia), (b, sb, ib) in itertools.combinations(drawn, 2):
        related = ia and ib and (a.src is b.src or a.dst is b.dst)
        for x in sa:
            for y in sb:
                if _clash(x, y, not related):
                    at = _where(x, y)
                    i = max(i for i, col in enumerate(cols) if col.x <= at or i == 0)
                    counts[i][not (ia and ib)] += 1
    return [(col.name, *n) for col, n in zip(cols, counts) if any(n)]


def workshop_attributes(m, flow, workshop):
    """The attributes a workshop picture carries on its root `<svg>`, as ` name="value"` text. The sentences
    are those of the whole model, each `{board, n, text}` once in the order the slices first name it, so
    every picture of a model carries the same list, and the flow's place is its place in the YAML from 1."""
    drawn, seen = [], set()
    by_title = {entry["title"]: entry for entry in workshop.entries}
    for each in m.flows():
        for raw in each.slices:
            board, n = raw["step"]["board"], raw["step"]["n"]
            if (board, n) not in seen:
                seen.add((board, n))
                drawn.append({"board": board, "n": n, "text": model.steps_text(by_title[board], n)})
    named = {step["board"] for step in drawn}
    story = [{"board": entry["title"], "n": sentence["n"], "text": sentence["text"]}
             for entry in workshop.entries if entry["title"] in named
             for sentence in sorted(entry["sentences"], key=lambda each: each["n"])]
    index = next(i for i, each in enumerate(m.flows(), 1) if each is flow)
    values = (("data-em-flow", "" if m.implicit_flow else flow.id), ("data-em-flow-index", index),
              ("data-em-flow-count", len(m.flows())),
              ("data-em-steps", json_attribute(drawn)),
              ("data-em-story-steps", json_attribute(story)))
    return "".join(f' {name}="{esc(value)}"' for name, value in values)


def render_svg(m, flow, stories_dir, workshop=None):
    """The picture of one flow as SVG text, and a (slice name, crossings inside it, crossings where arrows
    pass over it) triple for each slice whose arrows still cross. `workshop`, a model.Steps, takes the
    sentences that head the columns from it in place of the story files and marks the root `<svg>` with
    data-em-steps, data-em-story-steps, data-em-flow, data-em-flow-index and data-em-flow-count."""
    builder = Builder(m, flow)
    lanes = m.lanes(flow)
    cols = []
    notes = dict(zip(map(id, flow.slices), head_notes(flow.slices, stories_dir, workshop)))
    for raw, then in model.pairs(flow.slices):
        cells, links = builder.build(raw, then)
        label = next((k.label for k in links if k.label), None)
        cols.append(Column([raw] + ([then] if then else []), cells, links, [notes[id(r)] for r in (raw, then) if r],
                           label))
    x = LABEL_W
    for col in cols:
        col.x = x
        x += col.width
    total_w = x
    # one corridor track per arrow between slices, top to bottom by the number of columns it spans, so a
    # shorter arrow nests inside a longer one without crossing it, then by source and target column. Of two
    # arrows between the same columns the one into the higher lane goes higher, since an automation's arrow
    # rises past the read models under it on their left
    owner = {id(c): i for i, col in enumerate(cols) for c in col.cells}
    crosses = sorted(((owner[id(k.src)], i, k) for i, col in enumerate(cols) for k in col.cross),
                     key=lambda found: (found[1] - found[0], *found[:2], found[2].dst.lane))
    corridor_h = CORRIDOR_H + LANE_DX * (len(crosses) - 1) if crosses else 0

    # headers
    head_h = 0
    for col in cols:
        inner = col.width - 2 * PADX
        # two slices on one sentence name the sentence once, under both names
        same = len(col.notes) == 2 and col.notes[0] == col.notes[1]
        lines = []
        for i, (raw, notes) in enumerate(zip(col.raws, col.notes)):
            lines += block(raw["name"], "em-head", 14, inner)
            if not (same and i == 0):
                for note in notes:
                    lines += block(note, "em-note", 11, inner)
        col.head_lines = lines
        head_h = max(head_h, sum(line[3] for line in lines))
    title_lines = block(flow.name, "em-head", 14, LABEL_W - 2 * PADX)
    head_h = max(head_h, sum(line[3] for line in title_lines)) + 2 * PADX

    # lane heights from the tallest stack in any column
    stacks = {}
    for col in cols:
        for c in col.cells:
            stacks.setdefault((c.lane, id(col)), []).append(c)
    lane_h, lane_labels = [], []
    for i, lane in enumerate(lanes):
        label = block(lane.name, "em-lane-label", 14, LABEL_W - 2 * PADX)
        lane_labels.append(label)
        tallest = 0
        for col in cols:
            group = stacks.get((i, id(col)), [])
            tallest = max(tallest, sum(c.h for c in group) + ROW_GAP * max(len(group) - 1, 0))
        lane_h.append(max(MIN_LANE, tallest + 2 * LANE_PAD, sum(line[3] for line in label) + 2 * PADX))
    # a wait label stays clear of the time band and above the corridor, so the last lane grows until the lanes
    # under the band hold it
    below = next(i for i, lane in enumerate(lanes) if lane.kind == "commands")
    need = max((sum(line[3] for line in col.label) + 8 for col in cols if col.label), default=0)
    lane_h[-1] += max(0, need - sum(lane_h[below:]))
    lane_y, y = [], head_h
    for i, h in enumerate(lane_h):
        if i == below:
            timeline_y = y
            y += TIMELINE_H
        lane_y.append(y)
        y += h
    corridor_y = y
    y += corridor_h
    lanes_bottom = y
    for track, (src, dst, k) in enumerate(crosses):
        ty = corridor_y + CORRIDOR_H // 2 + LANE_DX * track
        k.pieces = Link(k.src, None, part=ty), Link(None, k.dst, reads=k.reads, label=k.label, part=ty)
        cols[src].links.append(k.pieces[0])
        cols[dst].links.append(k.pieces[1])

    # place cells, then route the arrows, trying orders of a lane that holds read models or several events
    # of one command until one crosses no arrows or the column's search budget is spent, else keeping the
    # order with the fewest crossings
    def place(col, order):
        for i in range(len(lanes)):
            group = order.get(i) or sorted(stacks.get((i, id(col)), []), key=lambda c: c.rank)
            if not group:
                continue
            top = lane_y[i] + (lane_h[i] - sum(c.h for c in group) - ROW_GAP * (len(group) - 1)) // 2
            for c in group:
                c.x, c.y = col.x + col.pad_l + c.dx, top
                top += c.h + ROW_GAP
        return route(col)

    crossed = []
    for col in cols:
        views = sorted({c.lane for c in col.cells if c.kind == "readmodel"})
        # the events one command records happen at once, so their order down a lane is free too, and it
        # decides whether an arrow from the upper one has to cross those from the lower one on its way down.
        # Only they swap, and any other box in the lane keeps its place
        shared = sorted({c.lane for c in col.outputs if sum(o.lane == c.lane for o in col.outputs) > 1} - set(views))
        orders = [_reorders(sorted(stacks[(i, id(col))], key=lambda c: c.rank), col.outputs) for i in shared]
        views = shared + views
        orders += [itertools.permutations(sorted(stacks[(i, id(col))], key=lambda c: c.rank))
                   for i in views[len(shared):]]
        best = None
        tries = itertools.product(*(itertools.islice(each, ORDERS) for each in orders))
        for orders in itertools.islice(tries, ORDERS):
            crossings = place(col, dict(zip(views, orders)))
            if best is None or crossings < best[0]:
                best = crossings, [(c, c.x, c.y) for c in col.cells], [(k, k.points) for k in col.links]
            if not crossings or col.budget[0] <= 0:
                break
        for c, cx, cy in best[1]:
            c.x, c.y = cx, cy
        for k, points in best[2]:
            k.points = points
    crossed = crossings_by_slice(cols)

    present = {c.kind for col in cols for c in col.cells}
    refs = {(c.kind, c.name) for col in cols for c in col.cells if c.ref}
    prior = {("event", name) for name in m.before}
    looks = {c.look for col in cols for c in col.cells if c.kind == "event"}
    legend, legend_w = draw_legend(lanes_bottom + 22, present, bool(refs - prior), looks, bool(refs & prior))
    total_w = max(total_w, legend_w)
    total_h = lanes_bottom + 40

    prefix = id_prefix(m, flow)
    about = flow.description or m.description
    desc = (f"{about} " if about else "") + \
        f"Event model with {len(flow.slices)} slices in {len(lanes)} lanes: {', '.join(l.name for l in lanes)}."
    # a group, not an img, since an img's children are presentational and the stickies are buttons
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w} {total_h}" role="group" '
        f'aria-labelledby="{prefix}-title {prefix}-desc"'
        f'{workshop_attributes(m, flow, workshop) if workshop is not None else ""}>',
        f'<title id="{prefix}-title">{esc(flow.name)}</title>',
        f'<desc id="{prefix}-desc">{esc(desc)}</desc>',
        f'<defs><marker id="{prefix}-arrow" viewBox="0 0 8 8" refX="8" refY="4" markerWidth="8" markerHeight="8" '
        f'markerUnits="userSpaceOnUse" orient="auto"><path class="em-arrow" d="M0 0L8 4L0 8z"/></marker></defs>',
        f"<style>\n{css()}\n</style>",
    ]
    out.append(f'<g class="em-flow" data-name="{esc(flow.name)}">')
    out.append(f'<rect class="em-bg" x="0" y="0" width="{total_w}" height="{total_h}"/>')
    for i, lane in enumerate(lanes):
        out.append(f'<rect class="em-lane-{"a" if i % 2 == 0 else "b"}" x="0" y="{lane_y[i]}" width="{total_w}" height="{lane_h[i]}"/>')
    for col in cols:
        out.append(f'<line class="em-sep" x1="{col.x}" y1="0" x2="{col.x}" y2="{lanes_bottom}"/>')
    out.append(f'<line class="em-sep" x1="0" y1="{head_h}" x2="{total_w}" y2="{head_h}"/>')
    out += stack(PADX, PADX, title_lines)
    for col in cols:
        out += stack(col.x + PADX, PADX, col.head_lines)
    for i, label in enumerate(lane_labels):
        out += stack(PADX, lane_y[i] + (lane_h[i] - sum(line[3] for line in label)) // 2, label)
    mid = timeline_y + TIMELINE_H // 2
    out += stack(PADX, mid - LH[14] // 2, [("Time", "em-lane-label", 14, LH[14])])
    out.append(f'<line class="em-timeline" x1="{LABEL_W + PADX}" y1="{mid}" x2="{cols[-1].x + cols[-1].width - PADX}" '
               f'y2="{mid}" marker-end="url(#{prefix}-arrow)"/>')
    stickies = screens = 0
    for col in cols:
        xl = min(c.x for c in col.cells) - 8
        # an arrow between slices is drawn with the slice that reads, its label beside the rise in that slice
        drawn = [(k, k.points, False) for k in col.links if k.part is None]
        drawn += [(k, k.pieces[0].points[:-1] + k.pieces[1].points[1:], True) for k in col.cross]
        # one group per slice, so a viewer finds one per slice, and an arrow goes with the slice of the box
        # it points at, so the arrow from the button goes with the stateChange
        for part in range(len(col.raws)):
            out.append('<g class="em-slice">')
            for c in col.cells:
                if c.slice != part:
                    continue
                # screens count apart, so a sticky's title id stays what it was before screens had one
                if c.kind == "screen":
                    screens += 1
                    title_id = f"{prefix}-s{screens}-title"
                else:
                    stickies += 1
                    title_id = f"{prefix}-e{stickies}-title"
                out += element_group(c, title_id)
            for k, points, cross in drawn:
                if k.dst.slice != part:
                    continue
                d = "".join(("M" if i == 0 else "L") + f"{px} {py}" for i, (px, py) in enumerate(points))
                cls = "em-edge em-edge-reads" if k.reads else "em-edge"
                out.append(f'<path class="{cls}" fill="none" marker-end="url(#{prefix}-arrow)" d="{d}"/>')
                if k.label:
                    ys = [p[1] for p in (k.pieces[1].points if cross else points)]
                    height = sum(line[3] for line in k.label)
                    mid = (min(ys) + max(ys)) // 2
                    lo, hi = head_h + 4, corridor_y - height - 4
                    top = max(lo, min(mid - height // 2, hi))
                    band_end = timeline_y + TIMELINE_H
                    if top < band_end and top + height > timeline_y:
                        top = min((t for t in (timeline_y - height, band_end) if lo <= t <= hi),
                                  key=lambda t: abs(t - top))
                    out += stack(xl - LANE_DX * (MARGIN_LANES - 1), top, k.label, anchor="end")
            out.append("</g>")
    out += legend
    out.append("</g>")
    out.append("</svg>")
    return "\n".join(out) + "\n", crossed


# ----------------------------------------------------------------------------- the scenario grid


GRID_PAD = 18
GRID_GAP = 18
SC_NAME_W = 160  # the scenario name at the left of each row
STICKY_GAP = 8  # between two stickies stacked in one column
ROW_PAD = 10
STICKY_LINES = 8  # a sticky's most lines before it ends in +N more
INDENT = round(2 * UNIT[11])  # one nesting level of data, two spaces
DATA_MIN_W = 40  # the narrowest text width under deep nesting
COLUMNS = ("Given", "When", "Then")


def scalar(value):
    if value is True or value is False:
        return "true" if value else "false"
    if value is None:
        return "null"
    if value == {}:
        return "{}"
    if value == []:
        return "[]"
    return str(value)


def flatten(value, depth=0):
    """Data as (depth, text) lines. A map gives one `key: value` line per entry, a list one `- item`
    line per item, and a nested map or list goes one level deeper under its key. A map item's first
    entry follows its dash and the rest go under it."""
    if isinstance(value, dict) and value:
        out = []
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                out.append((depth, f"{key}:"))
                out += flatten(item, depth + 1)
            else:
                out.append((depth, f"{key}: {scalar(item)}"))
        return out
    if isinstance(value, list) and value:
        out = []
        for item in value:
            inner = flatten(item, depth + 1) if isinstance(item, (dict, list)) and item else [(depth + 1, scalar(item))]
            out.append((depth, f"- {inner[0][1]}"))
            out += inner[1:]
        return out
    return [(depth, scalar(value))]


def sticky(kind, name, data=None, event=None):
    """A grid sticky as (kind, lines, look), each line (dx, text, cls, size, lh). The name comes first,
    with an event's class under it when `event`, its definition, gives one, and each data line wraps at
    its indent. Past STICKY_LINES the lines that do not fit become one +N more line, N counting the name
    lines and data entries left out. `look` is the event's look_of, None without a definition."""
    names = event_lines(event) if event is not None else block(name, "em-name", 14, TEXT_W)
    lines = [(0, *line) for line in names[:STICKY_LINES]]
    rows = flatten(data) if data is not None else []
    left = len(names) - len(lines) + len(rows)
    for depth, words in rows if len(names) <= STICKY_LINES else ():
        dx = min(depth * INDENT, TEXT_W - DATA_MIN_W)
        part = [(dx, t, "em-note", 11, LH[11]) for t in wrap(words, 11, TEXT_W - dx)]
        if len(lines) + len(part) > STICKY_LINES:
            break
        lines += part
        left -= 1
    if left:
        lines.append((0, f"+{left} more", "em-note", 11, LH[11]))
    return kind, lines, look_of(event) if event is not None else None


def entry(value):
    """(name, data) of an event entry or a when, a name or a one-key map from the name to its data."""
    if isinstance(value, dict):
        (name, data), = value.items()
        return name, data
    return value, None


def slot_name(value):
    return value if isinstance(value, str) else value["name"]


def scenario_cells(raw, sc, events):
    """The stickies of one row in the columns Given, When and Then. Then holds the events, the error
    or the view's answer. An event takes its look from its definition in `events`, by name."""
    def event(value):
        name, data = entry(value)
        return sticky("event", name, data, events.get(name) if isinstance(name, str) else None)

    given = [event(e) for e in sc.get("given") or []]
    then = sc["then"]
    if raw["type"] == "stateView":
        return given, [], [sticky("readmodel", slot_name(raw["readmodel"]), then)]
    name, data = entry(sc["when"]) if "when" in sc else (slot_name(raw["command"]), None)
    if isinstance(then, dict):
        outcome = [sticky("error", then["error"])]
    else:
        outcome = [event(e) for e in then]
    return given, [sticky("command", name, data)], outcome


def sticky_h(lines, look=None):
    return 2 * PADY + sum(line[4] for line in lines) + (BAND if look == "integration" else 0)


def column_h(stickies):
    return sum(sticky_h(lines, look) for _, lines, look in stickies) + STICKY_GAP * max(len(stickies) - 1, 0)


def flow_events(flow):
    """The events the slices of a flow define, by name."""
    return {e["name"]: e for raw in flow.slices for e in raw.get("events") or [] if isinstance(e, dict)}


def render_scenarios_svg(flow, prefix=None, events=None):
    """The scenario grid of one flow as SVG text and its scenario count, one row per scenario under a
    heading per slice in model order. `events` are the event definitions by name, the model's from
    main, else the ones the flow defines. An event found there is drawn as the event model picture
    draws it, and one not found keeps the plain event look."""
    events = flow_events(flow) if events is None else events
    col_x = [GRID_PAD + SC_NAME_W + GRID_GAP + i * (W + GRID_GAP) for i in range(len(COLUMNS))]
    grid_w = col_x[-1] + W + GRID_PAD
    title_lines = block(flow.name, "em-head", 14, SC_NAME_W)
    head_h = sum(line[3] for line in title_lines) + 2 * PADX
    # the stickies first, so the bands and lines span the legend when it is wider than the grid
    rows = [(raw, [(sc, scenario_cells(raw, sc, events)) for sc in raw.get("scenarios") or []])
            for raw in flow.slices]
    drawn = [st for _, scs in rows for _, columns in scs for stickies in columns for st in stickies]
    present = {kind for kind, _, _ in drawn}
    looks = {look for kind, _, look in drawn if kind == "event"}
    total_w = max(grid_w, draw_legend(0, present, False, looks)[1])

    body, y, count = [], head_h, 0
    for raw, scenarios in rows:
        count += len(scenarios)
        heading = block(raw["name"], "em-head", 14, grid_w - 2 * GRID_PAD)
        band = sum(line[3] for line in heading) + 2 * PADY
        group = [f'<g class="em-slice-scenarios" data-slice="{esc(raw["name"])}">',
                 f'<rect class="em-lane-b" x="0" y="{y}" width="{total_w}" height="{band}"/>']
        group += stack(GRID_PAD, y + PADY, heading)
        y += band
        if not scenarios:
            group += stack(GRID_PAD, y + ROW_PAD, [("No scenarios", "em-note", 11, LH[11])])
            y += LH[11] + 2 * ROW_PAD
        for sc, columns in scenarios:
            names = block(sc["name"], "em-name", 14, SC_NAME_W)
            row_h = max([sum(line[3] for line in names)] + [column_h(c) for c in columns]) + 2 * ROW_PAD
            row = ['<g class="em-scenario">']
            row += stack(GRID_PAD, y + ROW_PAD, names)
            for x, stickies in zip(col_x, columns):
                top = y + ROW_PAD
                for kind, lines, look in stickies:
                    h = sticky_h(lines, look)
                    if kind == "event":
                        row.append(f'<rect class="{event_class(look)}" x="{x}" y="{top}" width="{W}" '
                                   f'height="{h}" rx="4"/>')
                        row += event_marks(x, top, W, h, look)
                    else:
                        row.append(f'<rect class="em-{kind}" x="{x}" y="{top}" width="{W}" height="{h}" rx="4"/>')
                    line_top = top + PADY
                    for dx, *line in lines:
                        row.append(text(x + PADX + dx, line_top, tuple(line)))
                        line_top += line[3]
                    top += h + STICKY_GAP
            row.append("</g>")
            group += row
            y += row_h
            group.append(f'<line class="em-sep" x1="0" y1="{y}" x2="{total_w}" y2="{y}"/>')
        group.append("</g>")
        body += group
    legend, _ = draw_legend(y + 22, present, False, looks)
    total_h = y + (40 if present else 12)

    prefix = (prefix or flow.id) + "-scenarios"
    desc = f"Scenarios of the event model {flow.name}, {count} in {len(flow.slices)} slices, " \
        "each with the events given, the command and what it ends with."
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w} {total_h}" role="img" '
        f'aria-labelledby="{prefix}-title {prefix}-desc">',
        f'<title id="{prefix}-title">{esc(flow.name)}</title>',
        f'<desc id="{prefix}-desc">{esc(desc)}</desc>',
        f"<style>\n{css()}\n</style>",
        f'<g class="em-scenarios" data-name="{esc(flow.name)}">',
        f'<rect class="em-bg" x="0" y="0" width="{total_w}" height="{total_h}"/>',
    ]
    out += stack(GRID_PAD, PADX, title_lines)
    for x, label in zip(col_x, COLUMNS):
        out += stack(x, PADX, [(label, "em-lane-label", 14, LH[14])])
    out.append(f'<line class="em-sep" x1="0" y1="{head_h}" x2="{total_w}" y2="{head_h}"/>')
    out += body
    out += legend
    out.append("</g>")
    out.append("</svg>")
    return "\n".join(out) + "\n", count


# ----------------------------------------------------------------------------- command line


def default_out(path):
    name = path.name
    for suffix in (".eventmodel.yml", ".eventmodel.yaml"):
        if name.endswith(suffix):
            return path.with_name(name[: -len(suffix)] + ".eventmodel.svg")
    return path.with_name(path.stem + ".eventmodel.svg")


def id_prefix(m, flow):
    """What a flow's ids start with, the title's id and then the flow's, or the title's alone for a `slices` model."""
    title = model.ident(m.title)
    return title if m.implicit_flow else f"{title}-{flow.id}"


def flow_out(out, m, flow):
    """A flow's model picture, OUT with .<flow id> before its .svg, or after OUT when it has none. A `slices`
    model's one flow keeps OUT."""
    if m.implicit_flow:
        return out
    name = out.name
    return out.with_name(f"{name[: -len('.svg')] if name.endswith('.svg') else name}.{flow.id}.svg")


def scenarios_out(out):
    """The scenario grid's path, OUT with .scenarios before its .svg, or after OUT when it has none."""
    name = out.name
    return out.with_name((name[: -len(".svg")] if name.endswith(".svg") else name) + ".scenarios.svg")


def stage(out, data):
    """Write beside OUT and return that file, so a link or a half-written file never stands in for OUT."""
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = Parser(prog="render.py", description=__doc__.strip(), epilog=EPILOG,
                    formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model", metavar="MODEL", help="the .eventmodel.yml file to draw")
    parser.add_argument("--stories", metavar="DIR", help="directory holding the linked *.story.json files")
    add_steps_argument(parser)
    parser.add_argument("-o", "--out", metavar="OUT", help="where to write the SVG, default beside MODEL")
    args = parser.parse_args(argv)
    model.ensure_yaml(__file__, argv)

    path = Path(args.model)
    stories = Path(args.stories) if args.stories else None
    try:
        workshop = steps_from(parser, args)
        data, findings = model.check(path, stories, workshop)
    except model.Unreadable as error:
        print(error, file=sys.stderr)
        return 2
    if findings:
        for finding in findings:
            print(finding.format(args.model))
        return 1
    parsed = model.Model(data)
    out = Path(args.out) if args.out else default_out(path)
    pictures, wrote, crossed = [], [], []
    for flow in parsed.flows():
        svg, crossings = render_svg(parsed, flow, stories if stories is not None else path.parent, workshop)
        grid, count = render_scenarios_svg(flow, id_prefix(parsed, flow), parsed.elements["event"])
        drawn = flow_out(out, parsed, flow)
        pictures += [(drawn, svg), (scenarios_out(drawn), grid)]
        wrote += [f"wrote: {drawn}: {len(flow.slices)} slices, {len(parsed.lanes(flow))} lanes",
                  f"wrote: {scenarios_out(drawn)}: {count} scenarios"]
        crossed += crossings
    for target, _ in pictures:
        try:
            same = target.samefile(path)
        except OSError:
            same = False
        if same:
            print(f"{target}: refusing to overwrite the model with its picture", file=sys.stderr)
            return 1
        try:
            linked = target.is_symlink()
        except OSError:
            linked = False
        if linked:
            print(f"{target}: cannot write: refusing to write through a symbolic link", file=sys.stderr)
            return 2
        try:
            found = os.lstat(target)
        except OSError:
            found = None
        if found is not None and not stat.S_ISREG(found.st_mode):
            print(f"{target}: cannot write: refusing to overwrite what is not a regular file", file=sys.stderr)
            return 2
    staged = []
    try:
        for target, data in pictures:
            staged.append((stage(target, data.encode("utf-8")), target))
        for tmp, target in staged:
            os.replace(tmp, target)
    except OSError as error:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        print(f"{target}: cannot write: {error.strerror or error}", file=sys.stderr)
        return 2
    print("\n".join(wrote))
    for name, inside, over in crossed:
        parts = []
        if inside:
            parts.append(f"{inside} arrow crossing{'' if inside == 1 else 's'} inside it")
        if over:
            parts.append(f"{over} where arrows pass over it" if inside else
                         f"{over} arrow crossing{'' if over == 1 else 's'} where arrows pass over it")
        print(f"warning: slice {name!r}: {', '.join(parts)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
