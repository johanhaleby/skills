#!/usr/bin/env python3
"""Tests for the event-model renderer, driven through the real render.py command line.

Each case writes or copies a model, runs render.py as a child process and parses the SVG it wrote
with ElementTree. Findings come from validate.py's own code, so a refusal is compared with the
lines validate.py prints for the same file. The pure helpers wrap and esc are imported for a few
direct checks. The no-PyYAML paths run a child interpreter started with -S or /usr/bin/python3.

Run it with an interpreter that has PyYAML:
    python3 skills/event-model/scripts/test_render.py -v
"""
import contextlib
import functools
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
from collections import Counter, namedtuple
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import model  # noqa: E402
import render  # noqa: E402

FIXTURES = HERE / "fixtures"
STORIES = FIXTURES / "stories"
RENDER = HERE / "render.py"
VALIDATE = HERE / "validate.py"
REPO = HERE.parents[2]
EXAMPLE = HERE.parent / "examples" / "order-coffee.eventmodel.yml"
COMMITTED = HERE.parent / "examples" / "order-coffee.eventmodel.svg"
COMMITTED_SCENARIOS = HERE.parent / "examples" / "order-coffee.eventmodel.scenarios.svg"
SVG_NS = "http://www.w3.org/2000/svg"
EXAMPLE_STORIES = HERE.parent / "examples"
COFFEE_STORY = EXAMPLE_STORIES / "coffee-order.story.json"
TILL_STORY = STORIES / "implicit" / "count-the-till.story.json"
DISPATCH_STORY = STORIES / "repeated-n" / "dispatch.story.json"
SYSTEM_PYTHON = Path("/usr/bin/python3")
UNSUPPORTED_LINE = ("UNSUPPORTED: event-model reads YAML through PyYAML and no interpreter here has it. "
                    "Set EVENT_MODEL_PYTHON to one that can import yaml.")

KIND_CLASSES = ("em-screen", "em-command", "em-event", "em-readmodel", "em-automation")
KEY_REF = "em-key-ref"
SLICE_GROUP = "em-slice"
STICKY_GROUP = "em-el"
# what a published event draws beside its rect, the badge and the integration event's band
EVENT_MARKS = ("em-badge", "em-event-band")
# classes that group elements and carry no paint, so the stylesheet has no rule for them
FLOW_GROUP = "em-flow"
SCENARIOS_GROUP = "em-scenarios"
SLICE_SCENARIOS_GROUP = "em-slice-scenarios"
SCENARIO_ROW = "em-scenario"
STRUCTURAL = {SLICE_GROUP, STICKY_GROUP, FLOW_GROUP, SCENARIOS_GROUP, SLICE_SCENARIOS_GROUP, SCENARIO_ROW}
COLOUR_PROPS = ("fill", "stroke", "color")
# one 14px line is 18px tall and one 11px line is 14px tall
LINE_HEIGHT = {"em-name": 18, "em-head": 18, "em-lane-label": 18, "em-wf-btn": 18, "em-wf-heading": 18,
               "em-sub": 14, "em-note": 14, "em-wf-label": 14, "em-wf-text": 14, "em-wf-url": 14}
# the classes a box name is drawn in, a screen drawn as a page puts it in its heading
NAME_CLASSES = ("em-name", "em-wf-heading")


def fixture(name):
    return FIXTURES / f"{name}.eventmodel.yml"


def flow_args(data, index=0):
    """The model of data and one of its flows, the first unless told, the two a picture is drawn from."""
    m = model.Model(data)
    return m, m.flows()[index]


def one_flow_each(data):
    """The model of a `slices` model with every slice cut loose in a flow of its own, so each slice draws
    what it names as another flow's element, a dashed copy, and no arrow runs between slices."""
    split = {key: value for key, value in data.items() if key != "slices"}
    split["flows"] = [{"name": f"Flow {i}", "slices": [raw]} for i, raw in enumerate(data["slices"], 1)]
    return split


COUNTER = fixture("ten-slices-six-lanes")
FLOWS = fixture("flows-two")
REMINDER = fixture("flow-automation-wait")
CHANGE = fixture("refund-change-story")
REFUND = fixture("workshop-refund")
REFUND_STEPS = FIXTURES / "workshop-refund.steps.json"
Subject = namedtuple("Subject", "path args")
SUBJECTS = {"example": Subject(EXAMPLE, ("--stories", EXAMPLE_STORIES)),
            "counter": Subject(COUNTER, ()),
            "reminder": Subject(REMINDER, ()),
            "change": Subject(CHANGE, ())}


def warnings(*lines):
    """The stderr a render of a model leaves, one warning line for each (slice, what is left) pair."""
    return "".join(f"warning: slice '{name}': {left}\n" for name, left in lines)


# the crossings these two models still draw: their arrows between slices pass over slices that other arrows run in
CROWDED_STDERR = {
    "counter": warnings(("Amount due on the terminal / Pay by card", "2 arrow crossings where arrows pass over it"),
                        ("Refund a cancelled order", "1 arrow crossing where arrows pass over it")),
    "change": warnings(("Pay by card", "1 arrow crossing where arrows pass over it"),
                       ("Cancel an order", "1 arrow crossing where arrows pass over it"),
                       ("Unpaid orders on the till", "1 arrow crossing where arrows pass over it"))}
STDERR = {"example": "", "reminder": "", **CROWDED_STDERR}


def child_env(isolated=False, **extra):
    """The environment of a child run. isolated drops PYTHONPATH so -S really hides PyYAML."""
    env = dict(os.environ)
    env.pop(model.RELAUNCH_GUARD, None)
    if isolated:
        env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["EVENT_MODEL_PYTHON"] = sys.executable
    env.update(extra)
    return env


class Run:
    def __init__(self, done):
        self.returncode = done.returncode
        self.stdout = done.stdout
        self.stderr = done.stderr
        self.lines = done.stdout.splitlines()


def run_script(script, *args, python=None, flags=(), env=None):
    done = subprocess.run([str(python or sys.executable), *flags, str(script), *map(str, args)],
                          capture_output=True, text=True, env=env or child_env(), timeout=60)
    return Run(done)


WITHOUT_R15 = HERE / "fixtures" / "without-r15.py"


def run_render(*args, **kw):
    """render.py with R15 off, since a layout test draws a box or an arrow and not a whole sign-in. Use
    run_real_render for a test of the command line itself."""
    return run_script(WITHOUT_R15, "render.py", *args, **kw)


def run_validate_layout(*args, **kw):
    """The check a layout test makes that its model is valid, with R15 off for the same reason."""
    return run_script(WITHOUT_R15, "validate.py", *args, **kw)


def run_real_render(*args, **kw):
    return run_script(RENDER, *args, **kw)


def run_validate(*args, **kw):
    return run_script(VALIDATE, *args, **kw)


def squeeze(text):
    """Text without any whitespace, the form that survives wrapping even inside a broken word."""
    return re.sub(r"\s+", "", text)


def norm(text):
    return " ".join(text.split())


# ----------------------------------------------------------------------------- reading the SVG


def local(tag):
    return tag.rsplit("}", 1)[-1]


class Box:
    def __init__(self, el, index):
        self.el, self.index = el, index
        self.classes = el.get("class", "").split()
        self.x, self.y = float(el.get("x")), float(el.get("y"))
        self.w, self.h = float(el.get("width")), float(el.get("height"))
        self.kind = next((c[3:] for c in self.classes if c in KIND_CLASSES), None)
        self.ref = "em-ref" in self.classes

    def holds(self, x, y):
        return self.x <= x <= self.x + self.w and self.y <= y <= self.y + self.h

    def on_border(self, point):
        x, y = point
        strictly = self.x < x < self.x + self.w and self.y < y < self.y + self.h
        return self.holds(x, y) and not strictly


class Txt:
    def __init__(self, el, index):
        self.el, self.index = el, index
        self.classes = el.get("class", "").split()
        self.x, self.y = float(el.get("x")), float(el.get("y"))
        self.anchor = el.get("text-anchor")
        self.s = el.text or ""


class Svg:
    """The picture as a reader sees it, indexed by class. Every drawn element is a child of the root
    g.em-flow or of an em-slice group in it, and kids lists them all in document order with the
    groups flattened, after the title, desc, defs and style the svg holds directly."""

    def __init__(self, text):
        self.text = text
        self.root = ET.fromstring(text)
        self.flow = next((el for el in self.root if local(el.tag) == "g" and el.get("class") == FLOW_GROUP), None)
        top = [el for el in self.root if el is not self.flow] + (list(self.flow) if self.flow is not None else [])
        self.kids, self.slice_index, self.slice_els, self.wrappers = [], [], [], []
        for el in top:
            if local(el.tag) == "g" and el.get("class") == SLICE_GROUP:
                drawn, wrappers = self.unwrapped(el)
                self.kids += drawn
                self.wrappers += wrappers
                self.slice_index += [len(self.slice_els)] * len(drawn)
                self.slice_els.append(el)
            else:
                self.kids.append(el)
                self.wrappers.append(None)
                self.slice_index.append(None)
        self.rects = [Box(e, i) for i, e in enumerate(self.kids) if local(e.tag) == "rect"]
        self.texts = [Txt(e, i) for i, e in enumerate(self.kids) if local(e.tag) == "text"]
        self.edges = [e for e in self.kids if local(e.tag) == "path" and "em-edge" in e.get("class", "").split()]
        self.gears = [e for e in self.kids if local(e.tag) == "path" and e.get("class") == "em-gear"]
        self.timelines = [e for e in self.kids if local(e.tag) == "line" and e.get("class") == "em-timeline"]
        lines = [e for e in self.kids if local(e.tag) == "line" and e.get("class") == "em-sep"]
        self.seps = sorted(float(e.get("x1")) for e in lines if e.get("x1") == e.get("x2"))
        self.rules = [float(e.get("y1")) for e in lines if e.get("y1") == e.get("y2")]
        self.buttons = [r for r in self.rects if "em-wf-button" in r.classes]
        self.bands = [r for r in self.rects if r.classes[:1] in (["em-lane-a"], ["em-lane-b"])]
        self.bottom = max(b.y + b.h for b in self.bands)
        self.cells = [r for r in self.rects if r.kind and r.y < self.bottom]
        self.legend = [r for r in self.rects if (r.kind or KEY_REF in r.classes) and r.y >= self.bottom]
        self.view = [float(v) for v in self.root.get("viewBox").split()]

    @staticmethod
    def unwrapped(slice_el):
        """The shapes a slice draws with each g.em-el sticky wrapper replaced by the shapes inside it, its
        title left out, and per shape the wrapper it sat in, else None."""
        drawn, wrappers = [], []
        for el in slice_el:
            if local(el.tag) == "g" and el.get("class") == STICKY_GROUP:
                inner = [k for k in el if local(k.tag) != "title"]
                drawn += inner
                wrappers += [el] * len(inner)
            else:
                drawn.append(el)
                wrappers.append(None)
        return drawn, wrappers

    def stickies(self):
        """The g.em-el wrappers in file order, each once."""
        return [el for el in (e for s in self.slice_els for e in s)
                if local(el.tag) == "g" and el.get("class") == STICKY_GROUP]

    def slice_of(self, item):
        """The position in file order of the em-slice group a box, text or kid index belongs to, else None."""
        return self.slice_index[item if isinstance(item, int) else item.index]

    def column_of(self, x):
        return max((i for i, s in enumerate(self.seps) if s <= x), default=-1)

    def column_bounds(self, i):
        right = self.seps[i + 1] if i + 1 < len(self.seps) else self.view[2]
        return self.seps[i], right

    def lane_labels(self):
        """One text per lane band, the label lines joined, top to bottom."""
        return [norm(" ".join(t.s for t in self.texts
                              if "em-lane-label" in t.classes and band.y <= t.y < band.y + band.h))
                for band in self.bands]

    def group(self, cell):
        """The texts drawn for one cell, the ones that follow its rect and the nested wireframe shapes."""
        out = []
        for j in range(cell.index + 1, len(self.kids)):
            el = self.kids[j]
            tag, cls = local(el.tag), el.get("class", "")
            if tag == "text":
                out.append(next(t for t in self.texts if t.index == j))
            elif cls in EVENT_MARKS:
                continue
            elif not (tag in ("rect", "circle", "line") and cls.startswith("em-wf-")):
                break
        return out

    def name_of(self, cell):
        return norm(" ".join(t.s for t in self.group(cell) if set(t.classes) & set(NAME_CLASSES)))

    def header_texts(self):
        head = self.rules[0]
        return [t for t in self.texts if t.y < head]

    def column_heads(self):
        """Per column the slice name lines joined."""
        out = [[] for _ in self.seps]
        for t in self.header_texts():
            if "em-head" in t.classes and t.x >= self.seps[0]:
                out[self.column_of(t.x)].append(t.s)
        return [norm(" ".join(lines)) for lines in out]

    def column_notes(self):
        """Per column the note lines under the slice name, joined."""
        out = [[] for _ in self.seps]
        for t in self.header_texts():
            if "em-note" in t.classes:
                out[self.column_of(t.x)].append(t.s)
        return [norm(" ".join(lines)) for lines in out]

    def title_text(self):
        return norm(" ".join(t.s for t in self.header_texts() if "em-head" in t.classes and t.x < self.seps[0]))

    def wait_labels(self):
        """Per column the wait label lines joined, for the columns that have one."""
        out = {}
        for t in self.texts:
            if "em-note" in t.classes and t.anchor == "end":
                out.setdefault(self.column_of(t.x), []).append(t.s)
        return {i: norm(" ".join(lines)) for i, lines in out.items()}

    def ids(self):
        return [e.get("id") for e in self.root.iter() if e.get("id") is not None]

    def style(self):
        return next(e.text for e in self.kids if local(e.tag) == "style")


def polyline(case, d):
    """The points of an edge path, which holds only M and L with axis-aligned steps."""
    steps = re.findall(r"([ML])(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)", d)
    case.assertEqual(d, "".join(f"{c}{x} {y}" for c, x, y in steps), f"{d} holds more than M and L")
    case.assertEqual("M", steps[0][0])
    case.assertEqual({"L"}, {c for c, _, _ in steps[1:]})
    points = [(float(x), float(y)) for _, x, y in steps]
    for a, b in zip(points, points[1:]):
        case.assertTrue(a[0] == b[0] or a[1] == b[1], f"{d} has a diagonal step")
    return points


def segments(points):
    return list(zip(points, points[1:]))


def enters(seg, cell):
    """True when the segment runs through the inside of the cell and not merely along or onto its border."""
    (x1, y1), (x2, y2) = seg
    return (max(x1, x2) > cell.x and min(x1, x2) < cell.x + cell.w
            and max(y1, y2) > cell.y and min(y1, y2) < cell.y + cell.h)


def crosses(a, b):
    """True when a vertical and a horizontal segment meet at a point inside both."""
    a_vertical, b_vertical = a[0][0] == a[1][0], b[0][0] == b[1][0]
    if a_vertical == b_vertical:
        return False
    v, h = (a, b) if a_vertical else (b, a)
    vy1, vy2 = sorted((v[0][1], v[1][1]))
    hx1, hx2 = sorted((h[0][0], h[1][0]))
    return hx1 < v[0][0] < hx2 and vy1 < h[0][1] < vy2


def shares_a_line(a, b):
    """True when two segments run along one vertical or horizontal line and overlap by more than a point."""
    a_vertical, b_vertical = a[0][0] == a[1][0], b[0][0] == b[1][0]
    if a_vertical != b_vertical:
        return False
    fixed, run = (0, 1) if a_vertical else (1, 0)
    if a[0][fixed] != b[0][fixed]:
        return False
    a_lo, a_hi = sorted((a[0][run], a[1][run]))
    b_lo, b_hi = sorted((b[0][run], b[1][run]))
    return min(a_hi, b_hi) > max(a_lo, b_lo)


# ----------------------------------------------------------------------------- reading the stylesheet


def split_blocks(text):
    """The top-level `head{body}` pairs, a body keeping its own nested braces."""
    out, depth, head, body = [], 0, "", ""
    for ch in text:
        if ch == "{":
            depth += 1
            if depth == 1:
                continue
        elif ch == "}":
            depth -= 1
            if depth == 0:
                out.append((head.strip(), body))
                head, body = "", ""
                continue
        if depth == 0:
            head += ch
        else:
            body += ch
    assert depth == 0, "unbalanced braces in the stylesheet"
    return out


def declarations(body):
    pairs = [part.partition(":")[::2] for part in body.split(";") if part.strip()]
    return {prop.strip(): value.strip() for prop, value in pairs}


class Css:
    """The stylesheet in the three states it carries, base rules, the media half and the toggled half."""

    def __init__(self, text):
        self.base, self.media, self.toggled, self.queries = [], [], [], []
        for head, body in split_blocks(text):
            if head.startswith("@media"):
                self.queries.append(head)
                self.media += [(h, declarations(b)) for h, b in split_blocks(body)]
            elif head.startswith(':root[data-theme="dark"]'):
                self.toggled.append((head, declarations(body)))
            else:
                self.base.append((head, declarations(body)))

    @staticmethod
    def classes_of(selector):
        return re.findall(r"\.([A-Za-z0-9_-]+)", selector)

    def base_by_class(self):
        return {c: decls for sel, decls in self.base for c in self.classes_of(sel)}

    def half(self, rules):
        return {self.classes_of(sel)[-1]: decls for sel, decls in rules}


# ----------------------------------------------------------------------------- what a model must draw


def expected_lanes(data):
    """Screen `to` values in definition order, Automations when any, Commands and views, then streams."""
    actors, streams = {}, dict.fromkeys(e["stream"] for e in data.get("before", []))
    for s in data["slices"]:
        if isinstance(s.get("screen"), dict):
            actors.setdefault(s["screen"]["to"], None)
        for event in s.get("events", []):
            if isinstance(event, dict):
                streams.setdefault(event["stream"], None)
    lanes = list(actors)
    if any(s["type"] == "automation" for s in data["slices"]):
        lanes.append("Automations")
    lanes.append("Commands and views")
    return lanes + list(streams)


def definitions(data):
    """Per kind the dicts the slices define, by name."""
    defs = {kind: {} for kind in ("screen", "command", "event", "readmodel", "automation")}
    for s in data["slices"]:
        for kind in ("screen", "command", "readmodel", "automation"):
            if isinstance(s.get(kind), dict):
                defs[kind][s[kind]["name"]] = s[kind]
        for event in s.get("events", []):
            if isinstance(event, dict):
                defs["event"][event["name"]] = event
    return defs


def resolve(defs, kind, value):
    return value if isinstance(value, dict) else defs[kind][value]


def name_of_slot(value):
    return value["name"] if isinstance(value, dict) else value


def screen_name(s):
    return name_of_slot(s["screen"])


def shares_a_column(data):
    """Per slice of a `slices` model whether it is a stateChange drawn in the column of the stateView right
    before it, the two naming the same screen."""
    slices = data["slices"]
    return [i > 0 and s["type"] == "stateChange" and slices[i - 1]["type"] == "stateView"
            and screen_name(slices[i - 1]) == screen_name(s) for i, s in enumerate(slices)]


def not_yet_recorded(data):
    """Per slice of a `slices` model the events neither it nor an earlier slice records, whether by definition or by
    reference, but a later slice does. A view of the slice draws no arrow and no copy for them, an event its own
    slice records is drawn."""
    names = [{e if isinstance(e, str) else e["name"] for e in s.get("events", [])} for s in data["slices"]]
    return [set().union(*names) - set().union(*names[:i + 1]) for i in range(len(names))]


def defined_before(data):
    """Per slice of a `slices` model the (kind, name) pairs of the events and read models an earlier slice
    defines, the ones a later slice reaches by an arrow from the box that defines them."""
    seen, out = set(), []
    for s in data["slices"]:
        out.append(frozenset(seen))
        if isinstance(s.get("readmodel"), dict):
            seen.add(("readmodel", s["readmodel"]["name"]))
        seen.update(("event", e["name"]) for e in s.get("events", []) if isinstance(e, dict))
    return out


def input_names(defs, s, before=frozenset(), later=frozenset()):
    """The input events of a slice drawn as dashed copies, each name once in first-mention order, the on of the
    slot read model. The automation's own on adds none, an event reaches an automation only through its read model.
    An event an earlier slice defines is reached by an arrow, so it is no copy, neither is one a later slice
    records, since a view shows the state at its point in time, nor one the slice itself records, which its read
    model is built on without a box or an arrow of its own."""
    names = []
    own = {e if isinstance(e, str) else e["name"] for e in s.get("events", [])}
    shown = s["type"] == "stateView" or ("readmodel", name_of_slot(s.get("readmodel"))) not in before
    if s["type"] != "stateChange" and "readmodel" in s and shown:
        names += [n for n in resolve(defs, "readmodel", s["readmodel"])["on"] if n not in later and n not in own]
    return [n for n in dict.fromkeys(names) if ("event", n) not in before]


def expected_cells(data):
    """Per slice the boxes drawn as (kind, name, is a reference). A string in a slot is a reference. An event or
    read model an earlier slice defines is no box of the slice, an arrow from the earlier box reaches it. A
    stateChange that shares the column of the view before it draws no screen, the view's page is the one it uses."""
    defs, earlier, shared, later = definitions(data), defined_before(data), shares_a_column(data), not_yet_recorded(data)

    def slot(kind, value):
        return (kind, name_of_slot(value), isinstance(value, str))

    out = []
    for s, before, shares, not_yet in zip(data["slices"], earlier, shared, later):
        cells = [("event", name, True) for name in input_names(defs, s, before, not_yet)]
        if s["type"] == "stateChange":
            cells += [] if shares else [slot("screen", s["screen"])]
            cells += [slot("command", s["command"])]
            cells += [slot("event", e) for e in s["events"]]
        elif s["type"] == "stateView":
            cells += [slot("readmodel", s["readmodel"]), slot("screen", s["screen"])]
        else:
            cells.append(slot("automation", s["automation"]))
            if "readmodel" in s and ("readmodel", name_of_slot(s["readmodel"])) not in before:
                cells.append(slot("readmodel", s["readmodel"]))
            cells.append(slot("command", s["command"]))
            cells += [slot("event", e) for e in s["events"]]
        out.append(Counter(cells))
    return out


def expected_columns(data):
    """The boxes of expected_cells per column, a stateChange's with those of the view whose column it shares."""
    out = []
    for cells, shares in zip(expected_cells(data), shares_a_column(data)):
        if shares:
            out[-1] = out[-1] + cells
        else:
            out.append(cells)
    return out


def column_indexes(data):
    """Per slice of a `slices` model the index of the column it is drawn in."""
    out = []
    for shares in shares_a_column(data):
        out.append(out[-1] if shares else len(set(out)))
    return out


def column_names(data):
    """The slice names that head each column, the names of two slices that share one column joined."""
    out = []
    for s, shares in zip(data["slices"], shares_a_column(data)):
        if shares:
            out[-1] = f"{out[-1]} {s['name']}"
        else:
            out.append(s["name"])
    return out


def story_sentences(story_path, n):
    """The `from verb object prep to` text of each sentence numbered n, as the header composes it."""
    spec = json.loads(Path(story_path).read_text(encoding="utf-8"))
    found = []
    for position, s in enumerate(spec["sentences"], 1):
        if s.get("n", position) == n:
            obj = s.get("object")
            obj = obj.get("name") if isinstance(obj, dict) else obj
            found.append(" ".join(str(p) for p in (s.get("from"), s.get("verb"), obj, s.get("prep"), s.get("to")) if p))
    return found


# ----------------------------------------------------------------------------- drawing once


def run_failed(run):
    return run.returncode != 0


class Drawn:
    def __init__(self, subject):
        self.subject = subject
        self.data = model.load(subject.path)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.svg"
            self.run = run_render(subject.path, *subject.args, "-o", out)
            self.bytes = out.read_bytes() if out.exists() else b""
            grid = Path(tmp) / "out.scenarios.svg"
            self.grid_bytes = grid.read_bytes() if grid.exists() else b""
        if run_failed(self.run):
            raise AssertionError(f"render.py exited {self.run.returncode}: {self.run.stdout}{self.run.stderr}")
        self.text = self.bytes.decode("utf-8")
        self.svg = Svg(self.text)


@functools.lru_cache(maxsize=None)
def drawn(key):
    return Drawn(SUBJECTS[key])


@functools.lru_cache(maxsize=None)
def drawn_classes():
    """The one slice that defines a domain event, an integration event and an event named only in the model."""
    return Drawn(Subject(fixture("event-classes"), ()))


class RenderCase(unittest.TestCase):
    """Base for tests that write temporary files and run the command line."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write(self, name, text):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_model(self, data, name="model.eventmodel.yml"):
        """A model dict as JSON text, which is YAML, so the real loader reads it."""
        return self.write(name, json.dumps(data, indent=1, ensure_ascii=True))

    def draw(self, data, *extra, name="model.eventmodel.yml"):
        """Write a model dict, render it with -o and return the parsed picture."""
        path = self.write_model(data, name)
        out = self.tmp / "drawn.svg"
        run = run_render(path, *extra, "-o", out)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        return Svg(out.read_text(encoding="utf-8"))

    def draw_flow(self, data, index=-1, *extra):
        """Write a model with flows, render it with -o and return the picture of one of its flows, the last
        unless told. The run is kept as self.run."""
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"
        self.run = run_render(path, *extra, "-o", out)
        self.assertEqual(0, self.run.returncode, self.run.stdout + self.run.stderr)
        flow = model.Model(data).flows()[index]
        return Svg((self.tmp / f"drawn.{flow.id}.svg").read_text(encoding="utf-8"))

    def listing(self, directory=None):
        return sorted(p.name for p in (directory or self.tmp).iterdir())


def stateChange(name, command="Do it", event="Done", stream="Log", screen=None, **extra):
    return {"name": name, "type": "stateChange",
            "screen": screen or {"name": f"{name} screen", "to": "Staff"},
            "command": command if isinstance(command, dict) else {"name": command},
            "events": [{"name": event, "stream": stream}], **extra}


# ----------------------------------------------------------------------------- lanes


class LanesTest(RenderCase):
    def test_lane_labels_follow_the_model_for_each_subject(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                self.assertEqual(0, result.run.returncode, result.run.stdout + result.run.stderr)
                self.assertEqual(expected_lanes(result.data), result.svg.lane_labels())

    def test_a_valid_model_draws_with_exit_0_a_success_line_per_picture_and_only_its_crossing_warnings_on_stderr(self):
        for key in SUBJECTS:
            with self.subTest(key):
                run = drawn(key).run
                self.assertEqual((0, STDERR[key]), (run.returncode, run.stderr))
                self.assertEqual(2, len(run.lines))
                self.assertRegex(run.lines[0], r"^wrote: .*/out\.svg: \d+ slices, \d+ lanes$")
                self.assertRegex(run.lines[1], r"^wrote: .*/out\.scenarios\.svg: \d+ scenarios$")

    def test_the_ten_slice_fixture_has_six_lanes_in_the_documented_order(self):
        self.assertEqual(["Barista", "Customer", "Automations", "Commands and views", "Orders", "Payments"],
                         drawn("counter").svg.lane_labels())

    def test_lanes_follow_definition_order_and_not_alphabetical_order(self):
        data = {"eventmodel": 1, "title": "Order of lanes", "slices": [
            stateChange("Open", command="Open it", event="Opened", stream="Zebra",
                        screen={"name": "Open screen", "to": "Zed"}),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Opened list", "on": ["Opened"]},
             "screen": {"name": "List screen", "to": "Amy"}},
            {"name": "React", "type": "automation", "automation": {"name": "Reactor", "on": ["Opened"]},
             "command": {"name": "Close it"}, "events": [{"name": "Closed", "stream": "Apple"}]},
        ]}

        svg = self.draw(data)

        self.assertEqual(["Zed", "Amy", "Automations", "Commands and views", "Zebra", "Apple"], svg.lane_labels())

    def test_a_model_without_an_automation_slice_has_no_automations_lane(self):
        data = {"eventmodel": 1, "title": "Quiet", "slices": [stateChange("Open")]}

        svg = self.draw(data)

        self.assertEqual(["Staff", "Commands and views", "Log"], svg.lane_labels())

    def test_lane_bands_are_stacked_from_the_header_rule_and_alternate(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                bands = svg.bands
                with self.subTest("one band per lane"):
                    self.assertEqual(len(expected_lanes(drawn(key).data)), len(bands))
                with self.subTest("the first band starts at the header rule"):
                    self.assertEqual(svg.rules[0], bands[0].y)
                with self.subTest("each band starts where the one above ends, the time band between"):
                    below = expected_lanes(drawn(key).data).index("Commands and views")
                    for i, (upper, lower) in enumerate(zip(bands, bands[1:]), start=1):
                        band = render.TIMELINE_H if i == below else 0
                        self.assertEqual(upper.y + upper.h + band, lower.y)
                with self.subTest("bands alternate a and b from a"):
                    self.assertEqual([("em-lane-a", "em-lane-b")[i % 2] for i in range(len(bands))],
                                     [b.classes[0] for b in bands])

    def test_the_success_line_reports_the_slice_and_lane_counts_of_the_validator(self):
        for key in SUBJECTS:
            with self.subTest(key):
                subject = SUBJECTS[key]
                valid = run_validate(subject.path, *subject.args)
                ok = re.fullmatch(r"ok: .*: (\d+) slices, (\d+) lanes", valid.stdout.strip())
                wrote = re.fullmatch(r"wrote: .*: (\d+) slices, (\d+) lanes", drawn(key).run.lines[0])
                self.assertIsNotNone(ok, valid.stdout)
                self.assertIsNotNone(wrote, drawn(key).run.stdout)
                self.assertEqual(ok.groups(), wrote.groups())


# ----------------------------------------------------------------------------- automation gear, time band


def follows_a_gear(svg, cell):
    """Whether the first non-text element after a cell's rect is a gear."""
    for el in svg.kids[cell.index + 1:]:
        if local(el.tag) != "text":
            return el.get("class") == "em-gear"
    return False


def path_bounds(d):
    """The (left, top, right, bottom) of a path made of M, H, V, A and Z commands, read off its end points."""
    xs, ys, x, y = [], [], 0.0, 0.0
    for cmd, args in re.findall(r"([MHVAZ])([^MHVAZ]*)", d):
        n = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", args)]
        if cmd == "H":
            x = n[0]
        elif cmd == "V":
            y = n[0]
        elif cmd in "MA":
            x, y = n[-2], n[-1]
        else:
            continue
        xs.append(x)
        ys.append(y)
    return min(xs), min(ys), max(xs), max(ys)


class AutomationAndTimeBandTest(RenderCase):
    def several_automations(self):
        return {"eventmodel": 1, "title": "Several automations", "slices": [
            stateChange("Pay", command={"name": "Pay order"}, event="Paid"),
            {"name": "Print", "type": "automation",
             "automation": {"name": "Receipt printer", "on": ["Paid"]},
             "command": {"name": "Print receipt"},
             "events": [{"name": "Printed", "stream": "Log"}]},
            {"name": "Sweep", "type": "automation",
             "automation": {"name": "Sweeper", "schedule": "0 3 * * *"},
             "command": {"name": "Sweep now"}, "events": [{"name": "Swept", "stream": "Log"}]},
            {"name": "Print again", "type": "automation",
             "automation": "Receipt printer", "command": {"name": "Reprint receipt"},
             "events": [{"name": "Reprinted", "stream": "Log"}]},
        ]}

    def test_every_automation_sticky_has_one_gear_and_no_other_sticky_has_one(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                automations = [c for c in svg.cells if c.kind == "automation"]
                with self.subTest("the gear paths are exactly one per automation sticky"):
                    self.assertEqual(len(automations), len(svg.gears))
                for cell in svg.cells:
                    with self.subTest(f"{cell.kind} {svg.name_of(cell)} ref={cell.ref}"):
                        self.assertEqual(cell.kind == "automation", follows_a_gear(svg, cell))
                with self.subTest("the legend swatch carries no gear"):
                    self.assertTrue(all(local(el.tag) != "path" or el.get("class") != "em-gear"
                                        for el in svg.kids[svg.legend[0].index:]) if svg.legend else True)

    def test_a_dashed_reference_to_an_automation_has_a_gear_too(self):
        svg = self.draw(self.several_automations())
        automations = [c for c in svg.cells if c.kind == "automation"]
        self.assertEqual([False, False, True], [c.ref for c in automations])
        self.assertEqual(3, len(svg.gears))
        for cell in automations:
            with self.subTest(f"{svg.name_of(cell)} ref={cell.ref}"):
                self.assertTrue(follows_a_gear(svg, cell))
        for cell in svg.cells:
            if cell.kind != "automation":
                self.assertFalse(follows_a_gear(svg, cell))

    def gear_of(self, svg, cell):
        """The gear path drawn for a cell and its bounding box (left, top, right, bottom), read off its teeth."""
        gear = next(el for el in svg.kids[cell.index + 1:] if local(el.tag) != "text")
        self.assertEqual("em-gear", gear.get("class"))
        teeth = gear.get("d").split("Z")[0]
        points = [(float(x), float(y)) for x, y in re.findall(r"(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)", teeth)]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return gear, (min(xs), min(ys), max(xs), max(ys))

    def assert_names_clear_of_the_gear(self, svg):
        automations = [c for c in svg.cells if c.kind == "automation"]
        self.assertTrue(automations)
        for cell in automations:
            _, (left, top, right, bottom) = self.gear_of(svg, cell)
            names = [t for t in svg.group(cell) if "em-name" in t.classes]
            with self.subTest(svg.name_of(cell)):
                self.assertTrue(names)
                for t in names:
                    self.assertEqual(cell.x + render.PADX + render.GEAR + render.GEAR_GAP, t.x)
                    self.assertGreater(t.x, right, f"{t.s!r} starts inside the gear")
                    self.assertLessEqual(t.x + render.measure(t.s, 14), cell.x + cell.w - render.PADX)

    def test_an_automation_name_line_starts_right_of_its_gear(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_names_clear_of_the_gear(drawn(key).svg)
        self.assert_names_clear_of_the_gear(self.draw(self.several_automations()))

    def test_an_automation_name_that_fits_the_sticky_but_not_beside_the_gear_wraps(self):
        name = "Nightly sweeper"
        self.assertLessEqual(render.measure(name, 14), render.TEXT_W)
        self.assertGreater(render.measure(name, 14), render.TEXT_W - render.GEAR - render.GEAR_GAP)
        data = {"eventmodel": 1, "title": "Gear wrap", "slices": [
            {"name": "Sweep", "type": "automation",
             "automation": {"name": name, "schedule": "0 3 * * *"},
             "command": {"name": "Sweep now"}, "events": [{"name": "Swept", "stream": "Log"}]}]}
        svg = self.draw(data)
        cell = next(c for c in svg.cells if c.kind == "automation")
        self.assertEqual(["Nightly", "sweeper"], [t.s for t in svg.group(cell) if "em-name" in t.classes])
        self.assert_names_clear_of_the_gear(svg)

    def test_the_gear_is_22_px_and_sits_left_of_the_first_name_line_centred_on_it(self):
        self.assertEqual(22, render.GEAR)
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                for cell in (c for c in svg.cells if c.kind == "automation"):
                    with self.subTest(svg.name_of(cell)):
                        _, (left, top, right, bottom) = self.gear_of(svg, cell)
                        first = next(t for t in svg.group(cell) if "em-name" in t.classes)
                        self.assertAlmostEqual(render.GEAR, right - left, delta=1)
                        self.assertAlmostEqual(render.GEAR, bottom - top, delta=1)
                        self.assertAlmostEqual(cell.x + render.PADX + render.GEAR / 2, (left + right) / 2, delta=0.1)
                        self.assertLess(right, first.x)
                        self.assertAlmostEqual((top + bottom) / 2, first.y - 0.35 * 14, delta=0.6)

    def test_a_one_word_scheduled_automation_keeps_its_cron_line_below_the_gear(self):
        svg = self.draw({"eventmodel": 1, "title": "Sweep", "slices": [
            {"name": "Sweep", "type": "automation", "automation": {"name": "Sweeper", "schedule": "0 3 * * *"},
             "command": {"name": "Sweep now"}, "events": [{"name": "Swept", "stream": "Log"}]}]})
        cell = next(c for c in svg.cells if c.kind == "automation")
        _, (left, top, right, bottom) = self.gear_of(svg, cell)
        name = next(t for t in svg.group(cell) if "em-name" in t.classes)
        cron = next(t for t in svg.group(cell) if "em-sub" in t.classes)
        self.assertEqual(cell.x + render.PADX, cron.x)
        self.assertLessEqual(bottom, cell.y + render.PADY + render.GEAR)
        self.assertGreaterEqual(cron.y - round((render.LH[11] + 11 * 0.7) / 2), bottom, "the cron line overlaps the gear")
        self.assertGreater(cron.y, name.y)

    def outlines_of(self, svg, cell):
        """The inner outline drawn right after a cell's gear, if that is what follows it."""
        gear, _ = self.gear_of(svg, cell)
        after = svg.kids[svg.kids.index(gear) + 1:]
        return [after[0]] if after and after[0].get("class", "").split()[:1] == ["em-automation-ring"] else []

    def test_every_automation_sticky_has_an_inner_outline_inset_inside_its_border(self):
        subjects = [(key, drawn(key).svg) for key in SUBJECTS] + [("several", self.draw(self.several_automations()))]
        seen = Counter()
        for key, svg in subjects:
            for cell in (c for c in svg.cells if c.kind == "automation"):
                with self.subTest(f"{key} {svg.name_of(cell)} ref={cell.ref}"):
                    inner = self.outlines_of(svg, cell)
                    self.assertEqual(1, len(inner), "no inner outline right after the gear")
                    ring = inner[0]
                    seen[cell.ref] += 1
                    self.assertEqual("path", local(ring.tag))
                    self.assertEqual(["em-automation-ring"] + (["em-ref"] if cell.ref else []),
                                     ring.get("class").split())
                    self.assertEqual("none", ring.get("fill"))
                    self.assertIsNone(ring.get("style"))
                    self.assertEqual((cell.x + 3, cell.y + 3, cell.x + cell.w - 3, cell.y + cell.h - 3),
                                     path_bounds(ring.get("d")))
        self.assertGreater(seen[False], 0)
        self.assertGreater(seen[True], 0, "no dashed automation reference in any subject")

    def test_no_other_sticky_has_an_inner_outline(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                rings = [e for e in svg.kids if "em-automation-ring" in e.get("class", "").split()]
                self.assertEqual(len([c for c in svg.cells if c.kind == "automation"]), len(rings))

    def test_render_emits_no_style_attribute(self):
        for key in SUBJECTS:
            result = drawn(key)
            for label, raw in (("picture", result.bytes), ("scenarios", result.grid_bytes)):
                if not raw:
                    continue
                with self.subTest(f"{key} {label}"):
                    self.assertEqual([], [e.tag for e in ET.fromstring(raw).iter() if e.get("style") is not None])

    def arrows_between(self, svg, src, dst):
        return [e for e, (_, start, end) in zip(svg.edges, connect(self, svg)) if start is src and end is dst]

    def test_the_readmodel_an_automation_slice_names_has_one_arrow_to_the_automation(self):
        data = {"eventmodel": 1, "title": "To-do list", "slices": [
            stateChange("Pay", command="Pay order", event="Paid"),
            {"name": "Print", "type": "automation", "readmodel": {"name": "Receipts to print", "on": ["Paid"]},
             "automation": {"name": "Printer", "on": ["Paid"]}, "command": {"name": "Print receipt"},
             "events": [{"name": "Printed", "stream": "Log"}]}]}
        for label, model_data in (("in one flow", data), ("one flow each", one_flow_each(data))):
            with self.subTest(label):
                svg = self.draw_flow(model_data, 1) if "flows" in model_data else self.draw(model_data)
                todo = next(c for c in svg.cells if c.kind == "readmodel")
                printer = next(c for c in svg.cells if c.kind == "automation")
                self.assertEqual(1, len(self.arrows_between(svg, todo, printer)))

    def test_the_to_do_list_hears_the_dashed_copy_of_an_event_a_later_slice_records_again_and_the_automation_hears_no_event(self):
        data = {"eventmodel": 1, "title": "Two ways to pay", "slices": [
            stateChange("Pay by card", command="Pay order", event="Paid"),
            {"name": "Pay in cash", "type": "stateChange", "screen": {"name": "Till", "to": "Clerk"},
             "command": "Pay order", "events": ["Paid"]},
            {"name": "Print", "type": "automation", "readmodel": {"name": "Receipts to print", "on": ["Paid"]},
             "automation": {"name": "Printer", "on": ["Paid"]},
             "command": {"name": "Print receipt"}, "events": [{"name": "Printed", "stream": "Log"}]}]}
        svg = self.draw(data)
        printer = next(c for c in svg.cells if c.kind == "automation")
        todo = next(c for c in svg.cells if c.kind == "readmodel")
        paid = [c for c in svg.cells if c.kind == "event" and svg.name_of(c) == "Paid"]
        self.assertEqual(2, len(paid))
        for box in paid:
            with self.subTest(f"Paid at x={box.x}"):
                self.assertEqual(1, len(self.arrows_between(svg, box, todo)))
                self.assertEqual(0, len(self.arrows_between(svg, box, printer)))

    def test_the_example_draws_the_receipt_printer_fed_by_its_to_do_list_alone_and_the_list_by_order_paid(self):
        svg = drawn("example").svg
        by_kind = lambda kind, name, ref=False: next(  # noqa: E731
            c for c in svg.cells if c.kind == kind and svg.name_of(c) == name and c.ref == ref)
        todo, printer = by_kind("readmodel", "Receipts to print"), by_kind("automation", "Receipt printer")
        paid = next(c for c in svg.cells if c.kind == "event" and svg.name_of(c) == "Order paid" and not c.ref)
        self.assertEqual(1, len(self.arrows_between(svg, todo, printer)))
        self.assertEqual(1, len(self.arrows_between(svg, paid, todo)))
        self.assertEqual(0, len(self.arrows_between(svg, paid, printer)))
        self.assertEqual([todo], [start for _, start, end in connect(self, svg) if end is printer])

    def test_one_time_line_sits_in_a_band_of_its_own_above_commands_and_views(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                svg, bands = result.svg, result.svg.bands
                below = expected_lanes(result.data).index("Commands and views")
                gap_top = bands[below - 1].y + bands[below - 1].h
                with self.subTest("exactly one time line"):
                    self.assertEqual(1, len(svg.timelines))
                    self.assertEqual(1, sum("em-timeline" in e.get("class", "") for e in svg.kids))
                with self.subTest("the time line runs through the middle of the band"):
                    line = svg.timelines[0]
                    self.assertEqual(line.get("y1"), line.get("y2"))
                    self.assertEqual(gap_top + render.TIMELINE_H / 2, float(line.get("y1")))
                with self.subTest("the Time label sits inside the band"):
                    labels = [t for t in svg.texts if t.s == "Time"]
                    self.assertEqual(1, len(labels))
                    self.assertTrue(gap_top <= labels[0].y < gap_top + render.TIMELINE_H)
                with self.subTest("each lane starts where its heights alone put it, plus the band below the top lanes"):
                    for i, band in enumerate(bands):
                        above = sum(b.h for b in bands[:i])
                        self.assertEqual(svg.rules[0] + above + (render.TIMELINE_H if i >= below else 0), band.y)

    def test_a_model_without_an_automation_slice_has_the_time_band_after_its_last_actor_lane(self):
        svg = self.draw({"eventmodel": 1, "title": "Quiet", "slices": [stateChange("Open")]})

        self.assertEqual(1, len(svg.timelines))
        self.assertEqual(svg.bands[0].y + svg.bands[0].h + render.TIMELINE_H, svg.bands[1].y)
        self.assertEqual([], svg.gears)

    def test_a_scheduled_automation_still_shows_its_cron_line(self):
        for key, cron in (("counter", "cron */15 * * * *"),):
            with self.subTest(key):
                svg = drawn(key).svg
                cell = next(c for c in svg.cells if c.kind == "automation" and svg.name_of(c) == "Refund sweeper")
                subs = [t.s for t in svg.group(cell) if "em-sub" in t.classes]
                self.assertEqual([cron], subs)
        svg = self.draw({"eventmodel": 1, "title": "Sweep", "slices": [
            {"name": "Sweep", "type": "automation", "automation": {"name": "Sweeper", "schedule": "0 3 * * *"},
             "command": {"name": "Sweep now"}, "events": [{"name": "Swept", "stream": "Log"}]}]})
        cell = next(c for c in svg.cells if c.kind == "automation")
        self.assertEqual(["cron 0 3 * * *"], [t.s for t in svg.group(cell) if "em-sub" in t.classes])
        self.assertEqual(1, len(svg.gears))
        self.assertNotIn("SweepJob", "".join(t.s for t in svg.texts))

    def test_the_legend_names_the_automation_kind_automation_processor(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                captions = [t.s for t in svg.texts if t.y >= svg.bottom]
                has_automation = any(c.kind == "automation" for c in svg.cells)
                self.assertEqual(has_automation, "Automation (processor)" in captions)
                self.assertNotIn("Automation", captions)


# ----------------------------------------------------------------------------- columns


class ColumnsTest(RenderCase):
    def test_slice_names_head_the_columns_in_file_order(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                self.assertEqual([norm(n) for n in column_names(result.data)], result.svg.column_heads())

    def test_there_is_one_column_separator_per_column_and_one_rule_under_the_header(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                columns = len(column_names(drawn(key).data))
                with self.subTest("one vertical separator opens each column"):
                    self.assertEqual(columns, len(svg.seps))
                with self.subTest("the separators are distinct and left to right"):
                    self.assertEqual(sorted(set(svg.seps)), svg.seps)
                with self.subTest("one horizontal rule closes the header"):
                    self.assertEqual(1, len(svg.rules))
                with self.subTest("the model title sits left of the first column"):
                    self.assertEqual(norm(drawn(key).data["title"]), svg.title_text())

    def test_every_box_sits_in_the_column_of_its_slice(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                for cell in svg.cells:
                    left, right = svg.column_bounds(svg.column_of(cell.x))
                    self.assertTrue(left <= cell.x and cell.x + cell.w <= right, f"{svg.name_of(cell)} leaves its column")


# ----------------------------------------------------------------------------- elements


class ElementsTest(RenderCase):
    def observed_cells(self, svg):
        out = [Counter() for _ in svg.seps]
        for cell in svg.cells:
            out[svg.column_of(cell.x)][(cell.kind, svg.name_of(cell), cell.ref)] += 1
        return out

    def test_each_column_draws_the_boxes_its_slice_defines_or_names(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                expected = [Counter({(k, norm(n), r): c for (k, n, r), c in cells.items()})
                            for cells in expected_columns(result.data)]
                self.assertEqual(expected, self.observed_cells(result.svg))

    def test_the_worked_example_defines_and_names_these_boxes(self):
        observed = self.observed_cells(drawn("example").svg)

        self.assertEqual([
            {("event", "Drink added to menu", True), ("readmodel", "Menu", False),
             ("screen", "Till", False), ("command", "Ring up order", False), ("event", "Order rung up", False)},
            {("readmodel", "Amount due", False), ("screen", "Card terminal", False),
             ("command", "Pay order", False), ("event", "Order paid", False)},
            {("readmodel", "Receipts to print", False),
             ("automation", "Receipt printer", False), ("command", "Print receipt", False),
             ("event", "Receipt printed", False)},
        ], [set(c) for c in observed])

    def test_only_the_boxes_a_slice_names_without_defining_hold_the_reference_class(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                refs = sum(1 for cells in expected_cells(result.data) for (_, _, ref), n in cells.items() if ref for _ in range(n))
                drawn_refs = [c for c in result.svg.cells if "em-ref" in c.classes]
                self.assertEqual(refs, len(drawn_refs))
                self.assertTrue(all(c.ref for c in drawn_refs))

    def test_the_reference_swatch_in_the_legend_has_its_own_neutral_class_and_keeps_its_caption(self):
        caption = "Named here, defined in another slice"
        seen = 0
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                swatches = [r for r in svg.legend if r.ref]
                captions = [t for t in svg.texts if t.y >= svg.bottom and t.s in (caption, "Recorded before this story")]
                self.assertEqual(len(swatches), len(captions))
                for swatch in swatches:
                    seen += 1
                    with self.subTest(f"swatch at {swatch.x},{swatch.y}"):
                        self.assertEqual([KEY_REF, "em-ref"], swatch.classes)
                        self.assertEqual(set(), set(swatch.classes) & set(STICKY))
        self.assertGreater(seen, 0, "no subject draws a reference swatch")

    def test_the_stylesheet_dashes_the_reference_outline(self):
        for key in SUBJECTS:
            with self.subTest(key):
                rules = Css(drawn(key).svg.style()).base_by_class()
                self.assertIn("stroke-dasharray", rules["em-ref"])

    def test_the_legend_lists_each_kind_drawn_and_a_reference_swatch_only_when_one_is_drawn(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                swatches = [r for r in svg.legend if not r.ref]
                with self.subTest("a swatch for each kind in the body, the event one split by look"):
                    self.assertEqual(sorted({c.kind for c in svg.cells}), sorted({r.kind for r in swatches}))
                with self.subTest("a dashed swatch iff the body draws a reference"):
                    self.assertEqual(any(c.ref for c in svg.cells), any(r.ref for r in svg.legend))
                with self.subTest("every swatch has a caption"):
                    self.assertEqual(len(svg.legend),
                                     len([t for t in svg.texts if t.y >= svg.bottom and BADGE_TEXT not in t.classes]))


class ElementButtonsTest(RenderCase):
    LABELS = {"screen": "Screen", "command": "Command", "event": "Event", "readmodel": "Read model",
              "automation": "Automation (processor)"}

    def wrappers(self, svg):
        return svg.stickies()

    def test_every_box_is_one_focusable_button_group_keyed_by_kind_and_name(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                expected = Counter(f"{kind}:{norm(name)}" for cells in expected_cells(result.data)
                                   for (kind, name, _), n in cells.items() for _ in range(n))
                groups = self.wrappers(result.svg)
                self.assertEqual(expected, Counter(norm(g.get("data-element")) for g in groups))
                for g in groups:
                    self.assertEqual(("button", "0"), (g.get("role"), g.get("tabindex")))

    def test_a_group_holds_its_title_and_exactly_one_sticky_rect(self):
        for key in SUBJECTS:
            with self.subTest(key):
                for g in self.wrappers(drawn(key).svg):
                    kind, name = g.get("data-element").split(":", 1)
                    self.assertEqual("title", local(g[0].tag))
                    letters = [k.text for k in g if k.get("class") == BADGE_TEXT]
                    label = EVENT_LABELS[letters[0]] if kind == "event" and letters else self.LABELS[kind]
                    self.assertEqual(f"{label}: {name}", g[0].text)
                    rects = [k for k in g if local(k.tag) == "rect" and f"em-{kind}" in k.get("class", "").split()]
                    self.assertEqual(1, len(rects))

    def test_a_box_is_labelled_by_its_own_title_and_the_ids_count_screens_and_other_stickies_apart_in_file_order(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                prefix = model.ident(result.data["title"])
                groups = self.wrappers(result.svg)
                screens = [g for g in groups if g.get("data-element").startswith("screen:")]
                others = [g for g in groups if not g.get("data-element").startswith("screen:")]
                self.assertTrue(screens)
                self.assertEqual([f"{prefix}-s{n}-title" for n in range(1, len(screens) + 1)],
                                 [g.get("aria-labelledby") for g in screens])
                self.assertEqual([f"{prefix}-e{n}-title" for n in range(1, len(others) + 1)],
                                 [g.get("aria-labelledby") for g in others])
                for g in groups:
                    self.assertEqual(g.get("aria-labelledby"), g[0].get("id"))

    def test_the_model_picture_is_a_group_and_the_scenario_grid_stays_an_image(self):
        for key in SUBJECTS:
            result = drawn(key)
            with self.subTest(key):
                self.assertEqual("group", result.svg.root.get("role"))
                if result.grid_bytes:
                    self.assertEqual("img", ET.fromstring(result.grid_bytes).get("role"))

    def test_a_screen_is_a_button_like_every_other_box_keyed_by_its_name(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                screens = [c for c in svg.cells if c.kind == "screen"]
                self.assertTrue(screens)
                for c in screens:
                    wrapper = svg.wrappers[c.index]
                    self.assertIsNotNone(wrapper)
                    self.assertEqual((STICKY_GROUP, "button", "0"),
                                     (wrapper.get("class"), wrapper.get("role"), wrapper.get("tabindex")))
                    self.assertTrue(wrapper.get("data-element").startswith("screen:"))

    def test_a_dashed_copy_has_the_data_element_of_the_box_it_copies(self):
        data = {"eventmodel": 1, "title": "Retry", "slices": [
            stateChange("Decline", command="Decline card", event="Declined"),
            {"name": "Retry", "type": "automation", "readmodel": {"name": "Cards to retry", "on": ["Declined"]},
             "automation": {"name": "Retrier", "on": ["Declined"]},
             "command": {"name": "Charge again"}, "events": [{"name": "Charged", "stream": "Log"}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)
        svg = self.draw_flow(one_flow_each(data), 1)
        by_cell = {id(c): svg.wrappers[c.index] for c in svg.cells if c.kind != "screen"}
        copies = [by_cell[id(c)].get("data-element") for c in svg.cells if c.ref and c.kind != "screen"]
        self.assertEqual(["event:Declined"], copies)

    def test_a_dashed_copy_of_an_element_another_flow_defines_carries_the_same_key(self):
        data = {"eventmodel": 1, "title": "Two flows", "slices": [
            stateChange("Pay", command="Pay order", event="Paid"),
            {"name": "Print", "type": "automation", "readmodel": {"name": "Receipts to print", "on": ["Paid"]},
             "automation": {"name": "Printer", "on": ["Paid"]}, "command": {"name": "Print receipt"},
             "events": [{"name": "Printed", "stream": "Log"}]}]}
        svg = self.draw_flow(one_flow_each(data), 1)
        copy = next(c for c in svg.cells if c.ref and c.kind == "event")
        self.assertEqual("event:Paid", svg.wrappers[copy.index].get("data-element"))

    def test_the_scenario_grid_draws_no_buttons(self):
        for key in SUBJECTS:
            raw = drawn(key).grid_bytes
            if not raw:
                continue
            with self.subTest(key):
                root = ET.fromstring(raw)
                self.assertEqual([], [e for e in root.iter()
                                      if e.get("data-element") is not None or e.get("tabindex") is not None
                                      or e.get("role") == "button"])


# ----------------------------------------------------------------------------- header sentence


class HeaderSentenceTest(RenderCase):
    def test_a_slice_linked_to_a_story_step_shows_the_numbered_sentence(self):
        notes = drawn("example").svg.column_notes()

        with self.subTest("step 2"):
            self.assertEqual("2. Barista rings up Order in Point of sale", notes[0])
        with self.subTest("step 3"):
            self.assertEqual("3. Customer taps Card on Point of sale", notes[1])
        with self.subTest("step 4"):
            self.assertEqual("4. Point of sale prints Receipt for Customer", notes[2])

    def test_the_sentences_equal_the_ones_composed_from_the_story_file(self):
        result = drawn("example")
        expected = []
        for s, shares in zip(result.data["slices"], shares_a_column(result.data)):
            step = s.get("step")
            note = f"{step['n']}. {' / '.join(story_sentences(COFFEE_STORY, step['n']))}" if step else ""
            if shares:
                expected[-1] = " ".join(n for n in (expected[-1], note) if n)
            else:
                expected.append(note)

        self.assertEqual(expected, result.svg.column_notes())

    def test_a_slice_without_a_step_shows_no_note(self):
        svg = self.draw({"eventmodel": 1, "title": "No steps", "slices": [stateChange("Ring up")]})

        self.assertEqual([""], svg.column_notes())

    def test_with_one_board_the_board_title_is_not_repeated(self):
        notes = drawn("example").svg.column_notes()

        self.assertFalse([n for n in notes if "Order coffee" in n], notes)

    def test_with_two_boards_each_note_leads_with_its_board_title(self):
        stories = self.tmp / "stories"
        stories.mkdir()
        shutil.copy(COFFEE_STORY, stories)
        shutil.copy(TILL_STORY, stories)
        data = {"eventmodel": 1, "title": "Two boards", "slices": [
            stateChange("Ring up", step={"board": "Order coffee", "n": 2}),
            stateChange("Count cash", command="Count it", event="Counted",
                        step={"board": "Count the till", "n": 2}),
        ]}

        svg = self.draw(data, "--stories", stories)

        self.assertEqual(
            [f"Order coffee 2. {story_sentences(COFFEE_STORY, 2)[0]}",
             f"Count the till 2. {story_sentences(TILL_STORY, 2)[0]}"],
            svg.column_notes())

    def test_a_number_that_two_sentences_share_shows_both_joined_by_a_slash(self):
        both = story_sentences(DISPATCH_STORY, 3)
        data = {"eventmodel": 1, "title": "Shared number", "slices": [
            stateChange("Send", step={"board": "Dispatch a parking fine", "n": 3})]}

        svg = self.draw(data, "--stories", DISPATCH_STORY.parent)

        self.assertEqual(2, len(both))
        self.assertEqual([f"3. {' / '.join(both)}"], svg.column_notes())

    def test_without_stories_the_directory_of_the_model_is_searched(self):
        shutil.copy(EXAMPLE, self.tmp / "order-coffee.eventmodel.yml")
        shutil.copy(COFFEE_STORY, self.tmp)
        out = self.tmp / "drawn.svg"

        run = run_render(self.tmp / "order-coffee.eventmodel.yml", "-o", out)

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertEqual(drawn("example").svg.column_notes(), Svg(out.read_text(encoding="utf-8")).column_notes())


# ----------------------------------------------------------------------------- refusal


class RefusalTest(RenderCase):
    CASES = [
        ("r1-stray-key", ()),
        ("r5-unknown-readmodel", ()),
        ("many-violations", ()),
        ("r10-unknown-number", ("--stories", STORIES / "coffee")),
    ]

    def assert_refused_like_the_validator(self, source, args):
        work = Path(tempfile.mkdtemp(dir=self.tmp))
        beside = work / "beside"
        beside.mkdir()
        path = beside / source.name
        shutil.copy(source, path)
        target = work / "elsewhere" / "out.svg"
        target.parent.mkdir()

        expected = run_validate(path, *args)
        plain = run_render(path, *args)
        directed = run_render(path, *args, "-o", target)

        for label, run in (("by default", plain), ("with -o", directed)):
            with self.subTest(label):
                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
                self.assertEqual(1, expected.returncode)
                self.assertNotEqual("", run.stdout)
                self.assertEqual(expected.stdout, run.stdout)
                self.assertEqual("", run.stderr)
        with self.subTest("nothing is written beside the model"):
            self.assertEqual([path.name], self.listing(beside))
        with self.subTest("nothing is written at -o"):
            self.assertEqual([], self.listing(target.parent))

    def test_an_invalid_fixture_prints_the_validators_lines_and_writes_nothing(self):
        for name, args in self.CASES:
            with self.subTest(name):
                self.assert_refused_like_the_validator(fixture(name), args)

    def test_malformed_yaml_prints_the_validators_lines_and_writes_nothing(self):
        broken = self.write("source/broken.eventmodel.yml", "eventmodel: 1\ntitle: [unclosed\nslices: []\n")

        self.assert_refused_like_the_validator(broken, ())

    def test_a_model_that_does_not_exist_exits_2_with_nothing_on_stdout(self):
        missing = self.tmp / "missing.eventmodel.yml"

        run = run_render(missing)

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode)
        with self.subTest("stdout is empty"):
            self.assertEqual("", run.stdout)
        with self.subTest("stderr says it cannot read the file and shows no traceback"):
            self.assertIn(f"{missing}: cannot read:", run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        with self.subTest("nothing is written"):
            self.assertEqual([], self.listing())

    def test_no_model_exits_1_with_usage_on_stderr(self):
        run = run_render()

        with self.subTest("exit status is 1, not argparse's 2"):
            self.assertEqual(1, run.returncode)
        with self.subTest("usage and the missing argument are on stderr"):
            self.assertIn("usage: render.py", run.stderr)
            self.assertIn("the following arguments are required: MODEL", run.stderr)
        with self.subTest("stdout is empty"):
            self.assertEqual("", run.stdout)

    def test_an_unknown_option_exits_1_and_writes_nothing(self):
        path = self.tmp / "model.eventmodel.yml"
        shutil.copy(COUNTER, path)

        run = run_render(path, "--colour")

        self.assertEqual(1, run.returncode)
        self.assertIn("unrecognized arguments: --colour", run.stderr)
        self.assertEqual([path.name], self.listing())


# ----------------------------------------------------------------------------- output paths


class OutputPathTest(RenderCase):
    def test_the_picture_lands_beside_the_model_with_the_eventmodel_svg_suffix(self):
        path = self.tmp / "counter.eventmodel.yml"
        shutil.copy(COUNTER, path)

        run = run_render(path)

        with self.subTest("exit status is 0 and stderr holds only the warnings of the crossings it still draws"):
            self.assertEqual((0, CROWDED_STDERR["counter"]), (run.returncode, run.stderr))
        with self.subTest("the success lines name the files and the counts, the model picture first"):
            self.assertEqual([f"wrote: {self.tmp / 'counter.eventmodel.svg'}: 10 slices, 6 lanes",
                              f"wrote: {self.tmp / 'counter.eventmodel.scenarios.svg'}: 0 scenarios"], run.lines)
        with self.subTest("the model and its two pictures are the only files"):
            self.assertEqual(["counter.eventmodel.scenarios.svg", "counter.eventmodel.svg", "counter.eventmodel.yml"],
                             self.listing())

    def test_dash_o_writes_there_and_nothing_beside_the_model(self):
        path = self.tmp / "in" / "counter.eventmodel.yml"
        path.parent.mkdir()
        shutil.copy(COUNTER, path)
        out = self.tmp / "out" / "picture.svg"
        out.parent.mkdir()

        run = run_render(path, "-o", out)

        with self.subTest("exit status is 0 and the lines name the -o file and the grid beside it"):
            self.assertEqual(0, run.returncode, run.stderr)
            self.assertEqual([f"wrote: {out}: 10 slices, 6 lanes",
                              f"wrote: {out.with_name('picture.scenarios.svg')}: 0 scenarios"], run.lines)
        with self.subTest("both files are pictures"):
            for name in ("picture.svg", "picture.scenarios.svg"):
                self.assertEqual("svg", local(ET.fromstring((out.parent / name).read_text(encoding="utf-8")).tag))
        with self.subTest("nothing is written beside the model"):
            self.assertEqual([path.name], self.listing(path.parent))
            self.assertEqual(["picture.scenarios.svg", "picture.svg"], self.listing(out.parent))

    def test_dash_o_replaces_a_file_that_is_already_there(self):
        path = self.tmp / "counter.eventmodel.yml"
        shutil.copy(COUNTER, path)
        out = self.write("old.svg", "stale")

        run = run_render(path, "-o", out)

        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(drawn("counter").text, out.read_text(encoding="utf-8"))

    def test_a_model_without_the_eventmodel_suffix_still_gets_the_eventmodel_svg_name(self):
        names = {"plain.yml": "plain.eventmodel", "plain": "plain.eventmodel",
                 "dotted.name.yml": "dotted.name.eventmodel", "kept.eventmodel.yaml": "kept.eventmodel"}
        for source, stem in names.items():
            with self.subTest(source):
                folder = self.tmp / source.replace(".", "_")
                folder.mkdir()
                shutil.copy(COUNTER, folder / source)

                run = run_render(folder / source)

                self.assertEqual(0, run.returncode, run.stderr)
                self.assertEqual(sorted([source, f"{stem}.svg", f"{stem}.scenarios.svg"]), self.listing(folder))

    def test_dash_o_into_a_directory_that_does_not_exist_exits_2_without_a_traceback(self):
        path = self.tmp / "counter.eventmodel.yml"
        shutil.copy(COUNTER, path)
        out = self.tmp / "nowhere" / "picture.svg"

        run = run_render(path, "-o", out)

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode)
        with self.subTest("stderr says the file cannot be written"):
            self.assertIn(f"{out}: cannot write:", run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        with self.subTest("stdout is empty and nothing is created"):
            self.assertEqual("", run.stdout)
            self.assertEqual([path.name], self.listing())

    # only catches a reverted guard up to Python 3.13, from 3.14 Path.exists swallows EACCES
    def test_dash_o_into_a_directory_that_cannot_be_searched_exits_2_without_a_traceback(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("running as root, which searches a chmod 000 directory anyway")
        path = self.tmp / "counter.eventmodel.yml"
        shutil.copy(COUNTER, path)
        locked = self.tmp / "locked"
        locked.mkdir()
        self.addCleanup(os.chmod, locked, 0o700)
        locked.chmod(0o000)
        if os.access(locked, os.X_OK):
            self.skipTest("this filesystem ignores directory permission bits")
        out = locked / "picture.svg"

        run = run_render(path, "-o", out)

        locked.chmod(0o700)
        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        with self.subTest("stderr says the file cannot be written and shows no traceback"):
            self.assertIn(f"{out}: cannot write", run.stderr)
            self.assertNotIn("Traceback", run.stderr)
        with self.subTest("stdout is empty and nothing is written"):
            self.assertEqual("", run.stdout)
            self.assertEqual([], self.listing(locked))
            self.assertEqual([path.name, "locked"], self.listing())

    def test_dash_o_naming_a_directory_exits_2_without_a_traceback(self):
        path = self.tmp / "counter.eventmodel.yml"
        shutil.copy(COUNTER, path)
        folder = self.tmp / "folder"
        folder.mkdir()

        run = run_render(path, "-o", folder)

        self.assertEqual(2, run.returncode)
        self.assertIn("cannot write", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual("", run.stdout)


class OutputLinkTest(RenderCase):
    REFUSAL = "cannot write: refusing to write through a symbolic link"

    def setUp(self):
        super().setUp()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.outside = Path(outside.name)
        self.path = self.tmp / "counter.eventmodel.yml"
        shutil.copy(COUNTER, self.path)

    def link(self, name, target):
        link = self.tmp / name
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"cannot create a symlink here: {error}")
        return link

    def assert_refused_and_the_link_left_alone(self, run, link, target):
        with self.subTest("exit status is 2 with the refusal naming the link and nothing on stdout"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
            self.assertIn(f"{link}: {self.REFUSAL}", run.stderr)
            self.assertNotIn("Traceback", run.stderr)
            self.assertEqual("", run.stdout)
        with self.subTest("the link still points at the same target"):
            self.assertTrue(link.is_symlink())
            self.assertEqual(target, Path(os.readlink(link)))
        with self.subTest("nothing else appears beside the model"):
            self.assertEqual(sorted([self.path.name, link.name]), self.listing())

    def test_dash_o_that_is_a_symlink_to_an_existing_file_outside_is_refused_and_the_file_keeps_its_bytes(self):
        target = self.outside / "precious.txt"
        target.write_bytes(b"keep me")
        link = self.link("link.svg", target)

        run = run_render(self.path, "-o", link)

        self.assert_refused_and_the_link_left_alone(run, link, target)
        with self.subTest("the target is byte identical"):
            self.assertEqual(b"keep me", target.read_bytes())
            self.assertEqual(["precious.txt"], self.listing(self.outside))

    def test_dash_o_that_is_a_dangling_symlink_is_refused_and_the_target_is_not_created(self):
        target = self.outside / "created.svg"
        link = self.link("link.svg", target)

        run = run_render(self.path, "-o", link)

        self.assert_refused_and_the_link_left_alone(run, link, target)
        with self.subTest("the target does not exist and nothing appears beside it"):
            self.assertFalse(target.exists())
            self.assertEqual([], self.listing(self.outside))

    def test_the_default_output_beside_the_model_being_a_symlink_is_refused_too(self):
        target = self.outside / "precious.txt"
        target.write_bytes(b"keep me")
        link = self.link("counter.eventmodel.svg", target)

        run = run_render(self.path)

        self.assert_refused_and_the_link_left_alone(run, link, target)
        with self.subTest("the target is byte identical"):
            self.assertEqual(b"keep me", target.read_bytes())

    def test_a_successful_render_leaves_only_the_two_pictures_with_the_permissions_of_a_plain_new_file(self):
        previous = os.umask(0o027)
        self.addCleanup(os.umask, previous)
        folder = self.tmp / "out"
        folder.mkdir()
        out = folder / "picture.svg"
        plain = self.outside / "plain.txt"
        with open(plain, "w"):
            pass

        run = run_render(self.path, "-o", out)

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the two pictures are the only files beside the name, no temporary file is left"):
            self.assertEqual(["picture.scenarios.svg", "picture.svg"], self.listing(folder))
            self.assertEqual(sorted([folder.name, self.path.name]), self.listing())
        for picture in (out, folder / "picture.scenarios.svg"):
            with self.subTest("the picture has the mode a plainly created file has", picture=picture.name):
                self.assertEqual(stat.S_IMODE(plain.stat().st_mode), stat.S_IMODE(picture.stat().st_mode))
                self.assertEqual(0o666 & ~0o027, stat.S_IMODE(picture.stat().st_mode))

    def test_a_write_that_fails_after_the_picture_is_written_leaves_no_temporary_file_behind(self):
        folder = self.tmp / "folder"
        folder.mkdir()

        run = run_render(self.path, "-o", folder)

        with self.subTest("exit status is 2 with the write refusal and no traceback"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
            self.assertIn(f"{folder}: cannot write", run.stderr)
            self.assertNotIn("Traceback", run.stderr)
            self.assertEqual("", run.stdout)
        with self.subTest("the directory is untouched and no temporary file stands beside it"):
            self.assertEqual([], self.listing(folder))
            self.assertEqual(sorted([folder.name, self.path.name]), self.listing())


class OverwriteRefusalTest(RenderCase):
    def test_dash_o_resolving_to_the_model_refuses_and_leaves_the_model_untouched(self):
        (self.tmp / "x").mkdir()
        path = self.tmp / "model.eventmodel.yml"
        shutil.copy(COUNTER, path)
        original = path.read_bytes()
        spellings = {"the same path": path, "a dot slash path": f"./{path.name}",
                     "a dotted path": f"x/../{path.name}", "an absolute dotted path": self.tmp / "x" / ".." / path.name}
        for label, out in spellings.items():
            with self.subTest(label):
                before = self.listing()
                done = subprocess.run([sys.executable, str(RENDER), str(path), "-o", str(out)],
                                      capture_output=True, text=True, env=child_env(), timeout=60, cwd=self.tmp)

                with self.subTest("exit status is 1 with a refusal on stderr and nothing on stdout"):
                    self.assertEqual(1, done.returncode, done.stdout + done.stderr)
                    self.assertIn("refusing to overwrite the model", done.stderr)
                    self.assertNotIn("Traceback", done.stderr)
                    self.assertEqual("", done.stdout)
                with self.subTest("the model is byte identical and nothing else appears"):
                    self.assertEqual(original, path.read_bytes())
                    self.assertEqual(before, self.listing())

    def test_dash_o_reaching_the_model_through_a_symlink_refuses_too(self):
        path = self.tmp / "model.eventmodel.yml"
        shutil.copy(COUNTER, path)
        original = path.read_bytes()
        link = self.tmp / "link.svg"
        link.symlink_to(path)

        run = run_render(path, "-o", link)

        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertIn("refusing to overwrite the model", run.stderr)
        self.assertEqual(original, path.read_bytes())

    def render_in_tmp(self, path, out):
        done = subprocess.run([sys.executable, str(RENDER), str(path), "-o", str(out)],
                              capture_output=True, text=True, env=child_env(), timeout=60, cwd=self.tmp)
        return Run(done)

    def assert_refused(self, done, path, original, before):
        self.assertEqual(1, done.returncode, done.stdout + done.stderr)
        self.assertIn("refusing to overwrite the model", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual("", done.stdout)
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(before, self.listing())

    def test_dash_o_that_is_a_hard_link_to_the_model_refuses_too(self):
        path = self.tmp / "model.eventmodel.yml"
        shutil.copy(COUNTER, path)
        original = path.read_bytes()
        try:
            os.link(path, self.tmp / "h.svg")
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"cannot create a hard link here: {error}")
        before = self.listing()

        done = self.render_in_tmp(path, "h.svg")

        self.assert_refused(done, path, original, before)
        self.assertEqual(original, (self.tmp / "h.svg").read_bytes())
        self.assertNotIn(b"<svg", path.read_bytes())

    def test_dash_o_differing_from_the_model_only_in_letter_case_refuses_on_a_case_insensitive_filesystem(self):
        path = self.tmp / "model.eventmodel.yml"
        shutil.copy(COUNTER, path)
        original = path.read_bytes()
        variant = self.tmp / path.name.upper()
        if not variant.exists():
            self.skipTest("the temp filesystem is case sensitive, so a different case names a different file")
        before = self.listing()

        done = self.render_in_tmp(path, variant.name)

        self.assert_refused(done, path, original, before)

    def test_dash_o_that_is_a_symlink_loop_fails_with_exit_2_and_no_traceback(self):
        path = self.tmp / "model.eventmodel.yml"
        shutil.copy(COUNTER, path)
        original = path.read_bytes()
        try:
            (self.tmp / "loop.svg").symlink_to("loop.svg")
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"cannot create a symlink here: {error}")

        done = self.render_in_tmp(path, "loop.svg")

        self.assertEqual(2, done.returncode, done.stdout + done.stderr)
        self.assertIn("loop.svg", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual("", done.stdout)
        self.assertEqual(original, path.read_bytes())


# ----------------------------------------------------------------------------- determinism


class DeterminismTest(RenderCase):
    def test_runs_give_identical_bytes_across_repeats_and_hash_seeds(self):
        for key in ("example", "counter"):
            with self.subTest(key):
                subject = SUBJECTS[key]
                results = {}
                for label, extra in (("repeat", {}), ("seed 0", {"PYTHONHASHSEED": "0"}),
                                     ("seed 1", {"PYTHONHASHSEED": "1"})):
                    out = self.tmp / f"{key}-{label.replace(' ', '')}.svg"
                    run = run_render(subject.path, *subject.args, "-o", out, env=child_env(**extra))
                    self.assertEqual(0, run.returncode, run.stdout + run.stderr)
                    results[label] = out.read_bytes()
                results["first"] = drawn(key).bytes
                self.assertEqual(1, len(set(results.values())), {k: len(v) for k, v in results.items()})


# ----------------------------------------------------------------------------- escaping


PAYLOAD = ["<script>alert(1)</script>", "&amp;", '"quoted"', "'single'"]


def nasty(tag):
    return f"{tag} {' '.join(PAYLOAD)}"


class EscapingTest(RenderCase):
    def hostile_model(self):
        n = nasty
        return {"eventmodel": 1, "title": n("Title"), "description": n("Description"), "slices": [
            {"name": n("Slice"), "type": "stateChange",
             "screen": {"name": n("Screen"), "to": n("Actor"), "shows": [n("Shows")], "asks": [n("Asks")]},
             "command": {"name": n("Command")},
             "events": [{"name": n("Event"), "stream": n("Stream")},
                        {"name": n("Other event"), "stream": n("Stream")}]},
            {"name": n("View"), "type": "stateView",
             "readmodel": {"name": n("Readmodel"), "on": [n("Event")]},
             "screen": {"name": n("Other screen"), "to": n("Actor")}},
            {"name": n("Reaction"), "type": "automation", "readmodel": n("Readmodel"),
             "automation": {"name": n("Automation"), "on": [n("Event")],
                            "wait": {"until": n("Until"), "unless": [n("Other event")]}},
             "command": {"name": n("Follow-up")},
             "events": [{"name": n("Follow-up event"), "stream": n("Stream")}]},
        ]}

    def test_markup_in_every_text_slot_is_drawn_as_text_and_parses_as_xml(self):
        data = self.hostile_model()
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"

        run = run_render(path, "-o", out)

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        text = out.read_text(encoding="utf-8")
        svg = Svg(text)

        def named(kind, nth=0):
            return [svg.name_of(c) for c in svg.cells if c.kind == kind and not c.ref][nth]

        with self.subTest("no script element and no literal script tag"):
            self.assertNotIn("script", {local(e.tag) for e in svg.root.iter()})
            self.assertNotIn("<script", text)
            self.assertIn("&lt;script&gt;", text)
        with self.subTest("the title element holds the model title word for word"):
            self.assertEqual(data["title"], svg.root.find("{http://www.w3.org/2000/svg}title").text)
        with self.subTest("the title in the corner round-trips"):
            self.assertEqual(squeeze(data["title"]), squeeze(svg.title_text()))
        with self.subTest("the description element carries the description and the lane names"):
            desc = svg.root.find("{http://www.w3.org/2000/svg}desc").text
            self.assertTrue(desc.startswith(data["description"]))
            self.assertIn(", ".join(expected_lanes(data)), desc)
        with self.subTest("the slice names round-trip"):
            self.assertEqual([squeeze(s["name"]) for s in data["slices"]], [squeeze(h) for h in svg.column_heads()])
        with self.subTest("the lane labels round-trip"):
            self.assertEqual([squeeze(n) for n in expected_lanes(data)], [squeeze(n) for n in svg.lane_labels()])
        with self.subTest("the box names round-trip"):
            first = data["slices"][0]
            self.assertEqual(squeeze(first["command"]["name"]), squeeze(named("command", 0)))
            self.assertEqual(squeeze(data["slices"][2]["command"]["name"]), squeeze(named("command", 1)))
            self.assertEqual(squeeze(first["events"][0]["name"]), squeeze(named("event", 0)))
            self.assertEqual(squeeze(data["slices"][1]["readmodel"]["name"]), squeeze(named("readmodel")))
            self.assertEqual(squeeze(data["slices"][2]["automation"]["name"]), squeeze(named("automation")))
            self.assertEqual(squeeze(first["screen"]["name"]), squeeze(named("screen", 0)))
            self.assertEqual(squeeze(data["slices"][1]["screen"]["name"]), squeeze(named("screen", 1)))
        with self.subTest("the shows and asks lines round-trip"):
            screen = next(c for c in svg.cells if c.kind == "screen" and not c.ref)
            labels = squeeze("".join(t.s for t in svg.group(screen) if set(t.classes) & {"em-wf-text", "em-wf-label"}))
            self.assertEqual(squeeze(first["screen"]["shows"][0] + first["screen"]["asks"][0]), labels)
        with self.subTest("the by entries are not drawn"):
            subs = [t.s for c in svg.cells if c.kind == "command" and not c.ref
                    for t in svg.group(c) if "em-sub" in t.classes]
            self.assertEqual([], subs)
            self.assertNotIn("TillController", text)
            self.assertNotIn("OrderService", text)
        with self.subTest("the wait text round-trips"):
            wait = data["slices"][2]["automation"]["wait"]
            self.assertEqual(squeeze(f"{wait['until']} unless {wait['unless'][0]}"),
                             squeeze(svg.wait_labels()[2]))

    def test_an_ampersand_entity_in_a_name_is_escaped_once_and_not_resolved(self):
        data = {"eventmodel": 1, "title": "Entities", "slices": [stateChange("Fish &amp; chips")]}
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"

        self.assertEqual(0, run_render(path, "-o", out).returncode)

        text = out.read_text(encoding="utf-8")
        with self.subTest("the file holds the escaped ampersand twice over"):
            self.assertIn("Fish &amp;amp; chips", text)
        with self.subTest("the parsed text is the original"):
            self.assertEqual("Fish &amp; chips", Svg(text).column_heads()[0])

    def test_tabs_and_control_characters_in_names_still_give_well_formed_xml(self):
        data = {"eventmodel": 1, "title": "Control\tTitle", "slices": [
            stateChange("Tab\tName", command="Bell\u0007Command", event="Esc\u001bEvent", stream="Edge￿Stream",
                        screen={"name": "Null\u0000Screen", "to": "Form\u000cfeed"})]}
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"

        run = run_render(path, "-o", out)

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        text = out.read_text(encoding="utf-8")
        svg = Svg(text)
        with self.subTest("no character XML 1.0 forbids is left in the file"):
            self.assertIsNone(re.search("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]", text))
        with self.subTest("the letters around the control characters survive"):
            names = " ".join(svg.name_of(c) for c in svg.cells)
            for word in ("Command", "Event", "Screen"):
                self.assertIn(word, names)
        with self.subTest("a tab in a name wraps like a space"):
            self.assertEqual("Tab Name", svg.column_heads()[0])


# ----------------------------------------------------------------------------- colour contract


def token_of(value):
    return re.match(r"var\((--[a-z0-9-]+),", value).group(1)


class ColourContractTest(RenderCase):
    TOKEN_VALUE = re.compile(r"var\(--[a-z0-9-]+,\s*#[0-9a-fA-F]{3,8}\)")

    def test_both_dark_halves_exist_and_declare_the_same_rules(self):
        for key in SUBJECTS:
            with self.subTest(key):
                css = Css(drawn(key).svg.style())
                with self.subTest("a media block for the dark scheme exists"):
                    self.assertEqual(1, len(css.queries))
                    self.assertIn("prefers-color-scheme", css.queries[0])
                    self.assertIn("dark", css.queries[0])
                with self.subTest("the toggled half exists"):
                    self.assertTrue(css.toggled)
                with self.subTest("the two halves hold the same rules"):
                    self.assertEqual(css.half(css.media), css.half(css.toggled))
                    self.assertEqual(len(css.media), len(css.toggled))

    def test_every_dark_declaration_overrides_a_base_declaration_of_the_same_class_and_property(self):
        for key in SUBJECTS:
            with self.subTest(key):
                css = Css(drawn(key).svg.style())
                base = css.base_by_class()
                for label, rules in (("media", css.media), ("toggled", css.toggled)):
                    for selector, decls in rules:
                        for prop in decls:
                            with self.subTest(f"{label} {selector} {prop}"):
                                self.assertIn(prop, COLOUR_PROPS)
                                cls = Css.classes_of(selector)[-1]
                                self.assertIn(prop, base.get(cls, {}))
                                self.assertEqual(token_of(base[cls][prop]), token_of(decls[prop]),
                                                 "the dark half names another token than the base rule")

    def test_the_selectors_of_the_two_dark_halves_have_the_documented_shape(self):
        for key in SUBJECTS:
            with self.subTest(key):
                css = Css(drawn(key).svg.style())
                for selector, _ in css.media:
                    self.assertRegex(selector, r'^:root:not\(\[data-theme="light"\]\) \.em-[a-z0-9-]+$')
                for selector, _ in css.toggled:
                    self.assertRegex(selector, r'^:root\[data-theme="dark"\] \.em-[a-z0-9-]+$')

    def test_every_colour_declaration_is_a_token_with_a_literal_fallback(self):
        for key in SUBJECTS:
            with self.subTest(key):
                css = Css(drawn(key).svg.style())
                for label, rules in (("base", css.base), ("media", css.media), ("toggled", css.toggled)):
                    for selector, decls in rules:
                        for prop in COLOUR_PROPS:
                            if prop in decls:
                                with self.subTest(f"{label} {selector} {prop}"):
                                    self.assertRegex(decls[prop], f"^{self.TOKEN_VALUE.pattern}$")

    def test_every_class_in_the_picture_and_the_stylesheet_is_prefixed_and_styled(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                css = Css(svg.style())
                used = {c for e in svg.root.iter() for c in e.get("class", "").split()}
                selectors = {c for sel, _ in css.base + css.media + css.toggled for c in Css.classes_of(sel)}
                with self.subTest("picture classes start with em-"):
                    self.assertEqual(set(), {c for c in used if not c.startswith("em-")})
                with self.subTest("stylesheet class selectors start with em-"):
                    self.assertEqual(set(), {c for c in selectors if not c.startswith("em-")})
                with self.subTest("every class in the picture has a base rule"):
                    self.assertEqual(set(), used - STRUCTURAL - set(css.base_by_class()))

    def test_presentation_attributes_never_hold_a_variable_and_paint_only_none(self):
        for key in SUBJECTS:
            with self.subTest(key):
                root = drawn(key).svg.root
                attrs = [(local(e.tag), k, v) for e in root.iter() for k, v in e.attrib.items()]
                with self.subTest("no attribute holds var("):
                    self.assertEqual([], [a for a in attrs if "var(" in a[2]])
                with self.subTest("fill and stroke attributes are none"):
                    self.assertEqual(set(), {v for _, k, v in attrs if k in ("fill", "stroke")} - {"none"})

    def test_connector_paths_carry_fill_none_and_the_single_marker_is_a_triangle_filled_by_a_class(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                markers = [e for e in svg.root.iter() if local(e.tag) == "marker"]
                with self.subTest("exactly one marker whose path is filled through the em-arrow class"):
                    self.assertEqual(1, len(markers))
                    paths = [p for p in markers[0] if local(p.tag) == "path"]
                    self.assertEqual(1, len(paths))
                    self.assertEqual("em-arrow", paths[0].get("class"))
                    self.assertIsNone(paths[0].get("fill"))
                    self.assertIsNone(paths[0].get("stroke"))
                    rule = Css(svg.style()).base_by_class()["em-arrow"]
                    self.assertEqual("--ink-3", token_of(rule["fill"]))
                with self.subTest("context-stroke appears nowhere"):
                    self.assertNotIn("context-stroke", drawn(key).text)
                with self.subTest("every edge path has fill none and marker-end to the marker"):
                    self.assertTrue(svg.edges)
                    for edge in svg.edges:
                        self.assertIn("em-edge", edge.get("class").split())
                        self.assertEqual("none", edge.get("fill"))
                        self.assertEqual(f"url(#{markers[0].get('id')})", edge.get("marker-end"))


# ----------------------------------------------------------------------------- sticky palette

STICKY = {"em-event": (("#FFD9A6", "#E8890C"), ("#4A2F0F", "#F0A24A")),
          "em-command": (("#CFE6FF", "#2F80ED"), ("#10304F", "#6FB3FF")),
          "em-readmodel": (("#CFF2D2", "#2E9E4B"), ("#113A1F", "#5FCF7C")),
          "em-automation": (("#E6D9FA", "#8E5CD9"), ("#2D1F4A", "#B48CF5"))}
# what the event decorations paint beyond the event sticky itself, per class and property as (token, (light, dark)):
# the paler fill of an event named only in the model, and the band and badge outline in the event's own line colour
EVENT_DECOR = {"em-event-made": {"fill": ("em-event-made-fill", ("#FFF0DC", "#2E2416"))},
               "em-event-band": {"fill": ("em-event-line", ("#E8890C", "#F0A24A"))},
               "em-badge": {"stroke": ("em-event-line", ("#E8890C", "#F0A24A"))}}
EVENT_LINE_OWNERS = {"em-event", "em-event-band", "em-badge"}
# the host page's tokens as (light, dark), the only colours anything but a sticky may use
VIEWER_TOKENS = {"surface": ("#fcfcfb", "#1a1a19"), "panel": ("#ffffff", "#222221"),
                 "panel-2": ("#f4f4f2", "#2b2b29"), "line": ("#dcdcd6", "#3a3a37"),
                 "ink": ("#0b0b0b", "#ffffff"), "ink-2": ("#52514e", "#c3c2b7"),
                 "ink-3": ("#78776f", "#96958c"), "accent": ("#2a78d6", "#3987e5")}
# what a screen card paints with em- tokens of its own, declared beside the stickies, per class as (property, token, (light, dark))
# the page and the address pill sharing its paper, the title bar, the grey placeholder lines, the button and the words on it
SCREEN_TOKENS = {"em-screen": ("fill", "em-paper", ("#ffffff", "#34342f")),
                 "em-wf-address": ("fill", "em-paper", ("#ffffff", "#34342f")),
                 "em-wf-title": ("fill", "em-chrome", ("#f4f4f2", "#262624")),
                 "em-wf-placeholder": ("fill", "em-placeholder", ("#d6d6cf", "#4c4c47")),
                 "em-wf-button": ("fill", "em-button-fill", ("#2468c4", "#2a6dc9")),
                 "em-wf-btn": ("fill", "em-button-text", ("#ffffff", "#ffffff"))}
FALLBACK = re.compile(r"^var\(--([a-z0-9-]+),(#[0-9a-fA-F]{6})\)$")
# the text a sticky carries, its name in --ink and its sub line in --ink-2
INK_CLASS, INK2_CLASS = "em-name", "em-sub"
BADGE_TEXT = "em-badge-text"
# what a screen reader hears before the name of a published event, by the letter on its badge
EVENT_LABELS = {"D": "Domain event", "I": "Integration event"}


def fallback_of(value):
    """The (token, literal) pair of a var(--token,#literal) value."""
    match = FALLBACK.match(value)
    assert match, f"not a token with a six digit literal fallback: {value!r}"
    return match.groups()


def luminance(hex_colour):
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def schemes(css):
    """The colour rules of each scheme by class, the base rules and the two dark halves."""
    return {"light": css.base_by_class(), "dark media": css.half(css.media), "dark toggled": css.half(css.toggled)}


class StickyPaletteTest(RenderCase):
    def test_each_sticky_kind_pins_the_event_modeling_colours_in_every_scheme_and_owns_its_prefixed_tokens_alone(self):
        for key in SUBJECTS:
            with self.subTest(key):
                found = schemes(Css(drawn(key).svg.style()))
                for cls, (light, dark) in STICKY.items():
                    for scheme, expected in (("light", light), ("dark media", dark), ("dark toggled", dark)):
                        with self.subTest(f"{cls} {scheme}"):
                            decls = found[scheme][cls]
                            self.assertEqual(expected, tuple(fallback_of(decls[p])[1] for p in ("fill", "stroke")))
                            if scheme != "light":
                                self.assertEqual({"fill", "stroke"}, set(decls))
                owner = {}
                for rules in found.values():
                    for cls, decls in rules.items():
                        for prop in COLOUR_PROPS:
                            if prop in decls:
                                owner.setdefault(token_of(decls[prop]), set()).add(cls)
                sticky_tokens = {t for t in owner if t[2:] not in VIEWER_TOKENS} - {f"--{t}" for _, t, _ in SCREEN_TOKENS.values()}
                with self.subTest("each sticky token belongs to exactly one sticky class, the event line colour to the event and its decorations"):
                    self.assertEqual(2 * len(STICKY) + 1, len(sticky_tokens))
                    for token in sticky_tokens:
                        if token == "--em-event-line":
                            self.assertEqual(EVENT_LINE_OWNERS, owner[token])
                        else:
                            self.assertEqual(1, len(owner[token]), token)
                            self.assertLessEqual(owner[token], set(STICKY) | {"em-event-made"})
                with self.subTest("the sticky tokens carry the em- prefix so they cannot meet a viewer token"):
                    self.assertEqual(set(), {t for t in sticky_tokens if not t.startswith("--em-")})
                with self.subTest("each screen token is owned by the screen classes that declare it alone and carries the em- prefix"):
                    for cls, (_, token, _) in SCREEN_TOKENS.items():
                        declared = {c for c, (_, t, _) in SCREEN_TOKENS.items() if t == token}
                        self.assertEqual(declared, owner[f"--{token}"])
                        self.assertTrue(token.startswith("em-"))
                with self.subTest("the sticky classes name no viewer token"):
                    viewer_owned = {c for t, classes in owner.items() if t[2:] in VIEWER_TOKENS for c in classes}
                    self.assertEqual(set(), viewer_owned & set(STICKY))

    def test_the_event_decorations_paint_their_pairs_in_every_scheme_and_the_paler_fill_comes_after_the_event_rule(self):
        for key in SUBJECTS:
            with self.subTest(key):
                css = Css(drawn(key).svg.style())
                for scheme, rules in schemes(css).items():
                    for cls, props in EVENT_DECOR.items():
                        for prop, (token, literals) in props.items():
                            with self.subTest(f"{scheme} {cls} {prop}"):
                                self.assertEqual((token, literals[scheme != "light"]), fallback_of(rules[cls][prop]))
                with self.subTest("the made-up fill is declared after em-event, so it wins over the event fill"):
                    order = [Css.classes_of(sel)[-1] for sel, _ in css.base]
                    self.assertLess(order.index("em-event"), order.index("em-event-made"))
                with self.subTest("the made-up fill only repaints the fill and is paler than the event fill in both schemes"):
                    base = css.base_by_class()["em-event-made"]
                    self.assertEqual(["fill"], list(base))
                    for scheme, rules in schemes(css).items():
                        light = scheme == "light"
                        self.assertNotEqual(fallback_of(rules["em-event"]["fill"]), fallback_of(rules["em-event-made"]["fill"]))
                        paler = luminance(fallback_of(rules["em-event-made"]["fill"])[1])
                        plain = luminance(fallback_of(rules["em-event"]["fill"])[1])
                        self.assertTrue(paler > plain if light else paler < plain, scheme)

    def test_each_screen_token_is_painted_in_every_scheme_with_its_own_pair_and_is_redeclared_in_the_dark_halves_when_the_pair_differs(self):
        for key in SUBJECTS:
            with self.subTest(key):
                for scheme, rules in schemes(Css(drawn(key).svg.style())).items():
                    shade = scheme != "light"
                    for cls, (prop, token, literals) in SCREEN_TOKENS.items():
                        with self.subTest(f"{scheme} {cls}"):
                            if shade and literals[0] == literals[1]:
                                self.assertNotIn(prop, rules.get(cls, {}))
                            else:
                                self.assertEqual((token, literals[shade]), fallback_of(rules[cls][prop]))

    def test_text_on_every_sticky_reads_at_wcag_7_for_the_name_and_4_5_for_the_sub_line_in_each_scheme(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                with self.subTest("every text over a sticky rect is a name or a sub line"):
                    over = [t for cell in svg.cells if f"em-{cell.kind}" in STICKY
                            for t in svg.texts if cell.holds(t.x, t.y)]
                    self.assertTrue(over)
                    self.assertEqual(set(), {c for t in over for c in t.classes} - {INK_CLASS, INK2_CLASS, BADGE_TEXT})
                found = schemes(Css(svg.style()))
                for scheme, rules in found.items():
                    ink_token, ink = fallback_of(rules[INK_CLASS]["fill"])
                    ink2_token, ink2 = fallback_of(rules[INK2_CLASS]["fill"])
                    self.assertEqual(("ink", "ink-2"), (ink_token, ink2_token))
                    for cls in (*STICKY, "em-event-made", "em-badge"):
                        fill = fallback_of(rules[cls]["fill"])[1]
                        with self.subTest(f"{cls} {scheme}"):
                            self.assertGreaterEqual(contrast(ink, fill), 7, f"--ink {ink} on {fill}")
                            self.assertGreaterEqual(contrast(ink2, fill), 4.5, f"--ink-2 {ink2} on {fill}")

    def test_the_contrast_helper_matches_the_wcag_reference_values(self):
        self.assertAlmostEqual(21.0, contrast("#000000", "#ffffff"), places=6)
        self.assertAlmostEqual(1.0, contrast("#777777", "#777777"), places=6)
        self.assertAlmostEqual(4.48, contrast("#777777", "#ffffff"), places=2)

    def test_a_referenced_slot_keeps_its_kind_class_and_adds_only_the_dash(self):
        refs = [(key, cell) for key in SUBJECTS for cell in drawn(key).svg.cells if cell.ref]
        self.assertTrue({"event", "readmodel", "screen"} <= {cell.kind for _, cell in refs})
        for key, cell in refs:
            with self.subTest(f"{key} {cell.kind} at {cell.x},{cell.y}"):
                made = ["em-event-made"] if cell.kind == "event" and "em-event-made" in cell.classes else []
                self.assertEqual([f"em-{cell.kind}", *made, "em-ref"], cell.classes)
        for key in SUBJECTS:
            with self.subTest(f"{key} em-ref declares the dash only"):
                for scheme, rules in schemes(Css(drawn(key).svg.style())).items():
                    if scheme == "light":
                        self.assertEqual(["stroke-dasharray"], list(rules["em-ref"]))
                    else:
                        self.assertNotIn("em-ref", rules)

    def test_the_legend_key_for_a_reference_strokes_in_ink_3_over_a_panel_fill_in_every_scheme(self):
        for key in SUBJECTS:
            with self.subTest(key):
                for scheme, rules in schemes(Css(drawn(key).svg.style())).items():
                    with self.subTest(scheme):
                        shade = scheme != "light"
                        self.assertEqual(("ink-3", VIEWER_TOKENS["ink-3"][shade]), fallback_of(rules[KEY_REF]["stroke"]))
                        self.assertEqual(("panel", VIEWER_TOKENS["panel"][shade]), fallback_of(rules[KEY_REF]["fill"]))

    def test_only_viewer_tokens_colour_everything_but_the_stickies_and_no_literal_stands_outside_a_fallback(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                css = Css(svg.style())
                for scheme, rules in schemes(css).items():
                    for cls, decls in rules.items():
                        if cls in STICKY:
                            continue
                        for prop in COLOUR_PROPS:
                            if prop in decls and prop in EVENT_DECOR.get(cls, {}):
                                with self.subTest(f"{scheme} {cls} {prop}"):
                                    token, literals = EVENT_DECOR[cls][prop]
                                    self.assertEqual((token, literals[scheme != "light"]), fallback_of(decls[prop]))
                            elif prop in decls and cls in SCREEN_TOKENS and prop == SCREEN_TOKENS[cls][0]:
                                with self.subTest(f"{scheme} {cls} {prop}"):
                                    _, token, literals = SCREEN_TOKENS[cls]
                                    self.assertEqual((token, literals[scheme != "light"]), fallback_of(decls[prop]))
                            elif prop in decls:
                                with self.subTest(f"{scheme} {cls} {prop}"):
                                    token, literal = fallback_of(decls[prop])
                                    self.assertIn(token, VIEWER_TOKENS)
                                    self.assertEqual(VIEWER_TOKENS[token][scheme != "light"], literal,
                                                     "the literal differs from the viewer's own value")
                with self.subTest("no colour literal outside var(--token,literal)"):
                    self.assertEqual([], re.findall(r"#[0-9a-fA-F]{3,8}", re.sub(r"var\([^)]*\)", "", svg.style())))


TEXT_CLASSES = ("em-name", "em-head", "em-lane-label", "em-sub", "em-note", "em-badge-text", "em-wf-heading",
                "em-wf-url", "em-wf-text", "em-wf-label", "em-wf-btn")


def effective(css):
    """The colour rules by class as each scheme paints them, the dark halves laid over the base rules."""
    found = schemes(css)
    return {scheme: {cls: {**decls, **rules.get(cls, {})} for cls, decls in found["light"].items()}
            for scheme, rules in found.items()}


class TextContrastTest(RenderCase):
    def under(self, svg, text):
        """The rect a text is painted over, the last one drawn that holds the point the text starts at."""
        return next(r for r in reversed(svg.rects) if r.holds(text.x, text.y - 1))

    def pairs(self, svg):
        """Every (text class, class of the rect under it) found in the picture."""
        found = set()
        for t in svg.texts:
            with self.subTest(f"text {t.s!r} at {t.x},{t.y}"):
                self.assertEqual(1, len(t.classes))
                self.assertIn(t.classes[0], TEXT_CLASSES)
            found.add((t.classes[0], tuple(self.under(svg, t).classes)))
        return found

    def test_every_text_class_reads_at_wcag_4_5_over_the_fill_it_is_drawn_on_in_each_scheme(self):
        seen = set()
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                painted = effective(Css(svg.style()))
                for text_class, rect_classes in sorted(self.pairs(svg)):
                    seen.add(text_class)
                    for scheme, rules in painted.items():
                        with self.subTest(f"{text_class} on {' '.join(rect_classes)} in {scheme}"):
                            fills = [rules[c]["fill"] for c in rect_classes if "fill" in rules.get(c, {})]
                            self.assertIn(len(fills), (1, 2), f"{rect_classes} has no fill")
                            if len(fills) == 2:
                                self.assertEqual(["em-event", "em-event-made"], list(rect_classes[:2]))
                            ink, fill = fallback_of(rules[text_class]["fill"]), fallback_of(fills[-1])
                            self.assertGreaterEqual(contrast(ink[1], fill[1]), 4.5,
                                                    f"--{ink[0]} {ink[1]} on --{fill[0]} {fill[1]}")
        with self.subTest("every text class was met"):
            self.assertEqual(set(TEXT_CLASSES), seen)

    def test_the_address_is_painted_over_its_pill_and_the_page_text_over_the_page(self):
        found = set()
        for key in SUBJECTS:
            found |= self.pairs(drawn(key).svg)

        self.assertIn(("em-wf-url", ("em-wf-address",)), found)
        for text_class in ("em-wf-heading", "em-wf-text", "em-wf-label"):
            self.assertIn((text_class, ("em-screen",)), found)
        self.assertIn(("em-wf-btn", ("em-wf-button",)), found)


# ----------------------------------------------------------------------------- the look of an event


def classed_slice():
    """One slice defining a domain event, an integration event and an event named only in the model."""
    return {"name": "Pay by card", "type": "stateChange",
            "screen": {"name": "Card terminal", "to": "Customer"}, "command": {"name": "Pay order"},
            "events": [{"name": "Order paid", "stream": "Orders", "class": "OrderPaidEvent"},
                       {"name": "Payment confirmed", "stream": "Payments", "class": "PaymentConfirmedIntegrationEvent"},
                       {"name": "Receipt requested", "stream": "Orders"}]}


# per event of classed_slice its classes, badge letter, class name and whether it has the band
LOOKS = {"Order paid": (["em-event"], "D", "OrderPaidEvent", False),
         "Payment confirmed": (["em-event"], "I", "PaymentConfirmedIntegrationEvent", True),
         "Receipt requested": (["em-event", "em-event-made"], None, None, False)}


def marks(svg, cell):
    """What a sticky draws besides its rect and name, as (band paths, badge rects, badge letters, class lines)."""
    kids = list(svg.wrappers[cell.index])
    return ([k for k in kids if k.get("class") == "em-event-band"], [k for k in kids if k.get("class") == "em-badge"],
            [k.text for k in kids if k.get("class") == BADGE_TEXT], [k.text for k in kids if k.get("class") == "em-sub"])


def shape(drawn_marks):
    """How many bands and badges a sticky has, and its badge letters and class lines."""
    bands, badges, letters, subs = drawn_marks
    return len(bands), len(badges), letters, subs


def event_cells(svg):
    return {svg.name_of(c): c for c in svg.cells if c.kind == "event"}


def legend_captions(svg):
    """The words under the legend swatches that name an event."""
    return [t.s for t in svg.texts if t.y >= svg.bottom and "em-note" in t.classes and "vent" in t.s]


class EventLooksTest(RenderCase):
    """An event with `class` is drawn as a domain or an integration event, one without as named only in the model."""

    def one_event(self, class_name=None, name="Order paid"):
        data = {"eventmodel": 1, "title": "Pay", "slices": [stateChange("Pay", command="Pay order", event=name)]}
        if class_name:
            data["slices"][0]["events"][0]["class"] = class_name
        return self.draw(data)

    def test_each_look_has_its_classes_badge_letter_class_line_and_band(self):
        svg = drawn_classes().svg
        cells = event_cells(svg)
        self.assertEqual(set(LOOKS), set(cells))
        for name, (classes, letter, class_name, band) in LOOKS.items():
            with self.subTest(name):
                bands, badges, letters, subs = marks(svg, cells[name])
                self.assertEqual(classes, cells[name].classes)
                self.assertEqual([letter] if letter else [], letters)
                self.assertEqual(1 if letter else 0, len(badges))
                self.assertEqual(class_name or "", "".join(subs))
                self.assertEqual(1 if band else 0, len(bands))

    def test_the_badge_sits_in_the_top_right_corner_and_the_band_along_the_bottom_edge(self):
        svg = drawn_classes().svg
        cells = event_cells(svg)
        for name in ("Order paid", "Payment confirmed"):
            with self.subTest(f"{name} badge"):
                badge = marks(svg, cells[name])[1][0]
                cell = cells[name]
                self.assertEqual((cell.x + cell.w - render.BADGE_IN, cell.y + render.BADGE_IN),
                                 (float(badge.get("x")) + float(badge.get("width")), float(badge.get("y"))))
        cell = cells["Payment confirmed"]
        band = marks(svg, cell)[0][0].get("d")
        with self.subTest("the band starts at its own height above the bottom edge and spans the sticky"):
            self.assertRegex(band, r"^M-?[\d.]+ -?[\d.]+H-?[\d.]+V")
            start_x, start_y, end_x = [float(v) for v in re.match(r"^M(\S+) (\S+)H(\S+)V", band).groups()]
            self.assertEqual((cell.x, cell.y + cell.h - render.BAND, cell.x + cell.w), (start_x, start_y, end_x))

    def test_an_integration_sticky_is_taller_by_the_band_than_the_same_lines_without_it(self):
        domain = self.one_event("AEvent")
        integration = self.one_event("AIntegrationEvent")
        height = lambda svg: next(c.h for c in svg.cells if c.kind == "event")
        sub_lines = lambda svg: len(marks(svg, next(c for c in svg.cells if c.kind == "event"))[3])
        self.assertEqual(sub_lines(domain), sub_lines(integration), "the class lines differ in length")
        self.assertEqual(render.BAND, height(integration) - height(domain))

    def test_the_title_of_a_published_event_names_its_kind_for_a_screen_reader(self):
        svg = drawn_classes().svg
        cells = event_cells(svg)
        titles = {name: next(k.text for k in svg.wrappers[cells[name].index] if local(k.tag) == "title")
                  for name in LOOKS}
        self.assertEqual({"Order paid": "Domain event: Order paid",
                          "Payment confirmed": "Integration event: Payment confirmed",
                          "Receipt requested": "Event: Receipt requested"}, titles)

    def test_the_legend_has_a_row_for_each_of_the_three_looks_drawn_and_no_plain_event_row(self):
        svg = drawn_classes().svg
        swatches = [r for r in svg.legend if r.kind == "event"]
        self.assertEqual(["Domain event", "Integration event", "Event named only in this model"], legend_captions(svg))
        self.assertEqual([["em-event"], ["em-event"], ["em-event", "em-event-made"]], [r.classes for r in swatches])
        with self.subTest("the integration swatch has the band and the badge swatches their letters"):
            self.assertEqual(1, len([r for r in svg.rects if r.y >= svg.bottom and r.classes == ["em-event-band"]]))
            self.assertEqual(["D", "I"], [t.s for t in svg.texts if t.y >= svg.bottom and BADGE_TEXT in t.classes])

    def test_the_legend_holds_only_the_looks_the_picture_draws(self):
        cases = {"a domain event": (self.one_event("OrderPaidEvent"), ["Domain event"]),
                 "an integration event": (self.one_event("OrderPaidIntegrationEvent"), ["Integration event"]),
                 "an event named only in the model": (self.one_event(), ["Event named only in this model"])}
        for label, (svg, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(expected, legend_captions(svg))

    def test_a_class_name_wraps_at_its_camel_case_joins_in_the_picture_and_the_grid(self):
        svg = drawn_classes().svg
        cell = event_cells(svg)["Payment confirmed"]
        grid = EventLooksInGridTest.grid_of(self, classed_model())
        _, then = grid_events(grid, "Pay by card", 0)

        self.assertEqual(["PaymentConfirmed", "IntegrationEvent"], marks(svg, cell)[3])
        self.assertEqual(["PaymentConfirmed", "IntegrationEvent"],
                         [t.text for t in then[0].texts if t.get("class") == "em-sub"])

    def test_wrap_class_breaks_only_at_joins_and_packs_as_many_parts_as_fit(self):
        name = "PaymentConfirmedIntegrationEvent"
        wide = math.ceil(render.measure(name, 11))
        with self.subTest("a line wide enough for the whole name keeps it whole"):
            self.assertEqual([name], render.wrap_class(name, 11, wide))
        with self.subTest("a line too narrow for the next part breaks at the join before it"):
            narrow = math.ceil(render.measure("PaymentConfirmedIntegration", 11)) - 1
            self.assertEqual(["PaymentConfirmed", "IntegrationEvent"], render.wrap_class(name, 11, narrow))
        with self.subTest("a line that fits two parts packs both before breaking"):
            fits = math.ceil(render.measure("PaymentConfirmedIntegration", 11))
            self.assertEqual(["PaymentConfirmedIntegration", "Event"], render.wrap_class(name, 11, fits))
        with self.subTest("a name without a join stays one line"):
            self.assertEqual(["Event"], render.wrap_class("Event", 11, render.TEXT_W))

    def test_wrap_class_chunks_a_part_wider_than_the_line_and_keeps_every_letter(self):
        name = "A" * 40 + "Event"
        lines = render.wrap_class(name, 11, render.TEXT_W)

        self.assertGreater(len(lines), 1)
        self.assertEqual(name, "".join(lines))
        self.assertTrue(all(render.measure(line, 11) <= render.TEXT_W for line in lines), lines)

    def test_wrap_class_treats_a_digit_before_a_capital_as_a_join(self):
        width = math.ceil(render.measure("Order2Paid", 11)) - 1

        self.assertEqual(["Order2", "PaidEvent"], render.wrap_class("Order2PaidEvent", 11, width))

    def test_the_integration_swatch_letter_clears_the_thin_band_and_the_domain_swatch_is_unchanged(self):
        svg = drawn_classes().svg
        domain, integration, _ = [r for r in svg.legend if r.kind == "event"]
        bands = [r for r in svg.rects if r.y >= svg.bottom and r.classes == ["em-event-band"]]
        letters = {t.s: t for t in svg.texts if t.y >= svg.bottom and BADGE_TEXT in t.classes}

        self.assertEqual([(integration.y + 10, 2)], [(b.y, b.h) for b in bands])
        self.assertEqual(integration.y + 8.5, letters["I"].y)
        self.assertEqual(domain.y + 9, letters["D"].y)
        self.assertLessEqual(letters["I"].y + 1.5, bands[0].y)

    def test_a_dashed_copy_takes_the_look_of_the_event_it_names(self):
        names = list(LOOKS)
        data = one_flow_each({"eventmodel": 1, "title": "Pay for an order", "slices": [
            classed_slice(),
            {"name": "Print the receipt", "type": "automation",
             "readmodel": {"name": "Receipts to print", "on": names},
             "automation": {"name": "Receipt printer", "on": names}, "command": {"name": "Print receipt"},
             "events": [{"name": "Receipt printed", "stream": "Receipts"}]}]})
        copies = self.draw_flow(data, 1)
        flows = model.Model(data).flows()
        defined = Svg((self.tmp / f"drawn.{flows[0].id}.svg").read_text(encoding="utf-8"))
        copied = {name: cell for name, cell in event_cells(copies).items() if cell.ref}
        self.assertEqual(set(names), set(copied))
        for name in names:
            original = event_cells(defined)[name]
            with self.subTest(name):
                self.assertEqual(original.classes + ["em-ref"], copied[name].classes)
                self.assertEqual(shape(marks(defined, original)), shape(marks(copies, copied[name])))
                self.assertEqual(original.h, copied[name].h)
        with self.subTest("the legend of the copies picture names the looks the copies have"):
            self.assertEqual(["Domain event", "Integration event", "Event named only in this model"],
                             legend_captions(copies)[:3])


# ----------------------------------------------------------------------------- the screen drawn as a page


def parts(svg, cell):
    """The shapes and texts a screen card nests inside its rect, in drawing order."""
    out = []
    for el in svg.kids[cell.index + 1:]:
        cls = el.get("class", "")
        if cls.startswith("em-wf-") or cls == "em-name":
            out.append(el)
        else:
            break
    return out


def of_class(elements, cls):
    return [e for e in elements if e.get("class") == cls]


def rows_of(nested):
    """The shows items of a screen card as (label lines, grey lines), a label starting after the grey lines of the item before."""
    out = []
    for el in nested:
        cls = el.get("class")
        if cls == "em-wf-text":
            if not out or out[-1][1]:
                out.append(([], []))
            out[-1][0].append(el)
        elif cls == "em-wf-placeholder":
            out[-1][1].append(el)
    return out


class ReadBeforeActingTest(RenderCase):
    def test_the_real_command_refuses_a_screen_with_data_and_no_view_and_writes_nothing(self):
        data = {"eventmodel": 1, "title": "Sign in", "slices": [
            stateChange("Consent", screen={"name": "Consent page", "to": "Player", "shows": ["Game name"]})]}
        out = self.tmp / "drawn.svg"

        run = run_real_render(self.write_model(data), "-o", out)

        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertIn("[R15]", run.stdout)
        self.assertFalse(out.exists())


class ScreenWireframeTest(RenderCase):
    SCREEN = {"name": "Checkout", "to": "Staff", "shows": ["Amount due", "Tip options"], "asks": ["Card number", "Tip"]}

    def card(self, screen=None, **slice_extra):
        """The picture of one stateChange slice, the screen cell and what is nested in it."""
        svg = self.draw({"eventmodel": 1, "title": "Page", "slices": [
            stateChange("Pay", command="Pay order", screen=screen or dict(self.SCREEN), **slice_extra)]})
        cell = next(c for c in svg.cells if c.kind == "screen")
        return svg, cell, parts(svg, cell)

    def test_the_title_bar_draws_three_dots_then_an_address_pill_holding_the_slug_of_the_name(self):
        svg, cell, nested = self.card()

        dots = of_class(nested, "em-wf-dot")
        bar = next(r for r in svg.rects if "em-wf-title" in r.classes)
        pill = next(r for r in svg.rects if "em-wf-address" in r.classes)
        url = [t for t in svg.group(cell) if "em-wf-url" in t.classes]

        with self.subTest("three circles"):
            self.assertEqual(3, len(dots))
            self.assertEqual({"circle"}, {local(d.tag) for d in dots})
        with self.subTest("on one line, left to right, inside the title bar"):
            xs = [float(d.get("cx")) for d in dots]
            self.assertEqual(sorted(set(xs)), xs)
            self.assertEqual(1, len({d.get("cy") for d in dots}))
            self.assertTrue(all(bar.holds(float(d.get("cx")), float(d.get("cy"))) for d in dots))
        with self.subTest("the title bar is CHROME_H tall from the top of the card and as wide as the card inside its outline"):
            self.assertEqual(cell.y + render.CHROME_H, bar.y + bar.h)
            self.assertEqual((cell.x + 1, cell.w - 2), (bar.x, bar.w))
        with self.subTest("the pill starts DOTS_W after the card's padding, clear of the last dot, and ends at the right padding"):
            self.assertEqual(cell.x + render.PADX + render.DOTS_W, pill.x)
            self.assertEqual(cell.x + cell.w - render.PADX, pill.x + pill.w)
            self.assertGreater(pill.x, float(dots[-1].get("cx")) + float(dots[-1].get("r")))
        with self.subTest("the pill sits inside the title bar"):
            self.assertTrue(bar.holds(pill.x, pill.y) and bar.holds(pill.x + pill.w, pill.y + pill.h))
        with self.subTest("the pill holds one line, the slug of the name"):
            self.assertEqual(["checkout"], [t.s for t in url])
        with self.subTest("the name itself is not in the title bar"):
            self.assertEqual([["em-wf-url"]], [t.classes for t in svg.texts if bar.holds(t.x, t.y)])
            self.assertEqual([], of_class(nested, "em-name"))

    def test_the_address_text_sits_inside_the_pill_for_a_short_a_long_and_an_unbroken_name(self):
        cases = (("Checkout", False),
                 ("Checkout and confirm the card payment and receipt printing now", True),
                 ("Antidisestablishmentarianism" + "antidisestablishmentarianism" * 2, True))
        for name, too_wide in cases:
            with self.subTest(name[:30]):
                svg, cell, _ = self.card({**self.SCREEN, "name": name})
                pill = next(r for r in svg.rects if "em-wf-address" in r.classes)
                url = [t for t in svg.group(cell) if "em-wf-url" in t.classes]
                self.assertEqual(1, len(url))
                shown, slug, room = url[0].s, render.slug(name), pill.w - 14
                with self.subTest("it is drawn inside the pill, clear of its right edge by the padding on its left"):
                    self.assertTrue(pill.holds(url[0].x, url[0].y))
                    self.assertLessEqual(url[0].x + render.measure(shown, 11), pill.x + pill.w - 7)
                if not too_wide:
                    with self.subTest("a slug that fits is shown whole with no ellipsis"):
                        self.assertEqual(slug, shown)
                    continue
                with self.subTest("a slug wider than the pill is cut to a start of itself closed by an ellipsis"):
                    self.assertGreater(render.measure(slug, 11), room)
                    self.assertTrue(shown.endswith("…"), shown)
                    self.assertNotEqual("", shown[:-1])
                    self.assertTrue(slug.startswith(shown[:-1]), f"{shown!r} is not the start of {slug!r}")
                    self.assertFalse(shown[:-1].endswith("-"), shown)
                with self.subTest("it keeps as much of the slug as the pill holds"):
                    rest = slug[len(shown) - 1:]
                    dashes = len(rest) - len(rest.lstrip("-"))
                    longer = slug[:len(shown) - 1 + dashes + 1] + "…"
                    self.assertGreater(render.measure(longer, 11), room, longer)

    def test_the_name_is_the_heading_below_the_title_bar_and_above_the_first_row(self):
        svg, cell, nested = self.card()

        heading = of_class(nested, "em-wf-heading")
        bar_bottom = cell.y + render.CHROME_H
        first_row = min(float(e.get("y")) for e in of_class(nested, "em-wf-text") + of_class(nested, "em-wf-label"))

        self.assertEqual(["Checkout"], [h.text for h in heading])
        with self.subTest("the heading line starts below the title bar"):
            self.assertGreaterEqual(float(heading[0].get("y")) - LINE_HEIGHT["em-wf-heading"], bar_bottom)
        with self.subTest("the first row starts below the heading"):
            self.assertGreater(first_row - LINE_HEIGHT["em-wf-text"], float(heading[-1].get("y")))

    def test_a_long_name_wraps_as_the_heading_inside_the_inner_width_and_one_that_fits_it_stays_on_one_line(self):
        long = "Checkout and confirm the card payment now"
        _, _, nested = self.card({**self.SCREEN, "name": long})
        lines = [e.text for e in of_class(nested, "em-wf-heading")]

        with self.subTest("a long name wraps and keeps every word"):
            self.assertGreater(len(lines), 1)
            self.assertEqual(long, " ".join(lines))
            self.assertLessEqual(max(render.measure(line, 14) for line in lines), render.SCREEN_IN)
        with self.subTest("a name wider than the old title width but within the inner width is one line"):
            name = "Checkout and confirm payment"
            self.assertGreater(render.measure(name, 14), render.W - 2 * render.PADX - render.DOTS_W)
            _, _, nested = self.card({**self.SCREEN, "name": name})
            self.assertEqual([name], [e.text for e in of_class(nested, "em-wf-heading")])

    def test_each_shows_item_is_a_label_over_a_grey_line_and_never_a_hairline(self):
        svg, cell, nested = self.card()

        rows = rows_of(nested)

        with self.subTest("the labels are the shows items in order"):
            self.assertEqual(self.SCREEN["shows"], [" ".join(t.text for t in label) for label, _ in rows])
        with self.subTest("one grey line per item, BAR_H tall, from the card's inner left edge, under its label and inside the card"):
            for label, bars in rows:
                self.assertEqual(1, len(bars))
                bar = bars[0]
                self.assertEqual("rect", local(bar.tag))
                self.assertEqual(float(render.BAR_H), float(bar.get("height")))
                self.assertEqual(float(cell.x + render.PADX), float(bar.get("x")))
                self.assertGreater(float(bar.get("y")), float(label[-1].get("y")))
                self.assertLessEqual(float(bar.get("x")) + float(bar.get("width")), cell.x + cell.w - render.PADX)
        with self.subTest("no card element is a line"):
            self.assertEqual([], [e for e in nested if local(e.tag) == "line"])
        with self.subTest("the header's rule is still the only horizontal rule"):
            self.assertEqual(1, len(svg.rules))

    def test_an_item_starting_with_each_gets_two_grey_lines_and_any_other_item_one(self):
        cases = [("Each order line", 2), ("  each item with leading spaces", 2), ("EACH PAYMENT", 2),
                 ("Eachother thing", 1), ("Total due", 1), ("Total of each line", 1)]
        _, cell, nested = self.card({**self.SCREEN, "shows": [item for item, _ in cases]})

        rows = rows_of(nested)

        self.assertEqual(len(cases), len(rows))
        for (item, count), (label, bars) in zip(cases, rows):
            with self.subTest(item):
                self.assertEqual(norm(item), " ".join(t.text for t in label))
                self.assertEqual(count, len(bars))
                if count == 2:
                    self.assertEqual(float(render.BAR_H + render.BAR_GAP), float(bars[1].get("y")) - float(bars[0].get("y")))
                    self.assertEqual(float(bars[0].get("x")), float(bars[1].get("x")))
                    self.assertLess(float(bars[1].get("width")), float(bars[0].get("width")))

    def test_rows_are_separated_by_ROW_SEP_below_the_label_and_its_grey_lines(self):
        cases = ["Amount due", "Each order line", "Tip options"]
        _, _, nested = self.card({**self.SCREEN, "shows": cases, "asks": []})

        rows = rows_of(nested)

        for (label, bars), (next_label, _) in zip(rows, rows[1:]):
            with self.subTest(" ".join(t.text for t in label)):
                height = LINE_HEIGHT["em-wf-text"] + 3 + len(bars) * render.BAR_H + (len(bars) - 1) * render.BAR_GAP
                self.assertEqual(height + render.ROW_SEP, float(next_label[0].get("y")) - float(label[0].get("y")))

    def test_the_grey_lines_are_three_quarters_of_the_longest_label_line_and_the_second_is_85_percent_of_the_first(self):
        _, _, nested = self.card({**self.SCREEN, "shows": ["Amount due", "Each paid order line", "Each id",
                                                           "Short and then a much longer label that has to wrap onto lines " * 2]})

        rows = rows_of(nested)

        self.assertEqual(4, len(rows))
        with self.subTest("a one line label"):
            self.assertEqual([50], [float(b.get("width")) for b in rows[0][1]])
        with self.subTest("a one line label starting with Each"):
            self.assertEqual([100, 85],[float(b.get("width")) for b in rows[1][1]])
        with self.subTest("a short label gets the 48 floor and its second line follows from it"):
            self.assertEqual([48, 41], [float(b.get("width")) for b in rows[2][1]])
        with self.subTest("a wrapped label is sized from its longest line and the lines of one item are all drawn"):
            label, bars = rows[3]
            self.assertGreater(len(label), 1)
            longest = max(render.measure(t.text, 11) for t in label)
            self.assertEqual([round(0.75 * longest)], [float(b.get("width")) for b in bars])

    def test_the_widths_of_the_grey_lines_floor_at_48_and_cap_at_the_inner_width(self):
        line = lambda text: [(text, "em-wf-text", 11, 14)]
        with self.subTest("a short label is floored"):
            self.assertEqual([48], render.placeholders("Id", line("Id")))
            self.assertEqual([48, 41], render.placeholders("Each id", line("Each id")))
        with self.subTest("the longest of several lines decides, not the first or the last"):
            lines = line("Amount due") + line("Amount due and more words here") + line("Amount")
            self.assertEqual([149], render.placeholders("Amount", lines))
            self.assertEqual([149, 127], render.placeholders("Each amount", lines))
        with self.subTest("a label as wide as the card is capped at the inner width"):
            self.assertEqual([render.SCREEN_IN], render.placeholders("Wide", line("a" * 80)))
            self.assertEqual([render.SCREEN_IN, 241], render.placeholders("Each wide", line("a" * 80)))
        with self.subTest("the same input gives the same widths"):
            self.assertEqual(render.placeholders("Each amount", line("Amount due")),
                             render.placeholders("Each amount", line("Amount due")))

    def test_each_asks_item_is_a_label_over_an_empty_input_box(self):
        _, cell, nested = self.card()

        labels = of_class(nested, "em-wf-label")
        inputs = of_class(nested, "em-wf-input")

        with self.subTest("the labels are the asks items in order"):
            self.assertEqual(self.SCREEN["asks"], [t.text for t in labels])
        with self.subTest("one input rect per label, INPUT_H tall, across the inner width"):
            self.assertEqual({"rect"}, {local(i.tag) for i in inputs})
            self.assertEqual(len(labels), len(inputs))
            self.assertEqual({float(render.INPUT_H)}, {float(i.get("height")) for i in inputs})
            self.assertEqual({float(cell.w - 2 * render.PADX)}, {float(i.get("width")) for i in inputs})
        with self.subTest("each input sits under its label"):
            for label, box in zip(labels, inputs):
                self.assertGreater(float(box.get("y")), float(label.get("y")))
        with self.subTest("the inputs follow the shows rows"):
            self.assertLess(max(float(e.get("y")) for e in of_class(nested, "em-wf-text")),
                            min(float(e.get("y")) for e in labels))

    def test_the_button_is_filled_and_says_the_action_when_the_slice_gives_one(self):
        _, cell, nested = self.card(action="Tap to pay")

        button = of_class(nested, "em-wf-button")
        words = of_class(nested, "em-wf-btn")

        self.assertEqual(1, len(button))
        self.assertEqual(["Tap to pay"], [w.text for w in words])
        with self.subTest("the button is a rect inside the card, under the last input"):
            b = button[0]
            self.assertEqual("rect", local(b.tag))
            self.assertGreaterEqual(float(b.get("y")), max(float(i.get("y")) + float(i.get("height"))
                                                           for i in of_class(nested, "em-wf-input")))
            self.assertLessEqual(float(b.get("y")) + float(b.get("height")), cell.y + cell.h)

    def test_the_button_of_a_short_action_is_as_wide_as_its_words_and_sits_at_the_bottom_right(self):
        _, cell, nested = self.card(action="Tap to pay")

        button = of_class(nested, "em-wf-button")[0]
        words = of_class(nested, "em-wf-btn")

        with self.subTest("the width is the words plus BUTTON_PAD on each side"):
            self.assertEqual(106.0, float(button.get("width")))
            self.assertEqual(float(render.BUTTON_PAD), float(words[0].get("x")) - float(button.get("x")))
            self.assertEqual(1, len(words))
        with self.subTest("the right edge is the card's right padding"):
            self.assertEqual(cell.x + cell.w - render.PADX, float(button.get("x")) + float(button.get("width")))
        with self.subTest("the button is narrower than the inner width"):
            self.assertLess(float(button.get("width")), render.SCREEN_IN)
        with self.subTest("the button is one line of words tall plus 10"):
            self.assertEqual(float(LINE_HEIGHT["em-wf-btn"] + 10), float(button.get("height")))

    def test_the_button_of_a_long_action_wraps_its_words_and_takes_the_full_inner_width(self):
        long = "Confirm the whole order and pay it now with the card"
        boundary = "abcdefghij abcdefghij abcdefghijk"
        self.assertLessEqual(render.measure(boundary, 14), render.SCREEN_IN)
        self.assertGreater(render.measure(boundary, 14), render.SCREEN_IN - 2 * render.BUTTON_PAD)
        for action in (long, boundary):
            with self.subTest(action[:20]):
                _, cell, nested = self.card(action=action)
                button = of_class(nested, "em-wf-button")[0]
                words = of_class(nested, "em-wf-btn")

                with self.subTest("the words wrap, keep every character and fit inside the padding of the button"):
                    self.assertGreater(len(words), 1)
                    self.assertEqual(squeeze(action), squeeze("".join(w.text for w in words)))
                    self.assertLessEqual(max(render.measure(w.text, 14) for w in words),
                                         render.SCREEN_IN - 2 * render.BUTTON_PAD)
                    self.assertEqual({float(button.get("x")) + render.BUTTON_PAD}, {float(w.get("x")) for w in words})
                with self.subTest("the button spans the inner width and grows with the lines"):
                    self.assertEqual((float(cell.x + render.PADX), float(render.SCREEN_IN)),
                                     (float(button.get("x")), float(button.get("width"))))
                    self.assertEqual(float(len(words) * LINE_HEIGHT["em-wf-btn"] + 10), float(button.get("height")))

    def test_the_card_ends_8_below_its_last_element_with_a_button_and_without_one(self):
        def bottom(elements):
            return max(float(e.get("y")) + float(e.get("height")) for e in elements)

        _, cell, nested = self.card(action="Tap to pay")
        with self.subTest("a stateChange card ends 8 below its button"):
            self.assertEqual(cell.y + cell.h, bottom(of_class(nested, "em-wf-button")) + 8)

        def view_card(screen):
            svg = self.draw({"eventmodel": 1, "title": "View", "slices": [
                stateChange("Make", event="Done"),
                {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid", "on": ["Done"]},
                 "screen": {"name": "Checkout", "to": "Staff", **screen}}]})
            cell = next(c for c in svg.cells if c.kind == "screen" and svg.name_of(c) == "Checkout")
            return cell, parts(svg, cell)

        cell, nested = view_card({"asks": ["Card number"]})
        with self.subTest("a stateView card ends 8 below its last input box"):
            self.assertEqual([], of_class(nested, "em-wf-button"))
            self.assertEqual(cell.y + cell.h, bottom(of_class(nested, "em-wf-input")) + 8)

        cell, nested = view_card({"shows": ["Amount due", "Each order line"]})
        with self.subTest("a stateView card whose last row is a shows item ends 8 below its last grey line"):
            self.assertEqual(cell.y + cell.h, bottom(of_class(nested, "em-wf-placeholder")) + 8)

        cell, nested = view_card({})
        with self.subTest("a card with no rows and no button ends 8 below its heading"):
            heading = of_class(nested, "em-wf-heading")
            self.assertEqual(cell.y + cell.h, cell.y + render.CHROME_H + 10 + LINE_HEIGHT["em-wf-heading"] * len(heading) + 8)

    def test_the_button_says_the_command_name_when_the_slice_gives_no_action(self):
        _, _, nested = self.card()

        self.assertEqual(1, len(of_class(nested, "em-wf-button")))
        self.assertEqual(["Pay order"], [w.text for w in of_class(nested, "em-wf-btn")])

    def test_a_stateChange_screen_with_nothing_to_show_or_ask_is_still_a_titled_card_with_a_button(self):
        _, _, nested = self.card({"name": "Checkout", "to": "Staff"}, action="Tap to pay")

        self.assertEqual(3, len(of_class(nested, "em-wf-dot")))
        self.assertEqual(["Tap to pay"], [w.text for w in of_class(nested, "em-wf-btn")])
        self.assertEqual([], of_class(nested, "em-wf-text") + of_class(nested, "em-wf-input"))

    def test_a_screen_a_view_defines_is_the_page_without_a_button(self):
        svg = self.draw({"eventmodel": 1, "title": "View", "slices": [
            stateChange("Make", event="Done"),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid", "on": ["Done"]},
             "screen": dict(self.SCREEN)}]})
        cell = next(c for c in svg.cells if c.kind == "screen" and svg.name_of(c) == "Checkout")
        nested = parts(svg, cell)

        with self.subTest("the page is still drawn"):
            self.assertEqual(3, len(of_class(nested, "em-wf-dot")))
            self.assertEqual(self.SCREEN["shows"], [r.text for r in of_class(nested, "em-wf-text")])
        with self.subTest("but there is no button"):
            self.assertEqual([], of_class(nested, "em-wf-button") + of_class(nested, "em-wf-btn"))

    def test_a_screen_named_by_a_stateChange_slice_is_the_whole_page_with_the_button_and_one_named_by_a_view_is_a_plain_box(self):
        svg = self.draw({"eventmodel": 1, "title": "Reuse", "slices": [
            stateChange("Make", event="Done", screen=dict(self.SCREEN)),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid", "on": ["Done"]},
             "screen": "Checkout"},
            {"name": "Browse", "type": "stateView", "readmodel": {"name": "Seen", "on": ["Done"]},
             "screen": {"name": "Receipts", "to": "Staff"}},
            stateChange("Pay", command="Pay order", event="Paid", stream="Pay", screen="Checkout",
                        action="Tap to pay")]})
        refs = [c for c in svg.cells if c.kind == "screen" and c.ref]
        by_slice = {svg.slice_of(c): parts(svg, c) for c in refs}

        self.assertEqual([1, 3], sorted(by_slice))
        with self.subTest("the view's reference stays a plain box"):
            self.assertEqual([], [e for e in by_slice[1] if e.get("class") != "em-name"])
        with self.subTest("the stateChange slice's reference is the page with the button and the action"):
            self.assertEqual(3, len(of_class(by_slice[3], "em-wf-dot")))
            self.assertEqual(["Tap to pay"], [w.text for w in of_class(by_slice[3], "em-wf-btn")])
            self.assertEqual(self.SCREEN["shows"], [r.text for r in of_class(by_slice[3], "em-wf-text")])
        with self.subTest("the stateChange slice's page is still outlined as a reference, which is what makes it dashed"):
            page = next(c for c in svg.cells if c.kind == "screen" and svg.slice_of(c) == 3)
            self.assertIn("em-ref", page.el.get("class").split())
            self.assertEqual("rect", local(page.el.tag))

    def test_a_page_is_twice_as_wide_as_a_sticky_and_a_screen_named_by_a_view_stays_one_sticky_wide(self):
        svg = self.draw({"eventmodel": 1, "title": "Reuse", "slices": [
            stateChange("Make", event="Done", screen=dict(self.SCREEN)),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid", "on": ["Done"]},
             "screen": "Checkout"},
            {"name": "Browse", "type": "stateView", "readmodel": {"name": "Paid", "on": ["Done"]},
             "screen": {"name": "Receipts", "to": "Staff"}},
            stateChange("Pay", command="Pay order", event="Paid", stream="Pay", screen="Checkout",
                        action="Tap to pay")]})
        screens = {svg.slice_of(c): c for c in svg.cells if c.kind == "screen"}

        self.assertEqual([0, 1, 2, 3], sorted(screens))
        with self.subTest("the screen a stateChange slice defines is a page"):
            self.assertEqual(300, screens[0].w)
        with self.subTest("the screen a view names is a plain box"):
            self.assertEqual((150, True), (screens[1].w, screens[1].ref))
        with self.subTest("the screen a view defines is a page"):
            self.assertEqual(300, screens[2].w)
        with self.subTest("the screen a stateChange slice names is a page"):
            self.assertEqual((300, True), (screens[3].w, screens[3].ref))
        with self.subTest("every other box is a sticky wide"):
            self.assertEqual({150}, {c.w for c in svg.cells if c.kind != "screen"})

    def test_a_column_holding_a_page_is_wider_by_exactly_the_extra_width_than_with_a_plain_box_in_its_place(self):
        def widths(shown_screen, defined_screen):
            svg = self.draw({"eventmodel": 1, "title": "Width", "slices": [
                stateChange("Define", command="Define it", event="Defined", stream="Def", screen={"name": defined_screen, "to": "Staff"}),
                {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid", "on": ["Defined"]},
                 "screen": shown_screen},
                stateChange("Make", event="Done")]})
            index = svg.column_heads().index("Show")
            left, right = svg.column_bounds(index)
            return right - left

        page = widths({"name": "Checkout", "to": "Staff"}, "Other")
        plain = widths("Checkout", "Checkout")

        self.assertEqual(render.SCREEN_W - render.W, page - plain)

    def test_the_example_draws_the_action_on_the_card_that_has_one(self):
        buttons = [t.s for t in drawn("example").svg.texts if "em-wf-btn" in t.classes]

        self.assertEqual(["Ring up order", "Tap to pay"], buttons)

    def test_no_picture_carries_the_old_wireframe_bar(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assertNotIn("em-wf-bar", drawn(key).text)

    def test_no_picture_carries_the_old_wireframe_hairline(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assertNotIn("em-wf-rule", drawn(key).text)

    def test_the_button_words_are_painted_with_the_em_button_text_token_over_the_em_button_fill_token_in_every_scheme(self):
        for key in SUBJECTS:
            with self.subTest(key):
                painted = effective(Css(drawn(key).svg.style()))
                for scheme, rules in painted.items():
                    with self.subTest(scheme):
                        shade = scheme != "light"
                        self.assertEqual(("em-button-text", "#ffffff"), fallback_of(rules["em-wf-btn"]["fill"]))
                        self.assertEqual(("em-button-fill", ("#2468c4", "#2a6dc9")[shade]),
                                         fallback_of(rules["em-wf-button"]["fill"]))


class AddressPillTest(RenderCase):
    def test_the_address_pill_is_painted_with_the_em_paper_token_of_the_page_and_is_lighter_than_the_title_bar_behind_it_in_every_scheme(self):
        for key in SUBJECTS:
            with self.subTest(key):
                for scheme, rules in effective(Css(drawn(key).svg.style())).items():
                    with self.subTest(scheme):
                        shade = scheme != "light"
                        pill, page, bar = (fallback_of(rules[c]["fill"]) for c in ("em-wf-address", "em-screen", "em-wf-title"))
                        self.assertEqual(("em-paper", ("#ffffff", "#34342f")[shade]), pill)
                        self.assertEqual(page, pill)
                        self.assertGreater(contrast(pill[1], "#000000"), contrast(bar[1], "#000000"),
                                           f"--{pill[0]} {pill[1]} is not lighter than --{bar[0]} {bar[1]}")


class AddressTest(unittest.TestCase):
    ROOM = render.SCREEN_IN - render.DOTS_W - 14
    LONG = "Checkout and confirm the card payment and receipt printing now"

    def test_a_slug_that_fits_is_the_one_line_unchanged_in_the_url_class_at_size_11(self):
        for name in ("Checkout", "Card terminal page", "", "x" * 20):
            with self.subTest(name):
                self.assertEqual([(render.slug(name), "em-wf-url", 11, render.LH[11])], render.address(name))

    def test_a_slug_exactly_as_wide_as_the_room_is_not_cut(self):
        name = "m" * next(n for n in range(1, 200) if render.measure("m" * (n + 1), 11) > self.ROOM)
        self.assertLessEqual(render.measure(name, 11), self.ROOM)
        self.assertEqual(name, render.address(name)[0][0])

    def test_a_slug_wider_than_the_room_is_cut_to_a_start_of_itself_closed_by_an_ellipsis_and_fits(self):
        for name in (self.LONG, "Antidisestablishmentarianism" * 3, "x" * 100):
            with self.subTest(name[:30]):
                (text, cls, size, height), = render.address(name)
                slug = render.slug(name)
                self.assertGreater(render.measure(slug, 11), self.ROOM)
                self.assertEqual(("em-wf-url", 11, render.LH[11]), (cls, size, height))
                self.assertTrue(text.endswith("…"), text)
                self.assertTrue(slug.startswith(text[:-1]), f"{text!r} is not the start of {slug!r}")
                self.assertLessEqual(render.measure(text, 11), self.ROOM)
                self.assertEqual("…", text[-1])
                self.assertNotIn("…", text[:-1])

    def test_it_keeps_as_much_of_the_slug_as_fits(self):
        for name in (self.LONG, "Antidisestablishmentarianism" * 3, "x" * 100):
            with self.subTest(name[:30]):
                text = render.address(name)[0][0]
                slug = render.slug(name)
                kept = text[:-1]
                self.assertGreater(render.measure(slug[:len(kept) + 1] + "…", 11), self.ROOM)

    def test_a_cut_that_lands_after_a_dash_drops_the_dash_before_the_ellipsis_but_keeps_the_rest(self):
        def widest_cut(slug):
            return max(k for k in range(len(slug) + 1) if render.measure(slug[:k] + "…", 11) <= self.ROOM)

        lead = next(n for n in range(1, 100)
                    if (slug := render.slug("x" * n + " " + "y" * 60))[widest_cut(slug) - 1] == "-")

        text = render.address("x" * lead + " " + "y" * 60)[0][0]

        self.assertEqual("x" * lead + "…", text)


class SlugTest(unittest.TestCase):
    def test_a_name_becomes_its_address_in_lower_case_without_a_last_word_page_or_screen(self):
        cases = {
            "final page dropped": ("Order page", "order"),
            "final screen dropped": ("Checkout screen", "checkout"),
            "case-insensitive": ("Order PAGE", "order"),
            "only one final word dropped": ("Order page screen", "order-page"),
            "a page word that is not last stays": ("Page order", "page-order"),
            "a one word name Page is kept": ("Page", "page"),
            "a one word name Screen is kept": ("Screen", "screen"),
            "a plain name is lower cased": ("Checkout", "checkout"),
            "several words are joined by a dash": ("Card terminal", "card-terminal"),
        }
        for label, (name, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(expected, render.slug(name))

    def test_every_run_of_punctuation_and_space_collapses_into_one_dash_and_none_leads_or_trails(self):
        cases = {
            "a run of punctuation": ("Tip -- prompt", "tip-prompt"),
            "an ampersand between spaces": ("Fish & chips", "fish-chips"),
            "mixed separators": ("a / b_c.d", "a-b-c-d"),
            "leading and trailing punctuation": ("  (Refund) list?? ", "refund-list"),
            "only punctuation around one word": ("!!!Refunds!!!", "refunds"),
            "digits are kept": ("Step 2: pay", "step-2-pay"),
            "punctuation before the dropped word": ("Order, page", "order"),
            "a final page with a full stop": ("Order page.", "order"),
            "a final page with a colon": ("Order page:", "order"),
            "a final screen with punctuation": ("Checkout screen!", "checkout"),
            "a final page in brackets": ("Order (page)", "order"),
            "a one word name Page with a full stop is kept": ("Page.", "page"),
            "a one word name Screen with punctuation is kept": ("(Screen)", "screen"),
            "a page word with punctuation that is not last stays": ("Page: order", "page-order"),
            "a last word that only contains page stays": ("Order pages.", "order-pages"),
        }
        for label, (name, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(expected, render.slug(name))

    def test_letters_outside_ascii_are_kept(self):
        for name, expected in (("Café résumé", "café-résumé"), ("Größe wählen", "größe-wählen"), ("注文 画面", "注文-画面")):
            with self.subTest(name):
                self.assertEqual(expected, render.slug(name))


# ----------------------------------------------------------------------------- standalone and inlined


class StandaloneTest(RenderCase):
    def test_without_the_svg_namespace_declaration_no_url_is_left_in_the_file(self):
        """A standalone SVG needs xmlns on the root and the plan-page renderer strips it when it inlines
        the picture, so the one declaration is the only place a URL may appear."""
        for key in SUBJECTS:
            with self.subTest(key):
                text = drawn(key).text
                declaration = 'xmlns="http://www.w3.org/2000/svg"'
                with self.subTest("the root declares the namespace once"):
                    self.assertEqual(1, text.count(declaration))
                    self.assertEqual(1, text.count("http://www.w3.org/2000/svg"))
                with self.subTest("nothing else points at a web address"):
                    stripped = text.replace(declaration, "", 1)
                    self.assertNotIn("http", stripped)

    def test_the_root_scales_to_its_container_and_is_labelled_by_a_title_and_a_description(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                root = result.svg.root
                with self.subTest("a viewBox of four numbers and no width or height"):
                    self.assertEqual(4, len(root.get("viewBox").split()))
                    self.assertTrue(all(re.fullmatch(r"-?\d+(\.\d+)?", v) for v in root.get("viewBox").split()))
                    self.assertIsNone(root.get("width"))
                    self.assertIsNone(root.get("height"))
                with self.subTest("it is a group, since an image would hide the stickies that are buttons"):
                    self.assertEqual("group", root.get("role"))
                with self.subTest("aria-labelledby names a title and a description that exist"):
                    names = root.get("aria-labelledby").split()
                    self.assertEqual(2, len(names))
                    tags = {e.get("id"): local(e.tag) for e in root.iter() if e.get("id")}
                    self.assertEqual({"title", "desc"}, {tags.get(n) for n in names})
                with self.subTest("the title element holds the model title"):
                    self.assertEqual(result.data["title"], root.find("{http://www.w3.org/2000/svg}title").text)

    def test_every_id_starts_with_the_normalised_model_title_and_the_arrows_use_the_marker(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                prefix = model.ident(result.data["title"])
                ids = result.svg.ids()
                with self.subTest("ids carry the prefix"):
                    self.assertTrue(ids)
                    self.assertEqual([], [i for i in ids if not i.startswith(prefix)])
                with self.subTest("ids are unique"):
                    self.assertEqual(len(ids), len(set(ids)))
                with self.subTest("every edge points at the marker"):
                    marker = next(e.get("id") for e in result.svg.root.iter() if local(e.tag) == "marker")
                    self.assertEqual({f"url(#{marker})"}, {e.get("marker-end") for e in result.svg.edges})

    def test_three_models_with_different_titles_inlined_in_one_page_share_no_id(self):
        sets = {key: set(drawn(key).svg.ids()) for key in SUBJECTS}
        keys = list(sets)
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                with self.subTest(f"{a} and {b}"):
                    self.assertEqual(set(), sets[a] & sets[b])


class CommittedExampleTest(unittest.TestCase):
    def test_the_committed_picture_is_what_the_renderer_draws_for_the_example_today(self):
        fresh = drawn("example").bytes

        self.assertEqual(
            COMMITTED.read_bytes(), fresh,
            f"{COMMITTED.relative_to(REPO)} is stale. Rerun the Draw step of skills/event-model/SKILL.md, "
            "python3 skills/event-model/scripts/render.py skills/event-model/examples/order-coffee.eventmodel.yml "
            "and commit the result.")

    def test_the_committed_scenario_picture_is_what_the_renderer_draws_for_the_example_today(self):
        fresh = drawn("example").grid_bytes

        self.assertTrue(fresh)
        self.assertEqual(
            COMMITTED_SCENARIOS.read_bytes(), fresh,
            f"{COMMITTED_SCENARIOS.relative_to(REPO)} is stale. Rerun the Draw step of skills/event-model/SKILL.md "
            "and commit both pictures.")


# ----------------------------------------------------------------------------- the scenario grid


class Sticky:
    def __init__(self, rect):
        self.rect = rect
        self.cls = rect.get("class")
        self.x = float(rect.get("x"))
        self.texts = []
        self.badge = self.band = self.letter = None

    @property
    def lines(self):
        return [t.text or "" for t in self.texts]

    @property
    def xs(self):
        return [float(t.get("x")) for t in self.texts]


class Grid:
    """The scenario picture as a reader sees it, its slice groups, their rows and each row's stickies by column."""

    def __init__(self, text):
        self.text = text
        self.root = ET.fromstring(text)
        self.group = next(el for el in self.root if local(el.tag) == "g" and el.get("class") == SCENARIOS_GROUP)
        labels = [el for el in self.group if local(el.tag) == "text" and el.get("class") == "em-lane-label"]
        self.column_x = {el.text: float(el.get("x")) for el in labels}
        self.slices = [el for el in self.group if el.get("class") == SLICE_SCENARIOS_GROUP]

    def rows(self, slice_el):
        return [el for el in slice_el if el.get("class") == SCENARIO_ROW]

    def slice(self, name):
        return next(el for el in self.slices if el.get("data-slice") == name)

    def row(self, slice_name, index):
        return self.rows(self.slice(slice_name))[index]

    def cells(self, row):
        """The row's name lines and per column the stickies in it, top to bottom."""
        name, stickies = [], []
        for el in row:
            tag = local(el.tag)
            if tag == "rect" and el.get("class") == "em-badge":
                stickies[-1].badge = el
            elif tag == "path" and el.get("class") == "em-event-band":
                stickies[-1].band = el
            elif tag == "text" and el.get("class") == BADGE_TEXT:
                stickies[-1].letter = el.text
            elif tag == "rect":
                stickies.append(Sticky(el))
            elif tag == "text":
                (stickies[-1].texts if stickies else name).append(el)
        columns = {label: [] for label in self.column_x}
        for s in stickies:
            label = max((x, label) for label, x in self.column_x.items() if x <= s.x)[1]
            columns[label].append(s)
        return norm(" ".join(t.text or "" for t in name)), columns


def offers_model():
    """Three slices: a stateChange with three scenarios, a stateView with one, a stateChange with none."""
    many = {f"field {word}": n for n, word in enumerate(
        ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven"), 1)}
    long_notes = {f"note {word}": " ".join(["words that keep the line going"] * 3) for word in ("one", "two", "three", "four")}
    return {"eventmodel": 1, "title": "Lot offers", "slices": [
        {"name": "Make an offer", "type": "stateChange",
         "screen": {"name": "Offer screen", "to": "Driver"}, "command": {"name": "Make offer"},
         "events": [{"name": "Offer made", "stream": "Offers"}, {"name": "Driver told", "stream": "Offers"}],
         "scenarios": [
             {"name": "An offer is made", "given": ["Offer made", {"Driver told": {"driver": 3}}],
              "then": [{"Offer made": {"offers": [{"offer": 7, "driver account": 12}]}}, "Driver told"]},
             {"name": "A closed lot is refused", "when": {"Make offer": {"lot": 9}},
              "then": {"error": "The lot is closed"}},
             {"name": "A crowded offer", "given": [{"Offer made": many}, {"Driver told": long_notes}],
              "when": "Make offer", "then": ["Offer made"]}]},
        {"name": "Show the offers", "type": "stateView",
         "readmodel": {"name": "Open offers", "on": ["Offer made"]},
         "screen": {"name": "Offer list", "to": "Driver"},
         "scenarios": [{"name": "One open offer", "given": ["Offer made"], "then": {"open": 1}}]},
        stateChange("Close the lot", command="Close lot", event="Lot closed", stream="Lots",
                    screen={"name": "Lot screen", "to": "Driver"}),
    ]}


class ScenarioGridTest(RenderCase):
    """The second picture render.py writes, one row per scenario under a heading per slice."""

    def render_offers(self):
        path = self.write_model(offers_model())
        out = self.tmp / "drawn.svg"
        run = run_render(path, "-o", out)
        self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout)
        return run, out, Grid(render.scenarios_out(out).read_text(encoding="utf-8"))

    @functools.cached_property
    def offers(self):
        return self.render_offers()

    def test_the_lines_report_both_pictures_and_the_scenario_count(self):
        run, out, _ = self.offers
        self.assertEqual([f"wrote: {out}: 3 slices, 4 lanes",
                          f"wrote: {self.tmp / 'drawn.scenarios.svg'}: 4 scenarios"], run.lines)

    def test_each_slice_has_its_group_in_model_order_holding_one_row_per_scenario(self):
        data = offers_model()
        _, _, grid = self.offers
        self.assertEqual([s["name"] for s in data["slices"]], [el.get("data-slice") for el in grid.slices])
        self.assertEqual([len(s.get("scenarios", [])) for s in data["slices"]],
                         [len(grid.rows(el)) for el in grid.slices])
        for slice_data in data["slices"]:
            for i, sc in enumerate(slice_data.get("scenarios", [])):
                with self.subTest(sc["name"]):
                    self.assertEqual(sc["name"], grid.cells(grid.row(slice_data["name"], i))[0])

    def test_the_column_headings_are_given_when_then_once(self):
        _, _, grid = self.offers
        self.assertEqual(["Given", "When", "Then"], list(grid.column_x))
        self.assertEqual(sorted(grid.column_x.values()), list(grid.column_x.values()))

    def test_every_given_and_then_entry_is_one_event_sticky_whose_first_line_is_the_event_name(self):
        data = offers_model()
        _, _, grid = self.offers
        for slice_data in data["slices"]:
            for i, sc in enumerate(slice_data.get("scenarios", [])):
                _, columns = grid.cells(grid.row(slice_data["name"], i))
                expected_given = [render.entry(e)[0] for e in sc.get("given", [])]
                with self.subTest(sc["name"], column="Given"):
                    self.assertEqual(["em-event em-event-made"] * len(expected_given), [s.cls for s in columns["Given"]])
                    self.assertEqual(expected_given, [s.lines[0] for s in columns["Given"]])
                if isinstance(sc["then"], list):
                    expected_then = [render.entry(e)[0] for e in sc["then"]]
                    with self.subTest(sc["name"], column="Then"):
                        self.assertEqual(["em-event em-event-made"] * len(expected_then), [s.cls for s in columns["Then"]])
                        self.assertEqual(expected_then, [s.lines[0] for s in columns["Then"]])

    def test_an_error_then_is_one_error_sticky_with_its_text(self):
        _, _, grid = self.offers
        _, columns = grid.cells(grid.row("Make an offer", 1))
        self.assertEqual([("em-error", "The lot is closed")], [(s.cls, norm(" ".join(s.lines))) for s in columns["Then"]])

    def test_a_when_with_data_lists_its_data_under_the_command_name(self):
        _, _, grid = self.offers
        _, columns = grid.cells(grid.row("Make an offer", 1))
        self.assertEqual([("em-command", ["Make offer", "lot: 9"])], [(s.cls, s.lines) for s in columns["When"]])

    def test_a_row_without_when_draws_the_slice_command_by_name(self):
        _, _, grid = self.offers
        _, columns = grid.cells(grid.row("Make an offer", 0))
        self.assertEqual([("em-command", ["Make offer"])], [(s.cls, s.lines) for s in columns["When"]])

    def test_a_state_view_row_has_no_when_and_ends_in_its_read_model_with_the_answer(self):
        _, _, grid = self.offers
        _, columns = grid.cells(grid.row("Show the offers", 0))
        self.assertEqual([], columns["When"])
        self.assertEqual([("em-readmodel", ["Open offers", "open: 1"])], [(s.cls, s.lines) for s in columns["Then"]])

    def test_a_nested_then_flattens_as_yaml_writes_it_each_level_further_in(self):
        _, _, grid = self.offers
        _, columns = grid.cells(grid.row("Make an offer", 0))
        offer = columns["Then"][0]
        self.assertEqual(["Offer made", "offers:", "- offer: 7"], offer.lines[:3])
        with self.subTest("the item's second key is its own entry, wrapped at its indent"):
            self.assertEqual("driver account: 12", norm(" ".join(offer.lines[3:])))
            self.assertEqual(1, len(set(offer.xs[3:])))
        name_x, key_x, item_x, rest_x = offer.xs[:4]
        with self.subTest("the key sits at the name's indent and each level goes one step further in"):
            self.assertEqual(name_x, key_x)
            self.assertLess(key_x, item_x)
            self.assertLess(item_x, rest_x)
            self.assertEqual(item_x - key_x, rest_x - item_x)
        with self.subTest("a given map entry is one key: value line"):
            self.assertEqual(["Driver told", "driver: 3"], columns["Given"][1].lines)

    def test_flatten_puts_a_map_items_first_key_on_its_dash_and_the_rest_one_step_further_in(self):
        self.assertEqual([(0, "offers:"), (1, "- offer: 7"), (2, "driver account: 12"), (1, "- plain")],
                         render.flatten({"offers": [{"offer": 7, "driver account": 12}, "plain"]}))
        self.assertEqual([(0, "outer:"), (1, "inner: 1")], render.flatten({"outer": {"inner": 1}}))

    def test_a_sticky_past_eight_lines_ends_in_more_counting_the_entries_left_out(self):
        _, _, grid = self.offers
        _, columns = grid.cells(grid.row("Make an offer", 2))
        many, notes = columns["Given"]
        with self.subTest("eleven one-line entries show seven under the name and count four left out"):
            self.assertEqual(["Offer made"] + [f"field {w}: {n}" for n, w in enumerate(
                ("one", "two", "three", "four", "five", "six", "seven"), 1)] + ["+4 more"], many.lines)
        with self.subTest("wrapped entries count once each, not per wrapped line"):
            shown = [line for line in notes.lines if line.startswith("note ")]
            self.assertGreater(len(notes.lines) - 2, len(shown), "no shown entry wrapped, the case proves nothing")
            self.assertLessEqual(len(notes.lines), render.STICKY_LINES + 1)
            self.assertEqual(f"+{4 - len(shown)} more", notes.lines[-1])
            self.assertLess(len(shown), 4)

    def test_a_name_past_the_cap_counts_its_hidden_name_lines_and_every_data_entry(self):
        name = " ".join(["Averyveryverylongword"] * 40)
        names = render.block(name, "em-name", 14, render.TEXT_W)
        self.assertGreater(len(names), render.STICKY_LINES, "the name does not pass the cap, the case proves nothing")

        _, lines, _ = render.sticky("event", name, {"a": 1, "b": {"c": 2}})

        self.assertEqual(render.STICKY_LINES + 1, len(lines))
        self.assertEqual(f"+{len(names) - render.STICKY_LINES + 3} more", lines[-1][1])

    def test_no_sticky_holds_more_than_eight_lines_and_the_more_line(self):
        _, _, grid = self.offers
        for el in grid.slices:
            for row in grid.rows(el):
                for column, stickies in grid.cells(row)[1].items():
                    for s in stickies:
                        with self.subTest(el.get("data-slice"), column=column, first=s.lines[0]):
                            self.assertLessEqual(len(s.lines), render.STICKY_LINES + (s.lines[-1].endswith(" more")))

    def test_a_slice_without_scenarios_has_its_heading_and_no_row(self):
        _, _, grid = self.offers
        self.assertEqual([], grid.rows(grid.slice("Close the lot")))

    def test_a_model_without_scenarios_says_0_scenarios_and_draws_every_slice_heading(self):
        path = self.write_model({"eventmodel": 1, "title": "Quiet", "slices": [
            stateChange("Open", command="Open it", event="Opened"), stateChange("Shut", command="Shut it", event="Shut")]})
        out = self.tmp / "drawn.svg"

        run = run_render(path, "-o", out)

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertEqual(f"wrote: {self.tmp / 'drawn.scenarios.svg'}: 0 scenarios", run.lines[1])
        grid = Grid((self.tmp / "drawn.scenarios.svg").read_text(encoding="utf-8"))
        self.assertEqual([("Open", 0), ("Shut", 0)], [(el.get("data-slice"), len(grid.rows(el))) for el in grid.slices])

    def assert_root_group(self, text, cls, title):
        root = ET.fromstring(text)
        kids = [(local(el.tag), el.get("class")) for el in root]
        groups = [i for i, (tag, c) in enumerate(kids) if tag == "g"]
        with self.subTest(cls, check="one root group, after the title, desc, defs and style the svg holds"):
            self.assertEqual(1, len(groups))
            self.assertEqual(cls, kids[groups[0]][1])
            head = [tag for tag, _ in kids[:groups[0]]]
            self.assertEqual(["title", "desc"], head[:2])
            self.assertTrue(set(head) <= {"title", "desc", "defs", "style"}, head)
            self.assertEqual(groups[0], len(kids) - 1)
        with self.subTest(cls, check="data-name is the title"):
            self.assertEqual(title, root[groups[0]].get("data-name"))
            self.assertEqual(title, root[0].text)

    def test_both_pictures_carry_their_root_group_with_data_name_after_title_and_desc(self):
        _, out, grid = self.offers
        self.assert_root_group(out.read_text(encoding="utf-8"), FLOW_GROUP, "Lot offers")
        self.assert_root_group(grid.text, SCENARIOS_GROUP, "Lot offers")

    def test_data_name_escapes_the_title(self):
        data = {"eventmodel": 1, "title": 'Tea & "cakes" <today>', "slices": [stateChange("Open")]}
        out_text = self.draw(data).text
        grid = Grid((self.tmp / "drawn.scenarios.svg").read_text(encoding="utf-8"))
        self.assertEqual(data["title"], ET.fromstring(out_text).find(f"{{{SVG_NS}}}g").get("data-name"))
        self.assertEqual(data["title"], grid.group.get("data-name"))

    def test_a_tab_lf_or_cr_in_a_name_reads_back_from_data_name_and_data_slice_as_written(self):
        data = {"eventmodel": 1, "title": "Tea\tand\ncakes\rtoday",
                "slices": [stateChange("Pay\tby card"), stateChange("Print\nthe\rreceipt", command="Print it", event="Printed")]}
        out_text = self.draw(data).text
        grid = Grid((self.tmp / "drawn.scenarios.svg").read_text(encoding="utf-8"))
        self.assertEqual(data["title"], ET.fromstring(out_text).find(f"{{{SVG_NS}}}g").get("data-name"))
        self.assertEqual(data["title"], grid.group.get("data-name"))
        self.assertEqual(["Pay\tby card", "Print\nthe\rreceipt"],
                         [g.get("data-slice") for g in grid.root.iter() if g.get("data-slice") is not None])

    def test_every_id_in_the_scenario_picture_starts_with_the_title_id_and_scenarios(self):
        _, out, grid = self.offers
        ids = [el.get("id") for el in grid.root.iter() if el.get("id") is not None]
        self.assertTrue(ids)
        self.assertEqual([], [i for i in ids if not i.startswith("lot-offers-scenarios-")])
        with self.subTest("no id is shared with the model picture"):
            model_ids = {el.get("id") for el in ET.fromstring(out.read_text(encoding="utf-8")).iter()}
            self.assertEqual(set(), set(ids) & model_ids)
        with self.subTest("aria-labelledby names ids the picture holds"):
            self.assertTrue(set(grid.root.get("aria-labelledby").split()) <= set(ids))

    def test_every_class_in_the_scenario_picture_has_a_rule_or_is_structural(self):
        _, _, grid = self.offers
        style = next(el.text for el in grid.root if local(el.tag) == "style")
        css = Css(style)
        used = {c for e in grid.root.iter() for c in e.get("class", "").split()}
        self.assertIn("em-error", used)
        self.assertEqual(set(), used - STRUCTURAL - set(css.base_by_class()))


def classed_model():
    """A slice with a domain event, an integration event and one named only in the model, an error scenario
    and a view, so the grid draws the legend rows of every kind its scenarios can hold."""
    return {"eventmodel": 1, "title": "Pay for an order", "slices": [
        {**classed_slice(), "scenarios": [
            {"name": "A paid order is confirmed", "given": ["Order paid"],
             "then": ["Payment confirmed", "Receipt requested"]},
            {"name": "A declined card", "when": {"Pay order": {"card": "declined"}},
             "then": {"error": "The card is declined"}}]},
        {"name": "Show unpaid orders", "type": "stateView",
         "readmodel": {"name": "Unpaid orders", "on": ["Order paid"]}, "screen": {"name": "Till", "to": "Barista"},
         "scenarios": [{"name": "One unpaid order", "given": ["Order paid"], "then": {"open": 1}}]}]}


def grid_events(grid, slice_name, index):
    """The event stickies of one row as (Given ones, Then ones)."""
    columns = grid.cells(grid.row(slice_name, index))[1]
    return columns["Given"], columns["Then"]


def class_line(sticky):
    """The class lines of a grid sticky, joined."""
    return "".join(t.text for t in sticky.texts if t.get("class") == "em-sub")


def look_of_sticky(sticky):
    return (sticky.cls, sticky.letter, sticky.band is not None)


class EventLooksInGridTest(RenderCase):
    """The scenario grid draws each given and then event as its definition is drawn in the model picture."""

    def grid_of(self, data):
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"
        run = run_render(path, "-o", out)
        self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout)
        return Grid(render.scenarios_out(out).read_text(encoding="utf-8"))

    def test_a_given_and_a_then_event_take_the_look_of_their_definition(self):
        grid = self.grid_of(classed_model())

        given, then = grid_events(grid, "Pay by card", 0)

        self.assertEqual([("em-event", "D", False)], [look_of_sticky(s) for s in given])
        self.assertEqual([("em-event", "I", True), ("em-event em-event-made", None, False)],
                         [look_of_sticky(s) for s in then])
        with self.subTest("the class sits under the name and a made-up event has none"):
            self.assertEqual("OrderPaidEvent", class_line(given[0]))
            self.assertEqual("PaymentConfirmedIntegrationEvent", class_line(then[0]))
            self.assertEqual("", class_line(then[1]))
            self.assertEqual("Receipt requested", " ".join(then[1].lines))

    def test_the_badge_and_the_band_sit_on_the_sticky_the_way_the_model_picture_draws_them(self):
        grid = self.grid_of(classed_model())
        _, then = grid_events(grid, "Pay by card", 0)
        sticky = then[0]
        x, y = float(sticky.rect.get("x")), float(sticky.rect.get("y"))
        w, h = float(sticky.rect.get("width")), float(sticky.rect.get("height"))

        self.assertEqual((x + w - render.BADGE_IN - render.BADGE, y + render.BADGE_IN),
                         (float(sticky.badge.get("x")), float(sticky.badge.get("y"))))
        self.assertTrue(sticky.band.get("d").startswith(f"M{x:g} {y + h - render.BAND:g}H{x + w:g}V"), sticky.band.get("d"))

    def test_an_event_found_nowhere_keeps_the_plain_event_look_and_the_plain_legend_row(self):
        m, flow = flow_args(classed_model())

        svg, _ = render.render_scenarios_svg(flow, "pay", {})

        grid = Grid(svg)
        given, then = grid_events(grid, "Pay by card", 0)
        self.assertEqual([("em-event", None, False)] * 3, [look_of_sticky(s) for s in given + then])
        self.assertEqual(["Event"], [t.text for t in grid.root.iter(f"{{{SVG_NS}}}text")
                                      if t.get("class") == "em-note" and "vent" in t.text])

    def test_without_definitions_given_the_grid_looks_the_events_up_in_the_flow_it_draws(self):
        _, flow = flow_args(classed_model())

        grid = Grid(render.render_scenarios_svg(flow, "pay")[0])

        _, then = grid_events(grid, "Pay by card", 0)
        self.assertEqual([("em-event", "I", True), ("em-event em-event-made", None, False)],
                         [look_of_sticky(s) for s in then])

    def test_an_event_defined_in_another_flow_is_found_by_name_across_the_model(self):
        data = {"eventmodel": 1, "title": "Pay for an order", "flows": [
            {"name": "Take payment", "slices": [classed_slice()]},
            {"name": "Print receipts", "slices": [
                {"name": "Print the receipt", "type": "automation",
                 "automation": {"name": "Receipt printer", "on": ["Payment confirmed"]},
                 "command": {"name": "Print receipt"}, "events": [{"name": "Receipt printed", "stream": "Receipts"}],
                 "scenarios": [{"name": "A confirmed payment prints", "given": ["Payment confirmed"],
                                "then": ["Receipt printed"]}]}]}]}
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"
        run = run_render(path, "-o", out)
        self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout)
        flow = model.Model(data).flows()[1]

        grid = Grid(render.scenarios_out(self.tmp / f"drawn.{flow.id}.svg").read_text(encoding="utf-8"))

        given, then = grid_events(grid, "Print the receipt", 0)
        self.assertEqual([("em-event", "I", True)], [look_of_sticky(s) for s in given])
        self.assertEqual([("em-event em-event-made", None, False)], [look_of_sticky(s) for s in then])

    def test_the_legend_has_a_row_only_for_the_looks_the_scenarios_draw(self):
        cases = {"all three": (classed_model(), ["Domain event", "Integration event", "Event named only in this model"]),
                 "made up only": (offers_model(), ["Event named only in this model"])}
        for label, (data, expected) in cases.items():
            with self.subTest(label):
                grid = self.grid_of(data)
                self.assertEqual(expected, [t.text for t in grid.root.iter(f"{{{SVG_NS}}}text")
                                            if t.get("class") == "em-note" and "vent" in t.text])

    def test_the_slice_bands_and_lines_span_the_picture_when_the_legend_is_wider_than_the_grid(self):
        grid = self.grid_of(classed_model())
        width = float(grid.root.get("viewBox").split()[2])
        grid_width = render.GRID_PAD + render.SC_NAME_W + render.GRID_GAP + 3 * (render.W + render.GRID_GAP) - render.GRID_GAP + render.GRID_PAD
        self.assertGreater(width, grid_width, "the legend is not wider than the grid, the case proves nothing")
        bands = [el for el in grid.root.iter(f"{{{SVG_NS}}}rect") if el.get("class") == "em-lane-b"]
        lines = [el for el in grid.root.iter(f"{{{SVG_NS}}}line") if el.get("class") == "em-sep"]
        self.assertEqual(len(grid.slices), len(bands))
        self.assertEqual({width}, {float(el.get("width")) for el in bands})
        self.assertEqual({width}, {float(el.get("x2")) for el in lines})

    def test_a_sticky_reports_the_look_of_its_event_and_none_without_a_definition(self):
        event = {"name": "Payment confirmed", "class": "PaymentConfirmedIntegrationEvent"}

        self.assertEqual(["integration", "domain", "made", None],
                         [render.sticky("event", "x", None, e)[2]
                          for e in (event, {"name": "x", "class": "XEvent"}, {"name": "x"})]
                         + [render.sticky("event", "x")[2]])

    def test_a_sticky_shows_the_class_under_the_name(self):
        event = {"name": "Payment confirmed", "class": "PaymentConfirmedIntegrationEvent"}

        _, lines, _ = render.sticky("event", "Payment confirmed", None, event)

        self.assertEqual("Payment confirmed", " ".join(line[1] for line in lines if line[2] == "em-name"))
        self.assertEqual("PaymentConfirmedIntegrationEvent", "".join(line[1] for line in lines if line[2] == "em-sub"))


class ScenarioTargetTest(RenderCase):
    """Both pictures are checked before either is written, and a failed write leaves neither changed."""

    def setUp(self):
        super().setUp()
        self.path = self.write_model(offers_model())
        self.out = self.tmp / "pic.svg"
        self.grid = self.tmp / "pic.scenarios.svg"

    def test_a_symlink_at_the_scenario_path_is_refused_and_neither_picture_is_written(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "precious.txt"
        target.write_bytes(b"keep me")
        try:
            self.grid.symlink_to(target)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"cannot create a symlink here: {error}")

        run = run_render(self.path, "-o", self.out)

        self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        self.assertIn(f"{self.grid}: cannot write: refusing to write through a symbolic link", run.stderr)
        self.assertEqual("", run.stdout)
        self.assertEqual(sorted([self.path.name, self.grid.name]), self.listing())
        self.assertEqual(b"keep me", target.read_bytes())

    def test_a_directory_at_the_scenario_path_is_refused_and_the_model_picture_is_left_as_it_was(self):
        picture = render.default_out(self.path)
        grid = render.scenarios_out(picture)
        self.assertEqual(f"{self.path.name.removesuffix('.eventmodel.yml')}.eventmodel.scenarios.svg", grid.name)
        picture.write_bytes(b"the old picture")
        grid.mkdir()

        run = run_render(self.path)

        self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        self.assertIn(f"{grid}: cannot write: refusing to overwrite what is not a regular file", run.stderr)
        self.assertEqual("", run.stdout)
        self.assertEqual(b"the old picture", picture.read_bytes())
        self.assertEqual([], list(grid.iterdir()))
        self.assertEqual(sorted([self.path.name, picture.name, grid.name]), self.listing())

    def test_a_scenario_path_that_is_the_model_is_refused_and_neither_picture_is_written(self):
        model_path = self.tmp / "pic.scenarios.svg"
        self.path.rename(model_path)
        before = model_path.read_bytes()

        run = run_render(model_path, "-o", self.out)

        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertIn(f"{model_path}: refusing to overwrite the model with its picture", run.stderr)
        self.assertEqual("", run.stdout)
        self.assertEqual([model_path.name], self.listing())
        self.assertEqual(before, model_path.read_bytes())

    def test_a_model_path_refusal_also_keeps_the_scenario_picture_from_being_written(self):
        before = self.path.read_bytes()

        run = run_render(self.path, "-o", self.path)

        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertEqual([self.path.name], self.listing())
        self.assertEqual(before, self.path.read_bytes())

    def test_a_scenario_picture_that_cannot_be_staged_leaves_both_old_pictures_and_no_temporary_file(self):
        self.out.write_bytes(b"old model picture")
        self.grid.write_bytes(b"old scenario picture")
        real, calls = render.stage, []

        def failing_second(out, data):
            calls.append(out)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real(out, data)

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(render, "stage", failing_second), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = render.main([str(self.path), "-o", str(self.out)])

        with self.subTest("exit 2 naming the scenario picture and no wrote line"):
            self.assertEqual(2, code)
            self.assertEqual([self.out, self.grid], calls)
            self.assertEqual(f"{self.grid}: cannot write: No space left on device\n", stderr.getvalue())
            self.assertEqual("", stdout.getvalue())
        with self.subTest("both old pictures keep their bytes"):
            self.assertEqual(b"old model picture", self.out.read_bytes())
            self.assertEqual(b"old scenario picture", self.grid.read_bytes())
        with self.subTest("no temporary file is left"):
            self.assertEqual(sorted([self.path.name, self.out.name, self.grid.name]), self.listing())


# ----------------------------------------------------------------------------- arrows


def leaves_from(svg, point):
    """The boxes an arrow can start at, a box's border or the bottom of the button on the page a screen draws."""
    out = [c for c in svg.cells if c.on_border(point)]
    for button in svg.buttons:
        if point[1] == button.y + button.h and button.x <= point[0] <= button.x + button.w:
            out += [c for c in svg.cells if c.kind == "screen" and c.holds(button.x, button.y)]
    return out


def connect(case, svg):
    """Per edge path its points and the one cell its first point and the one its last point sit on."""
    out = []
    for edge in svg.edges:
        points = polyline(case, edge.get("d"))
        start = leaves_from(svg, points[0])
        end = [c for c in svg.cells if c.on_border(points[-1])]
        case.assertEqual(1, len(start), f"{edge.get('d')} does not start on exactly one box")
        case.assertEqual(1, len(end), f"{edge.get('d')} does not end on exactly one box")
        out.append((points, start[0], end[0]))
    return out


class ArrowsTest(RenderCase):
    def connections(self, svg):
        return connect(self, svg)

    def assert_arrows_join_two_different_boxes_and_carry_the_marker(self, svg):
        marker = next(e.get("id") for e in svg.root.iter() if local(e.tag) == "marker")
        for edge in svg.edges:
            self.assertEqual(f"url(#{marker})", edge.get("marker-end"))
        for points, start, end in self.connections(svg):
            self.assertIsNot(start, end)

    def assert_no_arrow_runs_through_a_box_it_does_not_connect(self, svg):
        for points, start, end in self.connections(svg):
            for seg in segments(points):
                for cell in svg.cells:
                    if cell is not start and cell is not end:
                        self.assertFalse(enters(seg, cell), f"{points} crosses {svg.name_of(cell)}")

    def in_slice(self, svg):
        """The connections that start and end in one column, the arrows between slices left out."""
        return [c for c in self.connections(svg) if svg.column_of(c[1].x) == svg.column_of(c[2].x)]

    def assert_no_arrow_leaves_the_column_it_starts_in(self, svg):
        for points, _, _ in self.in_slice(svg):
            left, right = svg.column_bounds(svg.column_of(points[0][0]))
            xs = [x for x, _ in points]
            self.assertTrue(left <= min(xs) and max(xs) <= right, f"{points} leaves {left}..{right}")

    def assert_no_arrow_runs_above_or_below_both_of_its_boxes(self, svg):
        for points, start, end in self.in_slice(svg):
            top = min(start.y, end.y) - 1
            bottom = max(start.y + start.h, end.y + end.h) + 1
            ys = [y for _, y in points]
            self.assertTrue(top <= min(ys) and max(ys) <= bottom, f"{points} leaves {top}..{bottom}")

    def assert_no_two_arrows_cross_inside_both_segments(self, svg):
        conns = self.in_slice(svg)
        for i, (a_points, _, _) in enumerate(conns):
            for b_points, _, _ in conns[i + 1:]:
                for a in segments(a_points):
                    for b in segments(b_points):
                        self.assertFalse(crosses(a, b), f"{a_points} crosses {b_points}")

    def assert_arrows_from_different_boxes_into_different_boxes_share_no_line(self, svg):
        conns = self.in_slice(svg)
        for i, (a_points, a_start, a_end) in enumerate(conns):
            for b_points, b_start, b_end in conns[i + 1:]:
                if a_start is b_start or a_end is b_end:
                    continue  # arrows leaving or entering one box may bundle
                for a in segments(a_points):
                    for b in segments(b_points):
                        self.assertFalse(shares_a_line(a, b), f"{a_points} runs along {b_points}")

    def test_every_arrow_joins_two_different_boxes_and_carries_the_marker(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_arrows_join_two_different_boxes_and_carry_the_marker(drawn(key).svg)

    def test_no_arrow_runs_through_a_box_it_does_not_connect(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_no_arrow_runs_through_a_box_it_does_not_connect(drawn(key).svg)

    def test_no_arrow_leaves_the_column_it_starts_in(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_no_arrow_leaves_the_column_it_starts_in(drawn(key).svg)

    def test_no_arrow_runs_above_or_below_both_of_its_boxes(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_no_arrow_runs_above_or_below_both_of_its_boxes(drawn(key).svg)

    def test_no_two_arrows_cross_inside_both_segments(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_no_two_arrows_cross_inside_both_segments(drawn(key).svg)

    def test_arrows_from_different_boxes_into_different_boxes_never_run_along_one_line(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_arrows_from_different_boxes_into_different_boxes_share_no_line(drawn(key).svg)

    def test_an_automation_with_two_on_events_a_readmodel_and_outputs_in_two_streams_keeps_every_arrow_clean(self):
        data = {"eventmodel": 1, "title": "Hard column", "slices": [
            stateChange("Place", command="Place order",
                        events=[{"name": "Order placed", "stream": "Orders"}, {"name": "Order paid", "stream": "Orders"}]),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Open orders", "on": ["Order placed", "Order paid"]},
             "screen": {"name": "List", "to": "Staff"}},
            {"name": "Fulfil", "type": "automation",
             "automation": {"name": "Fulfiller", "on": ["Order placed", "Order paid"]}, "readmodel": "Open orders",
             "command": {"name": "Ship it"},
             "events": [{"name": "Shipped", "stream": "Shipping"}, {"name": "Invoiced", "stream": "Billing"}]}]}
        data = one_flow_each(data)
        path = self.write_model(data)
        self.assertEqual(0, run_validate(path).returncode)

        svg = self.draw_flow(data)

        automation = next(c for c in svg.cells if c.kind == "automation")
        column = svg.column_of(automation.x)
        in_column = [c for c in svg.cells if svg.column_of(c.x) == column]
        with self.subTest("the column holds the two on events, the readmodel, the command and both outputs"):
            self.assertEqual(
                Counter([("event", True)] * 2 + [("automation", False), ("readmodel", True), ("command", False)]
                        + [("event", False)] * 2),
                Counter((c.kind, c.ref) for c in in_column))
        with self.subTest("the outputs sit in two different stream lanes"):
            lanes = svg.lane_labels()
            outputs = [c for c in in_column if c.kind == "event" and not c.ref]
            self.assertEqual({"Shipping", "Billing"},
                             {lanes[i] for c in outputs for i, b in enumerate(svg.bands) if b.y <= c.y < b.y + b.h})
        with self.subTest("every arrow joins two different boxes and carries the marker"):
            self.assert_arrows_join_two_different_boxes_and_carry_the_marker(svg)
        with self.subTest("no arrow runs through a box it does not connect"):
            self.assert_no_arrow_runs_through_a_box_it_does_not_connect(svg)
        with self.subTest("no arrow leaves the column it starts in"):
            self.assert_no_arrow_leaves_the_column_it_starts_in(svg)
        with self.subTest("no arrow runs above or below both of its boxes"):
            self.assert_no_arrow_runs_above_or_below_both_of_its_boxes(svg)
        with self.subTest("no two arrows cross inside both segments"):
            self.assert_no_two_arrows_cross_inside_both_segments(svg)
        with self.subTest("arrows from different boxes into different boxes never run along one line"):
            self.assert_arrows_from_different_boxes_into_different_boxes_share_no_line(svg)

    def trunk_of(self, svg, command, outputs):
        """The one x the arrows from the command that go down and then right into the left side of an event
        leave the command's bottom edge at. An arrow that drops straight into the top of its event is not on it."""
        starts = {points[0][0] for points, start, end in self.connections(svg)
                  if start is command and end in outputs and len(points) == 3}
        self.assertEqual(1, len(starts))
        return starts.pop()

    def column_of_command(self, svg, name):
        command = next(c for c in svg.cells if c.kind == "command" and svg.name_of(c) == name and not c.ref)
        column = [c for c in svg.cells if svg.slice_of(c) == svg.slice_of(command)]
        return command, column, [c for c in column if c.kind == "event" and c.x > command.x]

    def test_events_one_command_records_with_nothing_to_clear_stand_one_step_right_of_it(self):
        for key, name in (("counter", "Ring up order"), ("counter", "Close the day"), ("change", "Refund order")):
            with self.subTest(f"{name} in {key}"):
                svg = drawn(key).svg

                command, _, outputs = self.column_of_command(svg, name)

                self.assertEqual(2, len(outputs))
                self.assertEqual({command.x + render.DX}, {o.x for o in outputs})
                self.assertEqual(outputs[0].x - 15, self.trunk_of(svg, command, outputs))

    def test_events_pushed_right_past_a_read_model_under_their_command_stand_a_gap_right_of_its_edge(self):
        svg = drawn("change").svg

        command, column, outputs = self.column_of_command(svg, "Retry refund")

        view = next(c for c in column if c.kind == "readmodel")
        self.assertEqual(2, len(outputs))
        self.assertEqual({view.x + view.w + 8 + 1 + 15}, {o.x for o in outputs})
        self.assertEqual(view.x + view.w + 8 + 1, self.trunk_of(svg, command, outputs))

    def test_a_box_in_the_lane_of_the_lowest_event_pushes_the_events_right_of_it_too(self):
        """The input is another flow's event, so the read model of the slice hears a dashed copy of it, in the
        lane of the lowest event the slice records."""
        data = {"eventmodel": 1, "title": "Input in the lane", "flows": [
            {"name": "Remind", "slices": [
                {"name": "Remind", "type": "automation", "readmodel": {"name": "Doors ajar", "on": ["Ajar"]},
                 "automation": {"name": "Reminder", "on": ["Ajar"]},
                 "command": {"name": "Send reminder"},
                 "events": [{"name": "Closed", "stream": "Door"}, {"name": "Opened", "stream": "Log"}]}]},
            {"name": "Open", "slices": [stateChange("Ajar it", command="Ajar it", event="Ajar", stream="Log")]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw_flow(data, 0)

        command = next(c for c in svg.cells if c.kind == "command")
        copy = next(c for c in svg.cells if c.kind == "event" and c.ref)
        outputs = [c for c in svg.cells if c.kind == "event" and not c.ref]
        lanes = [next(i for i, b in enumerate(svg.bands) if b.y <= c.y < b.y + b.h) for c in (copy, *outputs)]
        self.assertEqual(2, len(set(lanes[1:])))
        self.assertEqual(max(lanes[1:]), lanes[0])
        self.assertEqual(self.trunk_of(svg, command, outputs) + 15, outputs[0].x)
        self.assertGreaterEqual(self.trunk_of(svg, command, outputs), copy.x + copy.w + 8 + 1)
        self.assert_no_arrow_runs_through_a_box_it_does_not_connect(svg)

    def test_the_events_one_command_records_share_one_trunk_that_clears_the_boxes_under_the_command(self):
        data = {"eventmodel": 1, "title": "Hard column", "slices": [
            stateChange("Place", command="Place order",
                        events=[{"name": "Order placed", "stream": "Orders"}, {"name": "Order paid", "stream": "Orders"}]),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Open orders", "on": ["Order placed", "Order paid"]},
             "screen": {"name": "List", "to": "Staff"}},
            {"name": "Fulfil", "type": "automation",
             "automation": {"name": "Fulfiller", "on": ["Order placed", "Order paid"]}, "readmodel": "Open orders",
             "command": {"name": "Ship it"},
             "events": [{"name": "Shipped", "stream": "Shipping"}, {"name": "Packed", "stream": "Shipping"},
                        {"name": "Invoiced", "stream": "Billing"}]}]}
        data = one_flow_each(data)
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw_flow(data)

        command = next(c for c in svg.cells if svg.name_of(c) == "Ship it")
        column = [c for c in svg.cells if svg.column_of(c.x) == svg.column_of(command.x)]
        outputs = [c for c in column if c.kind == "event" and not c.ref]
        lane = lambda c: next(i for i, b in enumerate(svg.bands) if b.y <= c.y < b.y + b.h)
        beside = [c for c in column if c is not command and c not in outputs
                  and lane(command) <= lane(c) <= max(lane(o) for o in outputs)]
        blocker = next(c for c in beside if c.kind == "readmodel")
        trunk = self.trunk_of(svg, command, outputs)
        with self.subTest("the command records three events in two streams"):
            self.assertEqual(3, len(outputs))
            self.assertEqual(2, len({lane(o) for o in outputs}))
        with self.subTest("the three events stand at one x, right of the read model under the command and its gap"):
            self.assertEqual({blocker.x + blocker.w + 8 + 1 + 15}, {o.x for o in outputs})
        with self.subTest("the boxes under the command include one the trunk had to clear"):
            self.assertTrue(any(c.ref for c in beside))
        with self.subTest("the arrows down to the events share one drawn trunk that clears every box in its way"):
            self.assertEqual(outputs[0].x - 15, trunk)
            self.assertLessEqual(trunk, command.x + command.w - 15)
            self.assertEqual([], [svg.name_of(c) for c in beside if c.x - 8 <= trunk <= c.x + c.w + 8])
        with self.subTest("no arrow runs through a box it does not connect"):
            self.assert_no_arrow_runs_through_a_box_it_does_not_connect(svg)

    def test_the_outputs_of_one_command_stack_in_the_order_that_lets_their_arrows_down_to_them_cross_least(self):
        """Two events of one stream, each feeding a read model of its own, one slice after the other. Whatever
        order the command records them in, the one that feeds the nearer read model stands above the other, so
        the two arrows leaving them cross nothing."""
        for recorded in (("Alpha", "Beta"), ("Beta", "Alpha")):
            for fed in (("Alpha", "Beta"), ("Beta", "Alpha")):
                with self.subTest(f"records {recorded}, read models on {fed}"):
                    svg = self.draw({"eventmodel": 1, "title": "Stack", "slices": [
                        stateChange("Go", command="Go", events=[{"name": n, "stream": "Orders"} for n in recorded]),
                        {"name": "Near", "type": "stateView", "readmodel": {"name": "Near list", "on": [fed[0]]},
                         "screen": {"name": "Near page", "to": "Staff"}},
                        {"name": "Far", "type": "stateView", "readmodel": {"name": "Far list", "on": [fed[1]]},
                         "screen": {"name": "Far page", "to": "Staff"}}]})

                    near, far = ([c for c in svg.cells if svg.name_of(c) == name] for name in fed)

                    self.assertEqual(1, len(near))
                    self.assertEqual(1, len(far))
                    self.assertEqual(near[0].x, far[0].x)
                    self.assertLess(near[0].y, far[0].y)
                    edges = edge_points(self, svg)
                    for i, first in enumerate(edges):
                        for second in edges[i + 1:]:
                            self.assertFalse(any(crosses(x, y) for x in segments(first) for y in segments(second)))

    def reads_into(self, svg, command):
        """The boxes a dashed reads arrow runs from into the command, with the arrow's points."""
        return [(start, points) for edge, (points, start, end) in zip(svg.edges, self.connections(svg))
                if end is command and "em-edge-reads" in edge.get("class").split()]

    def lone_column(self, name):
        """The picture of the counter fixture's slice called name when every slice is cut loose in a flow of its
        own, so the column draws each read model and event it names as a dashed copy."""
        data = one_flow_each(model.load(COUNTER))
        return self.draw_flow(data, [f["slices"][0]["name"] for f in data["flows"]].index(name))

    def sweeper_column(self):
        svg = self.lone_column("Refund a cancelled order")
        return svg, list(svg.cells), next(c for c in svg.cells if svg.name_of(c) == "Refund order")

    def assert_read_model_stacks_below_its_command_and_feeds_the_automation_dashed(self, svg, cells, name):
        command = next(c for c in cells if c.kind == "command")
        automation = next(c for c in cells if c.kind == "automation")
        reads = [c for c in cells if c.kind == "readmodel" and svg.name_of(c) == name]

        with self.subTest("one box for the read model sits in the column, as the slot defines it"):
            self.assertEqual([False], [c.ref for c in reads])
        read = reads[0]
        with self.subTest("it is left of the command by the flow steps between them"):
            self.assertEqual(command.x - 2 * render.DX, read.x)
        with self.subTest("it is stacked below the command, in the lane of commands and views"):
            lane = svg.lane_labels().index("Commands and views")
            self.assertGreater(read.y, command.y)
            self.assertEqual(lane, next(i for i, b in enumerate(svg.bands) if b.y <= read.y < b.y + b.h))
            self.assertEqual(lane, next(i for i, b in enumerate(svg.bands) if b.y <= command.y < b.y + b.h))
        with self.subTest("a dashed reads arrow runs from it into the automation, and it is the only one"):
            self.assertEqual([read], [start for start, _ in self.reads_into(svg, automation)])
        with self.subTest("no reads arrow runs into the command"):
            self.assertEqual([], self.reads_into(svg, command))

    def test_the_read_model_of_an_automation_is_drawn_two_steps_left_below_its_command_with_a_dashed_arrow_into_the_automation(self):
        svg, cells, _ = self.sweeper_column()

        self.assert_read_model_stacks_below_its_command_and_feeds_the_automation_dashed(svg, cells, "Refundable orders")


class SharedColumnTest(RenderCase):
    """A stateView and the stateChange right after it on the same screen share one column and one page."""

    STEP = {"board": "Order coffee", "n": 3}

    def pair(self, view_screen=None, change_screen="Checkout", view_step=None, change_step=None):
        screen = view_screen or {"name": "Checkout", "to": "Customer", "shows": ["Total"], "asks": ["Card"]}
        view = {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid", "on": ["Rung"]}, "screen": screen}
        pay = stateChange("Pay", command="Pay order", event="Paid", stream="Payments", screen=change_screen,
                          action="Tap to pay")
        for raw, step in ((view, view_step), (pay, change_step)):
            if step:
                raw["step"] = step
        return {"eventmodel": 1, "title": "One page", "slices": [
            stateChange("Ring", command="Ring up", event="Rung", stream="Orders"), view, pay]}

    def cell(self, svg, kind, name):
        return next(c for c in svg.cells if c.kind == kind and svg.name_of(c) == name)

    def buttons_on(self, svg, page):
        return [b for b in svg.buttons if page.holds(b.x, b.y)]

    def test_a_view_and_the_state_change_after_it_on_one_screen_share_a_column_and_keep_one_group_each(self):
        data = self.pair()
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        with self.subTest("two columns for three slices"):
            self.assertEqual(2, len(svg.seps))
        with self.subTest("one em-slice group for each slice"):
            self.assertEqual(3, len(svg.slice_els))
        with self.subTest("the view and the command it feeds sit in one column"):
            columns = {svg.column_of(self.cell(svg, kind, name).x)
                       for kind, name in (("readmodel", "Unpaid"), ("screen", "Checkout"), ("command", "Pay order"))}
            self.assertEqual(1, len(columns))
        with self.subTest("the page is drawn once, in the group of the view"):
            pages = [c for c in svg.cells if c.kind == "screen" and svg.name_of(c) == "Checkout"]
            self.assertEqual([1], [svg.slice_of(c) for c in pages])
        with self.subTest("the command and its event are in the group of the state change"):
            self.assertEqual([2, 2], [svg.slice_of(self.cell(svg, "command", "Pay order")),
                                      svg.slice_of(self.cell(svg, "event", "Paid"))])
        with self.subTest("the page carries the button of the state change"):
            page = self.cell(svg, "screen", "Checkout")
            self.assertEqual(1, len(self.buttons_on(svg, page)))
            self.assertIn("Tap to pay", [t.s for t in svg.texts if "em-wf-btn" in t.classes])

    def test_the_arrow_from_the_button_to_the_command_is_drawn_in_the_group_of_the_state_change(self):
        svg = self.draw(self.pair())
        page, command = self.cell(svg, "screen", "Checkout"), self.cell(svg, "command", "Pay order")

        into = [(edge, start) for edge, (_, start, end) in zip(svg.edges, connect(self, svg)) if end is command]

        self.assertEqual([page], [start for _, start in into])
        self.assertEqual([2], [svg.slice_of(svg.kids.index(edge)) for edge, _ in into])

    def test_the_heading_shows_both_slice_names_and_an_equal_note_shows_once_after_the_second_name(self):
        data = self.pair(view_step=self.STEP, change_step=self.STEP)
        self.assertEqual(0, run_validate(self.write_model(data), "--stories", EXAMPLE_STORIES).returncode)

        svg = self.draw(data, "--stories", EXAMPLE_STORIES)

        with self.subTest("both names head the column"):
            self.assertEqual("Show Pay", svg.column_heads()[1])
        with self.subTest("the sentence is there once"):
            self.assertEqual("3. Customer taps Card on Point of sale", svg.column_notes()[1])
        with self.subTest("it sits under the second name"):
            second = next(t for t in svg.header_texts() if t.s == "Pay")
            note = next(t for t in svg.header_texts() if "em-note" in t.classes and svg.column_of(t.x) == 1)
            self.assertGreater(note.y, second.y)

    def test_two_different_notes_both_show_in_a_shared_heading(self):
        data = self.pair(view_step={"board": "Order coffee", "n": 2}, change_step=self.STEP)

        svg = self.draw(data, "--stories", EXAMPLE_STORIES)

        self.assertEqual("2. Barista rings up Order in Point of sale 3. Customer taps Card on Point of sale",
                         svg.column_notes()[1])

    def test_two_views_in_a_row_on_one_screen_draw_a_column_each(self):
        screen = {"name": "Checkout", "to": "Customer", "shows": ["Total"]}
        data = {"eventmodel": 1, "title": "Two views", "slices": [
            stateChange("Ring", command="Ring up", event="Rung", stream="Orders"),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid", "on": ["Rung"]}, "screen": screen},
            {"name": "Show again", "type": "stateView", "readmodel": {"name": "Open", "on": ["Rung"]},
             "screen": "Checkout"}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        self.assertEqual(3, len(svg.seps))
        self.assertEqual(["Ring", "Show", "Show again"], svg.column_heads())
        self.assertEqual(3, len(svg.slice_els))

    def test_a_view_and_a_state_change_on_different_screens_do_not_share_a_column(self):
        data = self.pair(change_screen={"name": "Receipt", "to": "Customer", "shows": ["Paid"]})
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        with self.subTest("a column for each slice"):
            self.assertEqual(3, len(svg.seps))
            self.assertEqual(["Ring", "Show", "Pay"], svg.column_heads())
        with self.subTest("each screen is drawn in the group of its own slice"):
            self.assertEqual([1, 2], [svg.slice_of(self.cell(svg, "screen", n)) for n in ("Checkout", "Receipt")])
        with self.subTest("the view draws a plain box, since no button is sent from it"):
            self.assertEqual([], self.buttons_on(svg, self.cell(svg, "screen", "Checkout")))
            self.assertEqual(1, len(self.buttons_on(svg, self.cell(svg, "screen", "Receipt"))))

    def test_a_state_change_that_does_not_follow_its_view_directly_does_not_share_its_column(self):
        data = self.pair()
        data["slices"].insert(2, {"name": "Browse", "type": "stateView", "readmodel": {"name": "Seen", "on": ["Rung"]},
                                  "screen": {"name": "Receipts", "to": "Customer"}})

        svg = self.draw(data)

        self.assertEqual(["Ring", "Show", "Browse", "Pay"], svg.column_heads())

    def test_the_arrow_into_the_command_starts_at_the_bottom_of_the_button_box(self):
        for label, data in (("shared", self.pair()),
                            ("own page", {"eventmodel": 1, "title": "Alone", "slices": [
                                stateChange("Pay", command="Pay order", action="Tap to pay")]})):
            with self.subTest(label):
                svg = self.draw(data)
                command = self.cell(svg, "command", "Pay order")
                button = svg.buttons[-1]

                points = next(p for p, _, end in connect(self, svg) if end is command)

                self.assertEqual(button.y + button.h, points[0][1])
                self.assertTrue(button.x <= points[0][0] <= button.x + button.w, (points, button.x, button.w))
                self.assertGreater(points[1][1], points[0][1], "the arrow leaves the button downwards")

    def test_a_view_that_names_the_screen_the_state_change_defines_draws_a_solid_page_with_the_button(self):
        data = self.pair(view_screen="Checkout", change_screen={"name": "Checkout", "to": "Customer",
                                                                "shows": ["Total"], "asks": ["Card"]})
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        page = self.cell(svg, "screen", "Checkout")
        with self.subTest("the page is drawn once"):
            self.assertEqual(1, len([c for c in svg.cells if c.kind == "screen" and svg.name_of(c) == "Checkout"]))
        with self.subTest("it is defined here, so it is no dashed reference"):
            self.assertNotIn("em-ref", page.classes)
            self.assertFalse(page.ref)
        with self.subTest("it carries the button"):
            self.assertEqual(1, len(self.buttons_on(svg, page)))
            self.assertIn("Tap to pay", [t.s for t in svg.texts if "em-wf-btn" in t.classes])

    def test_an_event_a_later_slice_records_by_reference_is_left_out_of_the_column_of_a_view_before_it(self):
        data = {"eventmodel": 1, "title": "Two flows", "flows": [
            {"name": "A", "slices": [stateChange("Pay", command="Pay order", event="Order paid", stream="Payments")]},
            {"name": "B", "slices": [
                {"name": "List", "type": "stateView", "readmodel": {"name": "Paid orders", "on": ["Order paid"]},
                 "screen": {"name": "Paid list", "to": "Staff"}},
                {"name": "Settle", "type": "stateChange", "screen": {"name": "Settle screen", "to": "Staff"},
                 "command": {"name": "Settle order"}, "events": ["Order paid"]},
                {"name": "List again", "type": "stateView", "readmodel": "Paid orders",
                 "screen": {"name": "Paid list again", "to": "Staff"}}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw_flow(data)

        boxes = [c for c in svg.cells if c.kind == "event" and svg.name_of(c) == "Order paid"]
        self.assertEqual([1, 2], [svg.slice_of(c) for c in boxes])
        self.assertEqual(2, len([g for g in svg.stickies() if g.get("data-element") == "event:Order paid"]))


class CrossingWarningTest(RenderCase):
    """The command line names each slice whose arrows still cross on stderr, after it has written the picture, and
    says whether the arrows cross inside it or where arrows between slices pass over it. crossings_by_slice is
    replaced to report scripted counts, so the cases hold however the router solves a model."""

    def two_slices(self):
        return {"eventmodel": 1, "title": "Two columns", "slices": [
            stateChange("Place", command="Place order"),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Orders", "on": ["Done"]},
             "screen": {"name": "List", "to": "Staff"}}]}

    def render_reporting(self, crossings, together=False):
        """Run main in this process with crossings_by_slice reporting crossings[slice name], an (inside, over) pair.
        Returns the exit code, stdout, stderr (both the same text when together) and the output path."""
        path = self.write_model(self.two_slices())
        out = self.tmp / "drawn.svg"

        def reporting(cols):
            return [(col.name, *crossings[col.name]) for col in cols if any(crossings.get(col.name, ()))]

        stdout = io.StringIO()
        stderr = stdout if together else io.StringIO()
        with mock.patch.object(render, "crossings_by_slice", reporting), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = render.main([str(path), "-o", str(out)])
        return code, stdout.getvalue(), stderr.getvalue(), out

    def test_a_slice_that_still_crosses_is_drawn_and_exits_0_with_one_warning_line_on_stderr(self):
        code, stdout, stderr, out = self.render_reporting({"Place": (3, 0)})

        with self.subTest("the exit status is 0"):
            self.assertEqual(0, code)
        with self.subTest("the picture is written with every arrow"):
            self.assertEqual(4, len(Svg(out.read_text(encoding="utf-8")).edges))
        with self.subTest("stdout holds only the two wrote lines, the model picture first"):
            self.assertEqual([f"wrote: {out}: 2 slices, 3 lanes",
                              f"wrote: {out.with_name('drawn.scenarios.svg')}: 0 scenarios"], stdout.splitlines())
        with self.subTest("stderr holds exactly one warning naming the slice and its crossings"):
            self.assertEqual("warning: slice 'Place': 3 arrow crossings inside it\n", stderr)

    def test_the_warning_tells_crossings_inside_the_slice_from_crossings_where_arrows_pass_over_it(self):
        with self.subTest("inside only, one crossing"):
            self.assertEqual("warning: slice 'Place': 1 arrow crossing inside it\n",
                             self.render_reporting({"Place": (1, 0)})[2])
        with self.subTest("passing over only, one crossing"):
            self.assertEqual("warning: slice 'Place': 1 arrow crossing where arrows pass over it\n",
                             self.render_reporting({"Place": (0, 1)})[2])
        with self.subTest("passing over only, several crossings"):
            self.assertEqual("warning: slice 'Place': 4 arrow crossings where arrows pass over it\n",
                             self.render_reporting({"Place": (0, 4)})[2])
        with self.subTest("both, the zero part never named"):
            self.assertEqual("warning: slice 'Place': 2 arrow crossings inside it, 1 where arrows pass over it\n",
                             self.render_reporting({"Place": (2, 1)})[2])

    def test_every_slice_that_still_crosses_gets_its_own_warning_in_slice_order_and_a_clean_slice_gets_none(self):
        _, _, both, _ = self.render_reporting({"Show": (1, 0), "Place": (2, 0)})
        _, _, only_show, _ = self.render_reporting({"Show": (2, 0)})

        with self.subTest("two slices cross, one of them with a single crossing"):
            self.assertEqual("warning: slice 'Place': 2 arrow crossings inside it\n"
                             "warning: slice 'Show': 1 arrow crossing inside it\n", both)
        with self.subTest("one slice crosses"):
            self.assertEqual("warning: slice 'Show': 2 arrow crossings inside it\n", only_show)

    def test_a_shared_column_is_named_by_both_its_slices(self):
        data = {"eventmodel": 1, "title": "One page", "slices": [
            stateChange("Place", command="Place order"),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Orders", "on": ["Done"]},
             "screen": {"name": "List", "to": "Staff"}},
            stateChange("Pay", command="Pay order", event="Paid", screen="List")]}
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"
        stderr = io.StringIO()

        def reporting(cols):
            return [(col.name, 1, 0) for col in cols if len(col.raws) == 2]

        with mock.patch.object(render, "crossings_by_slice", reporting), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(stderr):
            code = render.main([str(path), "-o", str(out)])

        self.assertEqual(0, code)
        self.assertEqual("warning: slice 'Show / Pay': 1 arrow crossing inside it\n", stderr.getvalue())

    def test_a_picture_without_crossings_prints_no_warning(self):
        code, _, stderr, _ = self.render_reporting({"Place": (0, 0), "Show": (0, 0)})

        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_the_warnings_follow_the_two_wrote_lines(self):
        _, together, _, out = self.render_reporting({"Place": (1, 0), "Show": (4, 2)}, together=True)

        lines = together.splitlines()
        self.assertEqual([f"wrote: {out}: 2 slices, 3 lanes",
                          f"wrote: {out.with_name('drawn.scenarios.svg')}: 0 scenarios"], lines[:2], together)
        self.assertEqual(["warning: slice 'Place': 1 arrow crossing inside it",
                          "warning: slice 'Show': 4 arrow crossings inside it, 2 where arrows pass over it"], lines[2:])

    def test_every_subject_reports_the_crossings_it_still_draws_and_the_clean_ones_report_none(self):
        for key, subject in SUBJECTS.items():
            with self.subTest(key):
                stories = Path(subject.args[1]) if subject.args else subject.path.parent
                data, findings = model.check(subject.path, stories)
                self.assertEqual([], findings)

                _, crossed = render.render_svg(*flow_args(data), stories)

                self.assertEqual(STDERR[key].count("\n"), len(crossed))
                self.assertEqual(STDERR[key], drawn(key).run.stderr)
                if not STDERR[key]:
                    self.assertEqual([], crossed)

    def test_a_crossing_where_an_arrow_between_slices_passes_over_a_slice_is_filed_under_that_slice(self):
        """A and B record events, C and D read them. The arrow from A to C passes under B, and the one from B to D drops
        through it from B's event, so the arrows cross in column B, a slice neither of them reads in."""
        data = {"eventmodel": 1, "title": "Overlap", "slices": [
            stateChange("A", command="Do A", event="E0", stream="S0"),
            stateChange("B", command="Do B", event="E1", stream="S1"),
            {"name": "C", "type": "stateView", "readmodel": {"name": "R2", "on": ["E0"]},
             "screen": {"name": "L2", "to": "Staff"}},
            {"name": "D", "type": "stateView", "readmodel": {"name": "R3", "on": ["E1"]},
             "screen": {"name": "L3", "to": "Staff"}}]}
        path = self.write_model(data)

        run = run_render(path, "-o", self.tmp / "drawn.svg")

        self.assertEqual((0, "warning: slice 'B': 1 arrow crossing where arrows pass over it\n"), (run.returncode, run.stderr))


class RouteChoiceTest(unittest.TestCase):
    """route keeps the better of its two passes. _route is replaced by canned passes that set the points
    of each link and report their crossings, so the cases hold whatever the real search would find."""

    PLAIN = [[(0, 0), (0, 9)], [(5, 0), (5, 9)]]
    GAPPED = [[(1, 1), (1, 8)], [(6, 1), (6, 8)]]

    def route_with(self, plain, gapped, spent=False):
        """What route returns, the points left on the links and whether each pass of _route had gap paths.
        With spent the plain pass uses up the column's budget."""
        cells = [render.Cell("event", 0, 0, 0, False, []) for _ in range(2)]
        cells[1].y = 100
        col = types.SimpleNamespace(cells=cells, links=[render.Link(cells[0], cells[1]), render.Link(cells[1], cells[0])],
                                    budget=[render.SEARCH_BUDGET])
        passes = []

        def canned(column, gaps):
            passes.append(bool(gaps))
            points, crossings = gapped if gaps else plain
            if spent and not gaps:
                column.budget[0] = 0
            for link, kept in zip(column.links, points):
                link.points = kept
            return crossings

        with mock.patch.object(render, "_route", canned):
            crossings = render.route(col)
        return crossings, [k.points for k in col.links], passes

    def test_a_gap_pass_that_crosses_more_than_the_plain_pass_is_dropped_for_the_plain_points(self):
        crossings, points, passes = self.route_with((self.PLAIN, 2), (self.GAPPED, 3))

        self.assertEqual(2, crossings)
        self.assertEqual(self.PLAIN, points)
        self.assertEqual([False, True], passes)

    def test_a_gap_pass_that_crosses_as_much_as_the_plain_pass_is_dropped_for_the_plain_points(self):
        crossings, points, passes = self.route_with((self.PLAIN, 2), (self.GAPPED, 2))

        self.assertEqual(2, crossings)
        self.assertEqual(self.PLAIN, points)
        self.assertEqual([False, True], passes)

    def test_a_gap_pass_that_crosses_less_than_the_plain_pass_is_kept(self):
        crossings, points, passes = self.route_with((self.PLAIN, 2), (self.GAPPED, 1))

        self.assertEqual(1, crossings)
        self.assertEqual(self.GAPPED, points)
        self.assertEqual([False, True], passes)

    def test_a_gap_pass_that_crosses_nothing_is_kept(self):
        crossings, points, _ = self.route_with((self.PLAIN, 2), (self.GAPPED, 0))

        self.assertEqual(0, crossings)
        self.assertEqual(self.GAPPED, points)

    def test_a_plain_pass_that_crosses_nothing_never_runs_the_gap_pass(self):
        crossings, points, passes = self.route_with((self.PLAIN, 0), (self.GAPPED, 0))

        self.assertEqual(0, crossings)
        self.assertEqual(self.PLAIN, points)
        self.assertEqual([False], passes)

    def test_a_plain_pass_that_crosses_and_spends_the_columns_budget_never_runs_the_gap_pass(self):
        crossings, points, passes = self.route_with((self.PLAIN, 2), (self.GAPPED, 0), spent=True)

        self.assertEqual(2, crossings)
        self.assertEqual(self.PLAIN, points)
        self.assertEqual([False], passes)

    def test_a_gap_pass_that_runs_out_of_budget_is_dropped_for_the_plain_points(self):
        crossings, points, passes = self.route_with((self.PLAIN, 2), (self.GAPPED, None))

        self.assertEqual(2, crossings)
        self.assertEqual(self.PLAIN, points)
        self.assertEqual([False, True], passes)


class GapPassBudgetTest(unittest.TestCase):
    """_route run for real on a column of two stacked boxes and one beside them, so every path is checked
    against a box, with the budget it is given."""

    def column(self, budget):
        top, bottom, beside = (render.Cell("command", 0, 0, 0, False, []) for _ in range(3))
        bottom.y, beside.x = 100, 400
        links = [render.Link(top, bottom), render.Link(bottom, top)]
        for link in links:
            link.points = "untouched"
        return types.SimpleNamespace(cells=[top, bottom, beside], lanes_l=2, lanes_r=2, budget=[budget], links=links)

    def test_a_gap_pass_that_spends_the_budget_sorting_out_paths_gives_up_and_leaves_the_links_alone(self):
        col = self.column(1)

        self.assertIsNone(render._route(col, [50]))
        self.assertEqual(["untouched"] * 2, [k.points for k in col.links])

    def test_a_plain_pass_that_spends_the_budget_still_draws_every_link(self):
        col = self.column(1)

        self.assertEqual(0, render._route(col, ()))
        self.assertNotIn("untouched", [k.points for k in col.links])


class MarginLaneTest(unittest.TestCase):
    """The left margin lane nearest the leftmost box lies far enough from it for the piece of an arrow between
    slices that rises through the lane into the box's left side to end in a last segment that holds the arrow
    head. Only the pieces of arrows between slices use the margin lanes, the one that rises into the box and
    the ones that leave the column on the right. _route is run for real and corridor_paths is watched."""

    def corridor_paths_seen(self):
        """What corridor_paths returned for the arrival of an arrow with a wait label at a box, the one way
        in through the left margin, and the lanes it was given."""
        box = render.Cell("command", 0, 0, 0, False, [])
        box.x, box.y = 100, 100
        link = render.Link(None, box, label=[], part=60)
        col = types.SimpleNamespace(cells=[box], lanes_l=2, lanes_r=2, x=0, budget=[render.SEARCH_BUDGET],
                                    links=[link])
        seen, real = [], render.corridor_paths

        def spy(link, col, left, right):
            paths = real(link, col, left, right)
            seen.append((left, paths))
            return paths

        with mock.patch.object(render, "corridor_paths", spy):
            render._route(col, ())
        return box, seen

    def last_segment(self, path):
        return abs(path[-1][0] - path[-2][0]) + abs(path[-1][1] - path[-2][1])

    def test_a_path_through_the_nearest_left_lane_into_the_leftmost_box_ends_in_a_segment_of_the_minimum_length(self):
        box, seen = self.corridor_paths_seen()

        (left, paths), = seen
        through = [p for p in paths if p[-1][0] == box.x and p[1][0] == left[0]]

        self.assertEqual(1, len(through))
        self.assertGreaterEqual(self.last_segment(through[0]), render.LAST)


class RouteCountTest(unittest.TestCase):
    """A link whose every path runs through a box still gets drawn, through the box, and counts as a crossing."""

    def test_a_link_with_no_path_clear_of_the_boxes_counts_as_a_crossing(self):
        s, blocker, t = (render.Cell("command", 0, 0, 0, False, []) for _ in range(3))
        s.x, s.y, s.h = 100, 100, 34
        blocker.x, blocker.y, blocker.h = 85, s.y + s.h + 6, 34
        t.x, t.y, t.h = 100, blocker.y + blocker.h + 6, 34
        blocker.w = 180
        link = render.Link(s, t)
        col = types.SimpleNamespace(cells=[s, blocker, t], x=0, budget=[render.SEARCH_BUDGET], links=[link])

        self.assertEqual(1, render._route(col, ()))


class StackTest(unittest.TestCase):
    """Column._stack on hand-built boxes: the events one command records stand at one x, moved right of a box the
    trunk 15 px left of them would run through, and left where they are when the trunk would leave the command's
    bottom edge."""

    def cells(self, blocker_dx, blocker_lane=1):
        command = render.Cell("command", 0, 0, 0, False, [])
        blocker = render.Cell("readmodel", blocker_lane, 0, 0, False, [])
        outputs = [render.Cell("event", lane, 0, 0, False, []) for lane in (2, 3)]
        command.dx, blocker.dx = 0, blocker_dx
        for o in outputs:
            o.dx = render.DX
        return command, blocker, outputs

    def stack(self, blocker_dx, blocker_lane=1):
        command, blocker, outputs = self.cells(blocker_dx, blocker_lane)
        render.Column._stack([command, blocker, *outputs], outputs)
        return [o.dx for o in outputs]

    def test_events_stay_a_step_right_of_the_command_when_the_trunk_that_clears_a_box_would_leave_its_bottom_edge(self):
        self.assertEqual([render.DX] * 2, self.stack(blocker_dx=0))

    def test_events_move_right_of_a_box_one_step_left_of_the_command_by_the_gap_and_the_trunk_offset(self):
        self.assertEqual([-render.DX + render.W + 8 + 1 + 15] * 2, self.stack(blocker_dx=-render.DX))

    def test_a_box_stops_the_trunk_in_any_lane_from_the_commands_down_to_the_lowest_event_and_in_no_other(self):
        for label, lane, moves in (("the command's lane", 0, True), ("a lane between", 1, True),
                                   ("the highest event's lane", 2, True), ("the lowest event's lane", 3, True),
                                   ("a lane below the events", 4, False)):
            with self.subTest(label):
                want = [-render.DX + render.W + 8 + 1 + 15] * 2 if moves else [render.DX] * 2

                self.assertEqual(want, self.stack(blocker_dx=-render.DX, blocker_lane=lane))


class ReordersTest(unittest.TestCase):
    """_reorders swaps only the free boxes of a lane among their own slots, the rank order first."""

    def test_only_the_free_boxes_of_a_lane_swap_places_and_the_rank_order_comes_first(self):
        a, x, b, y = (render.Cell("event", 0, 0, rank, False, []) for rank in range(4))

        orders = list(render._reorders([a, x, b, y], [x, y]))

        self.assertEqual([[a, x, b, y], [a, y, b, x]], orders)


class FallbackSweepTest(unittest.TestCase):
    """When no choice of paths is clean, each link is picked again against all the others, so a link picked first
    does not stay in the way of two links picked after it. The paths are scripted, three links over far apart boxes:
    B and C always run along one line, and A has a path across both and a path across B alone."""

    def test_a_link_picked_first_is_picked_again_when_a_later_pick_shows_it_crosses_two_links_where_another_path_crosses_one(self):
        boxes = [render.Cell("command", 0, 0, 0, False, []) for _ in range(6)]
        for i, box in enumerate(boxes):
            box.x, box.y = 1000 + 400 * i, 1000
        a, b, c = (render.Link(boxes[i], boxes[i + 1]) for i in (0, 2, 4))
        scripted = {id(a.src): [[(75, 0), (75, 100)], [(25, 0), (25, 100)]],
                    id(b.src): [[(0, 50), (100, 50)]],
                    id(c.src): [[(50, 50), (150, 50)]]}
        col = types.SimpleNamespace(cells=boxes, x=0, budget=[render.SEARCH_BUDGET], links=[a, b, c])

        with mock.patch.object(render, "candidates", lambda s, t, gaps, left_first: scripted[id(s)]):
            crossings = render._route(col, ())

        self.assertEqual(2, crossings)
        self.assertEqual([(25, 0), (25, 100)], a.points)


class CorridorPortTest(unittest.TestCase):
    """Two pieces of arrows between slices that leave one event with another event stacked right under it can
    only go round through the right margin, and they share no line there."""

    def test_two_pieces_leaving_an_event_with_another_stacked_under_it_leave_through_apart_lines_and_cross_nothing(self):
        upper, lower = (render.Cell("event", 0, 0, 0, False, []) for _ in range(2))
        upper.x = lower.x = 100
        upper.y, lower.y = 100, 100 + upper.h + render.ROW_GAP
        tracks = [lower.y + lower.h + 10, lower.y + lower.h + 20]
        links = [render.Link(upper, None, part=y) for y in tracks]
        col = types.SimpleNamespace(cells=[upper, lower], x=0, width=300,
                                    budget=[render.SEARCH_BUDGET], links=links)

        crossings = render._route(col, ())

        self.assertEqual(0, crossings)
        leaves = {k.points[0][1] for k in links}
        self.assertEqual(2, len(leaves))


class CandidatesTest(unittest.TestCase):
    """A path along a gap between two stacked boxes ends in a last segment long enough to hold the arrow head."""

    HEIGHT = 40

    def box(self, y):
        cell = render.Cell("command", 0, 0, 0, False, [])
        cell.x, cell.y, cell.h = 100, y, self.HEIGHT
        return cell

    def stacked(self, target_below):
        upper = self.box(100)
        lower = self.box(upper.y + upper.h + render.ROW_GAP)
        return (upper, lower) if target_below else (lower, upper)

    def gap_paths(self, s, t, distances):
        """The paths candidates adds for gaps lying each distance from the edge of t that faces s."""
        edge, away = (t.y, -1) if t.y > s.y else (t.y + t.h, 1)
        plain = render.candidates(s, t)
        gaps = [edge + away * d for d in distances]
        return [p for p in render.candidates(s, t, gaps) if p not in plain]

    def last_segment(self, path):
        return abs(path[-1][0] - path[-2][0]) + abs(path[-1][1] - path[-2][1])

    def test_a_gap_path_never_ends_in_a_segment_shorter_than_the_minimum_whether_the_target_is_below_or_above(self):
        near = render.ROW_GAP // 2
        for below in (True, False):
            with self.subTest("target below" if below else "target above"):
                s, t = self.stacked(below)

                paths = self.gap_paths(s, t, (near, render.LAST - 1, render.LAST, render.LAST + 5))

                self.assertEqual({render.LAST, render.LAST + 5}, {self.last_segment(p) for p in paths})

    def test_with_left_first_the_first_path_ends_in_the_left_side_of_the_target_and_without_it_the_straight_path_comes_first(self):
        s = self.box(100)
        t = self.box(300)
        t.x = s.x + 60

        first = render.candidates(s, t, left_first=True)[0]
        plain = render.candidates(s, t)[0]

        self.assertEqual(t.x, first[-1][0])
        self.assertEqual(first[-1][1], first[-2][1])
        self.assertEqual(2, len(plain))

    def test_the_corner_path_also_drops_15_px_left_of_the_target_when_that_lies_within_the_bottom_of_the_source(self):
        s, t = self.box(100), self.box(300)
        s.w = 200
        for label, left, drops_at_target in (("the target's trunk is under the source", 240, True),
                                             ("the target's trunk is right of the source", 400, False)):
            with self.subTest(label):
                t.x = left
                sy, ty = s.y + s.h, t.cy - render.PORT
                paths = render.candidates(s, t)

                self.assertIn([(s.x + 15, sy), (s.x + 15, ty), (t.x, ty)], paths)
                self.assertEqual(drops_at_target, [(t.x - 15, sy), (t.x - 15, ty), (t.x, ty)] in paths)

    def test_a_gap_path_leaves_the_top_or_bottom_of_the_source_and_enters_the_facing_edge_of_the_target_without_running_left(self):
        for below in (True, False):
            with self.subTest("target below" if below else "target above"):
                s, t = self.stacked(below)
                start, end = (s.y + s.h, t.y) if below else (s.y, t.y + t.h)

                paths = self.gap_paths(s, t, (render.LAST + 5,))

                self.assertTrue(paths)
                for path in paths:
                    self.assertEqual(start, path[0][1])
                    self.assertEqual(end, path[-1][1])
                    self.assertEqual(4, len(path))
                    for (x1, _), (x2, _) in zip(path, path[1:]):
                        self.assertLessEqual(x1, x2)

    def test_the_gap_right_next_to_the_target_gets_no_path_because_its_last_segment_would_be_too_short(self):
        self.assertLess(render.ROW_GAP // 2, render.LAST)
        for below in (True, False):
            with self.subTest("target below" if below else "target above"):
                s, t = self.stacked(below)

                self.assertEqual([], self.gap_paths(s, t, (render.ROW_GAP // 2,)))


class OrderSearchTest(RenderCase):
    """render_svg tries stacking orders of a lane with read models and, when none routes clean, restores the
    one with the fewest crossings. route is replaced by a stand-in that reports a scripted count per call,
    stamps each link with the call number and records where the cells sat, so the cases hold however the router solves.
    crossings_by_slice, which names the slices that still cross, is replaced by one that records the arrows it is given.
    The Pay column is an automation that reads a view, the one column that stacks a read model with a command, and
    sits in a flow of its own so it draws the view and its event as dashed copies."""

    # the command and the view make two orders, so each list scripts the crossings of both
    CASES = [("the first order is the best", [1, 3], 0),
             ("the last order is the best", [3, 1], 1),
             ("the second order is the first to route clean", [2, 0], 1)]

    def model_with_an_automation_reading_a_view(self):
        return one_flow_each({"eventmodel": 1, "title": "One read", "slices": [
            stateChange("Place", command="Place order", event="A", stream="S1"),
            {"name": "Pay", "type": "automation", "automation": {"name": "Payer", "on": ["A"]},
             "readmodel": {"name": "R1", "on": ["A"]}, "command": {"name": "Pay"},
             "events": [{"name": "F", "stream": "S2"}]}]})

    def search(self, counts):
        """The picture, what render_svg reports crossed, the points of the arrows crossings_by_slice was given
        and per route call on the Pay column where its cells sat. self.links is how many arrows the column has."""
        path = self.write_model(self.model_with_an_automation_reading_a_view())
        data, findings = model.check(path, None)
        self.assertEqual([], findings)
        calls, placed, counted = {}, [], []

        def route(col):
            n = calls[col.name] = calls.get(col.name, 0) + 1
            self.links = len(col.links)
            for i, link in enumerate(col.links):
                link.points = [(n * 10 + i, 0), (n * 10 + i, 5)]
            placed.append(sorted((c.kind, norm(" ".join(t for t, *_ in c.lines or c.wire["heading"])), c.x, c.y)
                                 for c in col.cells))
            return counts[n - 1]

        def crossings_by_slice(cols):
            counted.append([[k.points for k in col.links] for col in cols])
            return [("Pay", 1, 0)]

        with mock.patch.object(render, "route", route), mock.patch.object(render, "crossings_by_slice", crossings_by_slice):
            text, crossed = render.render_svg(*flow_args(data, -1), self.tmp)
        self.assertEqual(len(counts), len(placed), "the Pay column should have tried every order of its lane")
        return Svg(text), crossed, counted, placed

    def test_the_order_with_the_fewest_crossings_is_drawn_and_counted_wherever_the_search_found_it(self):
        for label, counts, best in self.CASES:
            with self.subTest(label):
                svg, crossed, counted, placed = self.search(counts)
                drawn = [(best + 1) * 10 + i for i in range(self.links)]

                self.assertNotEqual(placed[0], placed[1], "the orders tried put the cells in different places")
                self.assertEqual(placed[best], sorted((c.kind, svg.name_of(c), c.x, c.y) for c in svg.cells),
                                 "the cells sit where the best order put them")
                self.assertEqual([f"M{x} 0L{x} 5" for x in drawn], [e.get("d") for e in svg.edges[-self.links:]],
                                 "the arrows are the ones the best order routed")
                self.assertEqual([[[[(x, 0), (x, 5)] for x in drawn]]], counted,
                                 "the crossings are counted once, over the arrows of the best order")
                self.assertEqual([("Pay", 1, 0)], crossed)

    def test_the_search_stops_at_the_first_order_that_routes_clean(self):
        svg, crossed, counted, placed = self.search([0])

        with self.subTest("the first order is drawn"):
            self.assertEqual([f"M{10 + i} 0L{10 + i} 5" for i in range(self.links)],
                             [e.get("d") for e in svg.edges[-self.links:]])
        with self.subTest("the crossings are counted over the arrows of the first order"):
            self.assertEqual([[[[(10 + i, 0), (10 + i, 5)] for i in range(self.links)]]], counted)

    def test_once_the_columns_budget_is_spent_no_further_order_is_tried(self):
        path = self.write_model(self.model_with_an_automation_reading_a_view())
        data, findings = model.check(path, None)
        self.assertEqual([], findings)
        calls = []

        def route(col):
            calls.append(col.name)
            for i, link in enumerate(col.links):
                link.points = [(i, 0), (i, 5)]
            col.budget[0] = 0
            return 2

        with mock.patch.object(render, "route", route):
            render.render_svg(*flow_args(data, -1), self.tmp)

        self.assertEqual(["Pay"], calls, "the Pay column should have stopped after its first order")


class CrossingCountTest(unittest.TestCase):
    """crossings_by_slice counts where drawn arrows cross, in the slice they cross in. The columns are stand-ins
    that hold only what it reads, so the counts say what it does and not how the router solved a model."""

    def column(self, name, x, links=(), cross=()):
        return types.SimpleNamespace(name=name, x=x, links=list(links), cross=list(cross))

    def link(self, *points):
        return types.SimpleNamespace(points=list(points), part=None, src=object(), dst=object(), pieces=None)

    def test_two_arrows_of_one_slice_that_cross_count_inside_it(self):
        down = self.link((5, 0), (5, 10))
        across = self.link((0, 5), (10, 5))

        found = render.crossings_by_slice([self.column("Pay", 0, [down, across])])

        self.assertEqual([("Pay", 1, 0)], found)

    def test_an_arrow_between_slices_that_crosses_an_arrow_of_a_slice_counts_over_it(self):
        down = self.link((25, 0), (25, 10))
        piece = lambda *points: types.SimpleNamespace(points=list(points))
        between = types.SimpleNamespace(part=None, src=object(), dst=object(),
                                        pieces=[piece((0, 5), (10, 5)), piece((10, 5), (40, 5))])

        found = render.crossings_by_slice([self.column("Place", 0, cross=[between]), self.column("Pay", 20, [down])])

        self.assertEqual([("Pay", 0, 1)], found)

    def test_arrows_that_do_not_cross_are_not_reported(self):
        left = self.link((5, 0), (5, 10))
        right = self.link((15, 0), (15, 10))

        self.assertEqual([], render.crossings_by_slice([self.column("Pay", 0, [left, right])]))


class SearchCostTest(RenderCase):
    """A column with many arrows is drawn in a bounded time. render.py runs as a child, so a search that
    has run away is stopped and reported at the limit instead of holding the suite."""

    LIMIT = 30  # seconds, a budgeted search takes about 1.5 alone and more than 6 on a CI runner that shares its CPUs
    # with the other suites

    def render_within_limit(self, data):
        path = self.write_model(data)
        try:
            done = subprocess.run([sys.executable, str(RENDER), str(path), "-o", str(self.tmp / "drawn.svg")],
                                  capture_output=True, text=True, env=child_env(), timeout=self.LIMIT)
        except subprocess.TimeoutExpired:
            self.fail(f"render.py was still searching after {self.LIMIT} s")
        return Run(done)

    def test_a_model_with_eighteen_arrows_leaving_one_column_is_drawn_within_the_limit(self):
        events = [{"name": f"E{i}", "stream": f"S{i}"} for i in range(18)]
        slices = [{"name": "Seed", "type": "stateChange", "screen": {"name": "Seed screen", "to": "Staff"},
                   "command": {"name": "Seed"}, "events": events}]
        slices += [{"name": f"V{i}", "type": "stateView", "readmodel": {"name": f"R{i}", "on": [f"E{i}"]},
                    "screen": {"name": f"L{i}", "to": "Staff"}} for i in range(18)]

        run = self.render_within_limit({"eventmodel": 1, "title": "Fan out", "slices": slices})

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertTrue(run.stdout.startswith("wrote: "), run.stdout)
        self.assertNotIn("Traceback", run.stderr)


# ----------------------------------------------------------------------------- flow order

Arrow = namedtuple("Arrow", "edge src dst dashed group")
Column = namedtuple("Column", "svg defs s cells arrows before at everything recorded shares")


class FlowOrderTest(RenderCase):
    """Every slice column reads left to right in event modeling order, checked per slice of each subject. An event
    or read model an earlier slice defines is reached by an arrow from its box, so the slice draws no copy of it."""

    def arrows(self, svg):
        return [Arrow(edge, start, end, "em-edge-reads" in edge.get("class").split(), svg.slice_of(svg.kids.index(edge)))
                for edge, (_, start, end) in zip(svg.edges, connect(self, svg))]

    def columns(self, key):
        """Per slice in file order the slice, its boxes by name and its arrows."""
        result = drawn(key)
        svg, arrows = result.svg, self.arrows(result.svg)
        out = []
        for i, s in enumerate(result.data["slices"]):
            cells = [c for c in svg.cells if svg.slice_of(c) == i]
            out.append((s, cells, [a for a in arrows if a.group == i]))
        return result, out, arrows

    def boxes(self, svg, cells, kind, name):
        return [c for c in cells if c.kind == kind and svg.name_of(c) == norm(name)]

    def sources_of(self, column, kind, name):
        """The boxes an arrow of the slice comes from for name: the box the nearest earlier slice that defines it
        draws, else the boxes of the slice's own column."""
        svg = column.svg
        if (kind, name) not in column.before:
            return self.boxes(svg, column.cells, kind, name)
        defining = [c for c in svg.cells if c.kind == kind and not c.ref and svg.name_of(c) == norm(name)
                    and svg.slice_of(c) < column.at]
        nearest = max(svg.slice_of(c) for c in defining)
        return [c for c in defining if svg.slice_of(c) == nearest]

    def assert_arrow(self, svg, arrows, src, dst, dashed=None):
        found = [a for a in arrows if a.src is src and a.dst is dst and dashed in (None, a.dashed)]
        self.assertEqual(1, len(found), f"no single arrow from {svg.name_of(src)} to {svg.name_of(dst)}")

    def each_slice(self):
        for key in SUBJECTS:
            result, columns, everything = self.columns(key)
            defs, earlier, recorded = definitions(result.data), defined_before(result.data), not_yet_recorded(result.data)
            for i, (s, cells, arrows) in enumerate(columns):
                with self.subTest(f"{key} slice {i} {s['name']}"):
                    yield Column(result.svg, defs, s, cells, arrows, earlier[i], i, everything, recorded[i],
                                 shares_a_column(result.data)[i])

    def drawn_ons(self, column, view):
        """The events a view of the column is built on that it draws an arrow from, the ones a later slice
        records and the ones the slice itself records left out."""
        on = resolve(column.defs, "readmodel", column.svg.name_of(view))["on"]
        own = {name_of_slot(e) for e in column.s.get("events", [])}
        return [e for e in on if e not in column.recorded and e not in own]

    def references(self, column):
        """(reader box, kind, name) of every event and read model the boxes of a slice read from. An automation
        reads its read model alone, no event reaches it."""
        svg, defs, s, cells = column.svg, column.defs, column.s, column.cells
        out = []
        for view in (c for c in cells if c.kind == "readmodel"):
            out += [(view, "event", e) for e in self.drawn_ons(column, view)]
        if s["type"] == "automation":
            auto = next(c for c in cells if c.kind == "automation")
            if "readmodel" in s:
                out.append((auto, "readmodel", name_of_slot(s["readmodel"])))
        return out

    def test_every_read_model_has_an_arrow_from_an_event_box_for_each_event_it_is_built_on(self):
        seen = 0
        for column in self.each_slice():
            svg = column.svg
            for view in (c for c in column.cells if c.kind == "readmodel"):
                for event in self.drawn_ons(column, view):
                    with self.subTest(f"{svg.name_of(view)} on {event}"):
                        seen += 1
                        sources = self.sources_of(column, "event", event)
                        self.assertTrue(any(a.src in sources and a.dst is view for a in column.arrows))
        self.assertGreater(seen, 0)

    def test_every_command_has_an_arrow_to_an_event_box_for_each_event_its_slice_records(self):
        seen = 0
        for column in self.each_slice():
            if column.s["type"] == "stateView":
                continue
            command = next(c for c in column.cells if c.kind == "command")
            for event in column.s["events"]:
                with self.subTest(event if isinstance(event, str) else event["name"]):
                    seen += 1
                    targets = self.boxes(column.svg, column.cells, "event", name_of_slot(event))
                    self.assertTrue(any(a.src is command and a.dst in targets for a in column.arrows))
        self.assertGreater(seen, 0)

    def test_no_arrow_runs_from_an_event_box_into_an_automation_and_the_one_arrow_into_it_is_its_read_models(self):
        seen = 0
        for column in self.each_slice():
            for auto in (c for c in column.cells if c.kind == "automation"):
                seen += 1
                into = [a for a in column.everything if a.dst is auto]
                self.assertEqual([], [column.svg.name_of(a.src) for a in into if a.src.kind == "event"])
                self.assertEqual(["readmodel"] * ("readmodel" in column.s), [a.src.kind for a in into])
        self.assertGreater(seen, 0)

    def test_no_read_model_feeds_a_command_by_a_dashed_arrow_since_it_reaches_the_command_through_a_screen_or_an_automation(self):
        seen = 0
        for column in self.each_slice():
            if column.s["type"] == "stateView":
                continue
            seen += 1
            command = next(c for c in column.cells if c.kind == "command")
            self.assertEqual([], [column.svg.name_of(a.src) for a in column.arrows if a.dst is command and a.dashed])
        self.assertGreater(seen, 0)

    def test_the_slot_read_model_of_an_automation_feeds_the_automation_by_a_dashed_arrow(self):
        seen = 0
        for column in self.each_slice():
            s = column.s
            if s["type"] == "automation" and "readmodel" in s:
                seen += 1
                slot = self.sources_of(column, "readmodel", name_of_slot(s["readmodel"]))
                auto = next(c for c in column.cells if c.kind == "automation")
                self.assertEqual(1, len(slot))
                self.assert_arrow(column.svg, column.arrows, slot[0], auto, dashed=True)
        self.assertGreater(seen, 0)

    def test_every_arrow_starts_left_of_the_box_it_points_at(self):
        for column in self.each_slice():
            for a in column.arrows:
                with self.subTest(f"{column.svg.name_of(a.src)} to {column.svg.name_of(a.dst)}"):
                    self.assertLess(a.src.x, a.dst.x)

    def test_a_reference_to_an_event_or_read_model_an_earlier_slice_defines_is_one_arrow_from_its_box_and_no_copy(self):
        by_arrow = 0
        for column in self.each_slice():
            svg = column.svg
            for reader, kind, name in self.references(column):
                sources = self.sources_of(column, kind, name)
                joining = [a for a in column.everything if a.dst is reader and a.src in sources]
                with self.subTest(f"{svg.name_of(reader)} reads {kind} {name}"):
                    if (kind, name) in column.before:
                        by_arrow += 1
                        self.assertEqual(1, len(sources))
                        self.assertTrue(svg.slice_of(sources[0]) < column.at)
                        self.assertEqual(1, len(joining))
                        self.assertEqual(column.at, joining[0].group)
                        self.assertEqual([], [c for c in column.cells if c.kind == kind and c.ref
                                              and svg.name_of(c) == norm(name) and c.x < reader.x])
                    else:
                        self.assertTrue(sources and all(svg.slice_of(c) == column.at for c in sources))
                        self.assertEqual(1, len(joining))
                        self.assertEqual(svg.column_of(joining[0].src.x), svg.column_of(reader.x))
                        if kind == "event":
                            self.assertTrue(joining[0].src.ref)
        self.assertGreater(by_arrow, 0)

    def test_a_read_model_built_on_an_event_another_flow_defines_draws_one_dashed_copy_and_one_arrow_from_it(self):
        data = {"eventmodel": 1, "title": "Two flows", "flows": [
            {"name": "Pay", "slices": [stateChange("Pay", command="Pay order", event="Paid", stream="Orders")]},
            {"name": "Show", "slices": [
                {"name": "Show paid orders", "type": "stateView",
                 "readmodel": {"name": "Paid orders", "on": ["Paid"]},
                 "screen": {"name": "Paid orders page", "to": "Clerk"}}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw_flow(data, 1)

        view = next(c for c in svg.cells if c.kind == "readmodel")
        copy, = [c for c in svg.cells if c.kind == "event"]
        self.assertTrue(copy.ref)
        self.assertEqual(1, len(self.arrows_between(svg, copy, view)))

    def test_every_box_sits_on_the_flow_step_of_its_kind_inside_the_slice(self):
        """A command sits UNDER steps right of its screen, so it lines up under the page's right edge, and its
        events sit one step after it. The input events at the left end stand a step apart, the lowest leftmost,
        every other box sits right of them, and the output events at the right end stand a step apart, the
        highest leftmost."""
        for column in self.each_slice():
            svg, defs, s, cells = column.svg, column.defs, column.s, column.cells
            base = min(c.x for c in cells)
            under = render.UNDER
            steps = {"stateChange": {"screen": 0, "command": under, "output": under + 1},
                     "stateView": {"readmodel": 1, "screen": 2},
                     "automation": {"readmodel": 1, "automation": 2, "command": 3, "output": 4}}[s["type"]]
            inputs = input_names(defs, s, column.before, column.recorded)
            if column.shares:
                steps = {"command": 2 + under, "output": 3 + under}
            first = 0 if inputs else min(steps[c.kind] for c in cells if c.kind != "event")
            shift = max(len(inputs) - 1, 0)
            events = [c for c in cells if c.kind == "event"]
            left = min(c.x for c in cells if c.kind != "event")
            ins = sorted((c for c in events if c.x < left), key=lambda c: c.x)
            outs = sorted((c for c in events if c.x >= left), key=lambda c: c.x)
            for c in cells:
                with self.subTest(f"{c.kind} {svg.name_of(c)}"):
                    if c not in outs or len(outs) < 2:
                        self.assertEqual(0, (c.x - base) % render.DX)
                    if c.kind != "event":
                        self.assertEqual(steps[c.kind] - first + shift, round((c.x - base) / render.DX))
            with self.subTest("the input events stand a step apart from the left end, the lowest first"):
                self.assertEqual(list(range(len(inputs))), [round((c.x - base) / render.DX) for c in ins])
                self.assertEqual(sorted((c.y for c in ins), reverse=True), [c.y for c in ins])
            with self.subTest("the output events stand at one x, at or right of the step after the command"):
                out = (steps.get("output", 0) - first + shift) * render.DX
                if outs:
                    self.assertEqual(1, len({c.x for c in outs}))
                    self.assertGreaterEqual(outs[0].x - base, out)
                if len(outs) == 1:
                    self.assertEqual(out, outs[0].x - base)
            if len(outs) > 1:
                with self.subTest("the trunk 15 px left of the output events lies within the command's bottom edge"):
                    command = max((c for c in cells if c.kind == "command"), key=lambda c: c.x)
                    self.assertGreaterEqual(outs[0].x - 15, command.x)
                    self.assertLessEqual(outs[0].x - 15, command.x + command.w - 15)

    def test_each_slice_is_one_group_in_file_order_holding_exactly_its_boxes_and_arrows(self):
        for key in SUBJECTS:
            with self.subTest(key):
                result = drawn(key)
                svg = result.svg
                expected, column_of = expected_cells(result.data), column_indexes(result.data)
                self.assertEqual(len(result.data["slices"]), len(svg.slice_els))
                arrows = self.arrows(svg)
                for i, group in enumerate(svg.slice_els):
                    with self.subTest(f"slice {i}"):
                        cells = [c for c in svg.cells if svg.slice_of(c) == i]
                        self.assertEqual(Counter({(k, norm(n), r): c for (k, n, r), c in expected[i].items()}),
                                         Counter((c.kind, svg.name_of(c), c.ref) for c in cells))
                        self.assertEqual({column_of[i]}, {svg.column_of(c.x) for c in cells})
                        mine = [a for a in arrows if a.group == i]
                        self.assertEqual({column_of[i]}, {svg.column_of(a.dst.x) for a in mine})
                        self.assertTrue(all(svg.column_of(a.src.x) <= column_of[i] for a in mine))
                        shapes = [e for j, e in enumerate(svg.kids) if svg.slice_of(j) == i]
                        self.assertEqual({"rect", "text", "path"}, {local(e.tag) for e in shapes} - {"circle"})
                        self.assertTrue(all(e.get("class", "").startswith("em-wf-") for e in shapes
                                            if local(e.tag) == "circle"))
                        self.assertEqual({STICKY_GROUP}, {e.get("class") for e in group if local(e.tag) == "g"})
                with self.subTest("nothing but slices holds a box or an arrow"):
                    self.assertTrue(all(svg.slice_of(c) is not None for c in svg.cells))
                    self.assertTrue(all(svg.slice_of(svg.kids.index(e)) is not None for e in svg.edges))
                    self.assertEqual([None], list({svg.slice_of(r) for r in svg.bands + svg.legend}))

    def test_an_input_event_is_drawn_once_per_slice_as_a_reference_at_the_first_step(self):
        for column in self.each_slice():
            base = min(c.x for c in column.cells)
            inputs = [c for c in column.cells if c.kind == "event" and c.x == base]
            wanted = input_names(column.defs, column.s, column.before, column.recorded)
            with self.subTest("one box per input name"):
                self.assertEqual(sorted(norm(n) for n in wanted), sorted(column.svg.name_of(c) for c in inputs))
            with self.subTest("every input is a reference"):
                self.assertTrue(all(c.ref for c in inputs))

    def test_an_event_that_is_input_and_output_of_one_slice_gets_the_one_box_of_its_output_and_no_arrow_into_its_read_model(self):
        """The event is another flow's, yet the slice records it itself, so its read model is built on the event
        it records, with no dashed copy beside the list."""
        data = {"eventmodel": 1, "title": "Loop", "flows": [
            {"name": "Set", "slices": [stateChange("Seed", command="Seed it", event="Ticked", stream="Clock")]},
            {"name": "Loop", "slices": [
                {"name": "Again", "type": "automation", "readmodel": {"name": "Ticks to repeat", "on": ["Ticked"]},
                 "automation": {"name": "Looper", "on": ["Ticked"]},
                 "command": {"name": "Tick again"}, "events": ["Ticked"]}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw_flow(data)

        command = next(c for c in svg.cells if c.kind == "command")
        todo = next(c for c in svg.cells if c.kind == "readmodel")
        boxes = [c for c in svg.cells if c.kind == "event" and svg.name_of(c) == "Ticked"]
        self.assertEqual(1, len(boxes))
        self.assertGreater(boxes[0].x, command.x)
        arrows = self.arrows(svg)
        self.assertTrue(any(a.src is command and a.dst is boxes[0] for a in arrows))
        self.assertEqual([], [a for a in arrows if a.dst is todo])

    def test_an_event_the_slice_records_and_its_own_read_model_is_built_on_has_one_box_in_the_slice_and_no_arrow_into_the_read_model(self):
        data = {"eventmodel": 1, "title": "Reminders", "slices": [
            stateChange("Place", command="Place order", event="Placed", stream="Orders"),
            {"name": "Remind", "type": "automation",
             "readmodel": {"name": "Orders to remind about", "on": ["Placed", "Reminded"]},
             "automation": {"name": "Reminder", "on": ["Placed", "Reminded"], "wait": {"until": "a day later"}},
             "command": {"name": "Send reminder"}, "events": [{"name": "Reminded", "stream": "Orders"}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        remind = [c for c in svg.cells if svg.slice_of(c) == 1]
        todo = next(c for c in remind if c.kind == "readmodel")
        with self.subTest("the event shows once in the slice, under the command"):
            reminded = [c for c in remind if c.kind == "event" and svg.name_of(c) == "Reminded"]
            command = next(c for c in remind if c.kind == "command")
            self.assertEqual(1, len(reminded))
            self.assertFalse(reminded[0].ref)
            self.assertGreater(reminded[0].x, command.x)
        with self.subTest("the one arrow into the read model comes from the earlier slice's box"):
            into = [(start.kind, svg.name_of(start), svg.slice_of(start)) for _, start, end in connect(self, svg)
                    if end is todo]
            self.assertEqual([("event", "Placed", 0)], into)

    def test_one_event_feeding_two_read_models_draws_one_arrow_to_each(self):
        data = {"eventmodel": 1, "title": "Two lists", "slices": [
            stateChange("Place", command="Place order", event="Placed", stream="Orders"),
            {"name": "Show open orders", "type": "stateView", "readmodel": {"name": "Open orders", "on": ["Placed"]},
             "screen": {"name": "Open orders page", "to": "Clerk"}},
            {"name": "Show the queue", "type": "stateView", "readmodel": {"name": "Order queue", "on": ["Placed"]},
             "screen": {"name": "Queue page", "to": "Clerk"}}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        placed, = [c for c in svg.cells if c.kind == "event" and svg.name_of(c) == "Placed"]
        for name in ("Open orders", "Order queue"):
            with self.subTest(name):
                view, = [c for c in svg.cells if c.kind == "readmodel" and svg.name_of(c) == name]
                self.assertEqual(1, len(self.arrows_between(svg, placed, view)))
        self.assertEqual(2, len([1 for _, start, end in connect(self, svg) if start is placed]))

    def arrows_between(self, svg, src, dst):
        return [a for a in self.arrows(svg) if a.src is src and a.dst is dst]


def valid_models():
    """(label, data, stories dir) of the example and every fixture the validator accepts, the stories dir it needed."""
    found = [("example", EXAMPLE, EXAMPLE_STORIES)]
    found += [(path.name, path, None) for path in sorted(FIXTURES.glob("*.eventmodel.yml"))]
    for label, path, stories in found:
        data, findings = model.check(path, stories)
        if not findings:
            yield label, data, stories


def pictures(tmp):
    """(label, picture) of every flow of the example and of every fixture the validator accepts."""
    for label, data, stories in valid_models():
        parsed = model.Model(data)
        for flow in parsed.flows():
            text, crossed = render.render_svg(parsed, flow, stories or tmp)
            yield f"{label} {flow.name}", Svg(text), crossed


def edge_points(case, svg):
    return [polyline(case, edge.get("d")) for edge in svg.edges]


def between_slices(svg, points):
    return svg.column_of(points[0][0]) != svg.column_of(points[-1][0])


def track_of(svg, points):
    """The y of the one stretch of an arrow between slices that runs along the corridor under the last lane."""
    found = {a[1] for a, b in segments(points) if a[1] == b[1] and a[1] > svg.bottom}
    assert len(found) == 1, f"{points} runs along {len(found)} corridor tracks"
    return found.pop()


def text_box(t):
    """The rectangle a text line is estimated to fill: x1, y1, x2, y2."""
    size = 11 if set(t.classes) & {"em-sub", "em-note", "em-wf-label", "em-wf-text", "em-wf-url"} else 14
    width = len(t.s) * render.UNIT[size]
    left = t.x - width if t.anchor == "end" else t.x
    return left, t.y - size * 0.8, left + width, t.y + size * 0.25


def runs_through(seg, box):
    (x1, y1), (x2, y2) = seg
    return max(x1, x2) > box[0] and min(x1, x2) < box[2] and max(y1, y2) > box[1] and min(y1, y2) < box[3]


class CorridorTest(RenderCase):
    """An event or read model an earlier slice of the flow defines reaches the slice that reads it by one arrow
    that drops from the bottom of its box into a corridor under the last stream lane, runs right and rises into
    the reader. The corridor exists only for a flow with such an arrow."""

    ABOVE = 22  # the legend starts this far under the lanes and the corridor

    def two_columns_apart(self):
        """A, B record events, C reads the one A records, D the one B records: the two arrows overlap in column B."""
        return {"eventmodel": 1, "title": "Overlap", "slices": [
            stateChange("A", command="Do A", event="E0", stream="S0"),
            stateChange("B", command="Do B", event="E1", stream="S1"),
            {"name": "C", "type": "stateView", "readmodel": {"name": "R2", "on": ["E0"]},
             "screen": {"name": "L2", "to": "Staff"}},
            {"name": "D", "type": "stateView", "readmodel": {"name": "R3", "on": ["E1"]},
             "screen": {"name": "L3", "to": "Staff"}}]}

    def nested(self):
        """The arrow from A to D spans three columns and the one from B to C spans one, inside it."""
        data = self.two_columns_apart()
        data["slices"][2]["readmodel"]["on"] = ["E1"]
        data["slices"][3]["readmodel"]["on"] = ["E0"]
        return data

    def test_a_flow_without_an_arrow_between_slices_has_no_corridor(self):
        seen = 0
        for label, svg, _ in pictures(self.tmp):
            points = edge_points(self, svg)
            if any(between_slices(svg, p) for p in points):
                continue
            seen += 1
            with self.subTest(label):
                self.assertEqual([], [p for p in points if any(y > svg.bottom for _, y in p)])
                self.assertEqual(svg.bottom + self.ABOVE, min(r.y for r in svg.legend))
        self.assertGreaterEqual(seen, 14)

    def test_the_corridor_is_one_band_under_the_last_lane_with_a_track_for_each_arrow_between_slices(self):
        seen = 0
        for label, svg, _ in pictures(self.tmp):
            tracks = [p for p in edge_points(self, svg) if between_slices(svg, p)]
            if not tracks:
                continue
            seen += 1
            height = render.CORRIDOR_H + render.LANE_DX * (len(tracks) - 1)
            with self.subTest(label):
                ys = [track_of(svg, p) for p in tracks]
                self.assertTrue(all(svg.bottom < y < svg.bottom + height for y in ys), (svg.bottom, height, ys))
                self.assertEqual(svg.bottom + height + self.ABOVE, min(r.y for r in svg.legend))
        self.assertGreater(seen, 5)

    def test_the_last_lane_is_a_stream_lane_and_the_corridor_comes_after_it(self):
        for key in SUBJECTS:
            with self.subTest(key):
                svg = drawn(key).svg
                self.assertNotIn(svg.lane_labels()[-1], ("Commands and views", "Automations"))
                bottoms = [y for p in edge_points(self, svg) for _, y in p]
                self.assertGreater(max(bottoms), svg.bottom)
                self.assertEqual(svg.bottom, max(b.y + b.h for b in svg.bands))

    def assert_tracks_follow_span_then_columns(self, svg):
        found = []
        for p in edge_points(self, svg):
            if between_slices(svg, p):
                src, dst = svg.column_of(p[0][0]), svg.column_of(p[-1][0])
                found.append((track_of(svg, p), dst - src, src, dst))
        self.assertEqual(len(found), len({y for y, *_ in found}), "two arrows share a track")
        keys = [key for _, *key in sorted(found)]
        self.assertEqual(sorted(keys), keys)
        return found

    def test_no_two_arrows_between_slices_share_a_track_and_the_tracks_run_by_span_then_source_then_target_column(self):
        seen = 0
        for key in SUBJECTS:
            with self.subTest(key):
                seen += len(self.assert_tracks_follow_span_then_columns(drawn(key).svg))
        self.assertGreater(seen, 10)

    def test_a_shorter_arrow_takes_a_higher_track_than_a_longer_one_that_starts_further_left(self):
        found = self.assert_tracks_follow_span_then_columns(self.draw(self.nested()))

        self.assertEqual([(1, 2), (0, 3)], [(src, dst) for _, _, src, dst in sorted(found)])

    def test_of_two_arrows_of_one_span_the_one_from_the_left_column_takes_the_higher_track(self):
        found = self.assert_tracks_follow_span_then_columns(self.draw(self.two_columns_apart()))

        self.assertEqual([(0, 2), (1, 3)], [(src, dst) for _, _, src, dst in sorted(found)])

    def test_an_arrow_between_slices_rises_into_the_bottom_of_its_box_or_up_the_left_margin_of_its_column(self):
        bottom, margin = 0, 0
        for key in SUBJECTS:
            svg = drawn(key).svg
            for points, start, end in connect(self, svg):
                if not between_slices(svg, points):
                    continue
                with self.subTest(f"{key} {svg.name_of(start)} to {svg.name_of(end)}"):
                    last, before = segments(points)[-1], segments(points)[-2]
                    if last[0][0] == last[1][0]:
                        bottom += 1
                        self.assertEqual(end.y + end.h, last[1][1])
                        self.assertGreater(last[1][0], end.x)
                        self.assertLess(last[1][0], end.x + end.w)
                        self.assertGreater(last[0][1], last[1][1])
                    else:
                        margin += 1
                        column = svg.column_of(end.x)
                        wall = min(c.x for c in svg.cells if svg.column_of(c.x) == column)
                        self.assertEqual(end.x, last[1][0])
                        self.assertEqual(before[0][0], before[1][0])
                        self.assertTrue(svg.column_bounds(column)[0] < before[0][0] < wall, (before, wall))
                        self.assertGreater(before[0][1], before[1][1])
        self.assertGreater(bottom, 0)
        self.assertGreater(margin, 0)

    def test_an_arrow_with_a_wait_label_rises_by_the_margin_and_its_label_sits_above_the_corridor_clear_of_every_arrow(self):
        seen = inside = 0
        for key in SUBJECTS:
            result = drawn(key)
            svg = result.svg
            labelled = svg.wait_labels()
            if not labelled:
                continue
            with self.subTest(key):
                for column in labelled:
                    into = [(points, end, start) for points, start, end in connect(self, svg)
                            if end.kind == "automation" and svg.column_of(end.x) == column]
                    (points, end, start), = into
                    self.assertEqual("readmodel", start.kind, "the label hangs on the arrow from the to-do list")
                    if between_slices(svg, points):
                        seen += 1
                        last = segments(points)[-1]
                        self.assertEqual(end.x, last[1][0], "a wait arrow rises up the margin and enters from the left")
                        self.assertEqual(last[0][1], last[1][1])
                    else:
                        inside += 1
                for t in (t for t in svg.texts if "em-note" in t.classes and t.anchor == "end"):
                    box = text_box(t)
                    self.assertLess(box[3], svg.bottom, "the label sits above the corridor")
                    for points in edge_points(self, svg):
                        for seg in segments(points):
                            self.assertFalse(runs_through(seg, box), f"{seg} runs through {t.s!r}")
        self.assertGreater(seen, 0)
        self.assertGreater(inside, 0)

    def test_a_tall_wait_label_still_sits_above_the_corridor_and_clear_of_every_arrow(self):
        data = {"eventmodel": 1, "title": "Long wait", "slices": [
            stateChange("Start", command="Start it", event="Started", stream="Orders"),
            {"name": "Show", "type": "stateView", "readmodel": {"name": "Nudges due", "on": ["Started"]},
             "screen": {"name": "Nudge page", "to": "Staff"}},
            {"name": "Nudge", "type": "automation", "readmodel": "Nudges due",
             "automation": {"name": "Nudger", "on": ["Started"], "wait": {"until": "a long reason to wait " * 60}},
             "command": {"name": "Nudge"}, "events": [{"name": "Nudged", "stream": "Notifications"}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        label = [t for t in svg.texts if "em-note" in t.classes and t.anchor == "end"]
        self.assertGreater(len(label), 60)
        with self.subTest("the one arrow into the automation is between slices"):
            into = [points for points, start, end in connect(self, svg) if end.kind == "automation"]
            self.assertEqual([True], [between_slices(svg, p) for p in into])
        for t in label:
            box = text_box(t)
            with self.subTest(t.s):
                self.assertLess(box[3], svg.bottom)
                for points in edge_points(self, svg):
                    for seg in segments(points):
                        self.assertFalse(runs_through(seg, box), f"{seg} runs through {t.s!r}")

    def test_no_arrow_between_slices_runs_through_any_text(self):
        for key in SUBJECTS:
            svg = drawn(key).svg
            for points in edge_points(self, svg):
                if between_slices(svg, points):
                    for seg in segments(points):
                        for t in svg.texts:
                            if t.y < svg.rules[0]:
                                continue
                            with self.subTest(f"{key} {points} {t.s}"):
                                self.assertFalse(runs_through(seg, text_box(t)))

    def test_the_joined_path_is_drawn_in_the_slice_that_reads_and_not_in_the_one_it_comes_from(self):
        seen = 0
        for key in SUBJECTS:
            svg = drawn(key).svg
            for edge, (points, start, end) in zip(svg.edges, connect(self, svg)):
                if between_slices(svg, points):
                    seen += 1
                    with self.subTest(f"{key} {svg.name_of(start)} to {svg.name_of(end)}"):
                        self.assertEqual(svg.slice_of(end), svg.slice_of(svg.kids.index(edge)))
                        self.assertLess(svg.slice_of(start), svg.slice_of(end))
        self.assertGreater(seen, 10)

    def test_the_example_draws_one_arrow_into_its_read_model_and_it_runs_from_an_earlier_slice(self):
        svg = drawn("example").svg
        into = [(svg.name_of(start), start.ref, between_slices(svg, points))
                for points, start, end in connect(self, svg) if svg.name_of(end) == "Amount due"]

        self.assertEqual([("Order rung up", False, True)], into)

    def test_the_example_draws_no_arrow_into_the_to_do_list_from_the_event_its_own_slice_records(self):
        svg = drawn("example").svg
        into = [(svg.name_of(start), start.ref, svg.slice_of(start), between_slices(svg, points))
                for points, start, end in connect(self, svg) if svg.name_of(end) == "Receipts to print"]

        with self.subTest("the only arrow into the list is from Order paid, recorded by an earlier slice"):
            self.assertEqual([("Order paid", False, 3, True)], into)
        with self.subTest("the event the slice records is drawn once, under the command, and no box of it feeds the list"):
            printed = [c for c in svg.cells if svg.name_of(c) == "Receipt printed"]
            self.assertEqual([(4, False)], [(svg.slice_of(c), c.ref) for c in printed])

    def test_references_to_an_element_another_flow_defines_stay_dashed_copies_and_no_arrow_leaves_their_flow(self):
        run = run_render(self.write("flows.eventmodel.yml", FLOWS.read_text(encoding="utf-8")))
        self.assertEqual(0, run.returncode, run.stderr)
        svg = Svg((self.tmp / "flows.eventmodel.card-declined.svg").read_text(encoding="utf-8"))
        others = ("Card terminal", "Unpaid orders", "Order rung up")

        with self.subTest("what the other flow defines is drawn dashed, and the automation hears no copy of its event"):
            self.assertEqual({("screen", "Card terminal"): True},
                             {(c.kind, svg.name_of(c)): c.ref for c in svg.cells if svg.name_of(c) in others})
        with self.subTest("no arrow runs from or to such a copy between slices"):
            joined = [(svg.name_of(start), svg.name_of(end)) for points, start, end in connect(self, svg)
                      if between_slices(svg, points)]
            self.assertEqual([("Card declined", "Cards to retry"), ("Card declined", "Declined orders")], joined)

    def test_a_read_model_an_automation_names_that_another_flow_defines_stays_a_dashed_copy_with_one_arrow_to_the_automation(self):
        data = {"eventmodel": 1, "title": "Two flows", "flows": [
            {"name": "Pay", "slices": [
                stateChange("Pay", command="Pay order", event="Paid", stream="Orders"),
                {"name": "Show", "type": "stateView", "readmodel": {"name": "Unpaid orders", "on": ["Paid"]},
                 "screen": {"name": "Unpaid page", "to": "Staff"}}]},
            {"name": "Remind", "slices": [
                {"name": "Remind", "type": "automation", "readmodel": "Unpaid orders",
                 "automation": {"name": "Reminder", "on": ["Paid"]}, "command": {"name": "Send reminder"},
                 "events": [{"name": "Reminded", "stream": "Log"}]}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw_flow(data, 1)

        todo = next(c for c in svg.cells if c.kind == "readmodel")
        printer = next(c for c in svg.cells if c.kind == "automation")
        self.assertTrue(todo.ref)
        self.assertEqual([("readmodel", True)], [(start.kind, start.ref) for _, start, end in connect(self, svg)
                                                  if end is printer])

    def test_an_event_a_later_slice_records_gets_no_dashed_copy_in_a_view_and_no_arrow_runs_back_in_time(self):
        svg = self.draw({"eventmodel": 1, "title": "Shown twice", "slices": [
            stateChange("Ring up", command="Ring up order", event="Order rung up", stream="Orders"),
            {"name": "Early", "type": "stateView", "readmodel": {"name": "Unpaid orders", "on": ["Order rung up", "Order paid"]},
             "screen": {"name": "Early screen", "to": "Staff"}},
            stateChange("Pay", command="Pay order", event="Order paid", stream="Payments"),
            {"name": "Late", "type": "stateView", "readmodel": "Unpaid orders",
             "screen": {"name": "Late screen", "to": "Staff"}}]})
        paid = [c for c in svg.cells if svg.name_of(c) == "Order paid"]
        views = [c for c in svg.cells if svg.name_of(c) == "Unpaid orders"]
        early = next(c for c in views if svg.slice_of(c) == 1)
        late = next(c for c in views if svg.slice_of(c) == 3)

        with self.subTest("the one box for the event is the one the later slice records"):
            self.assertEqual([(2, False)], [(svg.slice_of(c), c.ref) for c in paid])
        with self.subTest("no arrow runs from it into the view that sits left of it, one runs into the view after it"):
            self.assertLess(early.x, paid[0].x)
            arrows = [(start, end) for points, start, end in connect(self, svg) if start is paid[0]]
            self.assertEqual([], [a for a in arrows if a[1] is early])
            self.assertEqual(1, len([a for a in arrows if a[1] is late]))
        with self.subTest("every arrow runs forward in time"):
            for points, start, end in connect(self, svg):
                self.assertLessEqual(svg.column_of(start.x), svg.column_of(end.x), points)

    def test_an_event_no_slice_of_the_flow_records_keeps_its_dashed_copy_in_a_view(self):
        data = {"eventmodel": 1, "title": "Elsewhere", "flows": [
            {"name": "Set", "slices": [stateChange("Pay", command="Pay order", event="Paid")]},
            {"name": "Show", "slices": [
                {"name": "List", "type": "stateView", "readmodel": {"name": "Paid orders", "on": ["Paid"]},
                 "screen": {"name": "Paid list", "to": "Staff"}}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw_flow(data)

        copy = next(c for c in svg.cells if svg.name_of(c) == "Paid")
        view = next(c for c in svg.cells if c.kind == "readmodel")
        self.assertTrue(copy.ref)
        self.assertEqual([(copy, view)], [(start, end) for _, start, end in connect(self, svg)
                                          if end is view])

    def test_an_event_a_view_names_that_the_same_slice_records_is_drawn_once_as_the_slices_own_output_and_has_no_arrow_into_the_view(self):
        data = {"eventmodel": 1, "title": "Same slice", "slices": [
            {"name": "Retry", "type": "automation", "automation": {"name": "Retrier", "schedule": "0 * * * *"},
             "readmodel": {"name": "Declined orders", "on": ["Declined"]},
             "command": {"name": "Charge again"}, "events": [{"name": "Declined", "stream": "Log"}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        svg = self.draw(data)

        with self.subTest("the event is drawn once, as the slice's own output"):
            self.assertEqual([("Declined", False)],
                             sorted((svg.name_of(c), c.ref) for c in svg.cells if c.kind == "event"))
        with self.subTest("no arrow runs into the view"):
            view = next(c for c in svg.cells if c.kind == "readmodel")
            self.assertEqual([], [1 for _, start, end in connect(self, svg) if end is view])

    def test_the_example_the_flows_two_pictures_and_every_clean_fixture_cross_nothing_and_draw_no_warning(self):
        loud = {"ten-slices-six-lanes.eventmodel.yml", "refund-change-story.eventmodel.yml"}
        seen = 0
        for label, svg, crossed in pictures(self.tmp):
            if label.split(" ")[0] in loud:
                continue
            seen += 1
            with self.subTest(label):
                self.assertEqual([], crossed)
                edges = edge_points(self, svg)
                for i, a in enumerate(edges):
                    for b in edges[i + 1:]:
                        self.assertFalse(any(crosses(x, y) for x in segments(a) for y in segments(b)), (a, b))
        self.assertGreaterEqual(seen, 20)
        for key in ("example", "reminder"):
            with self.subTest(key):
                self.assertEqual("", drawn(key).run.stderr)
        run = run_render(self.write("flows.eventmodel.yml", FLOWS.read_text(encoding="utf-8")))
        self.assertEqual((0, ""), (run.returncode, run.stderr))

    def test_the_two_fixtures_that_cannot_avoid_it_draw_crossings_and_warn(self):
        for name in ("ten-slices-six-lanes", "refund-change-story"):
            with self.subTest(name):
                svg = next(s for label, s, _ in pictures(self.tmp) if label.startswith(name))
                edges = edge_points(self, svg)
                found = sum(crosses(x, y) for i, a in enumerate(edges) for b in edges[i + 1:]
                            for x in segments(a) for y in segments(b))
                self.assertGreater(found, 0)


# ----------------------------------------------------------------------------- wait and schedule


class WaitAndScheduleTest(RenderCase):
    def expected_waits(self, data):
        out = {}
        for i, s in zip(column_indexes(data), data["slices"]):
            wait = s["type"] == "automation" and isinstance(s["automation"], dict) and s["automation"].get("wait")
            if wait:
                parts = [wait["until"]] if "until" in wait else []
                if wait.get("unless"):
                    parts.append("unless " + ", ".join(wait["unless"]))
                out[i] = norm(" ".join(parts))
        return out

    def test_the_wait_text_and_the_unless_events_label_the_arrow_into_the_automation(self):
        for key in ("counter", "reminder"):
            with self.subTest(key):
                result = drawn(key)
                labels = result.svg.wait_labels()
                expected = self.expected_waits(result.data)
                with self.subTest("each wait automation has exactly its label"):
                    self.assertTrue(expected)
                    self.assertEqual(expected, labels)
                with self.subTest("a text line starts with unless"):
                    lines = [t.s for t in result.svg.texts if "em-note" in t.classes and t.anchor == "end"]
                    self.assertTrue([s for s in lines if s.startswith("unless")], lines)

    def test_a_wait_without_unless_shows_the_until_text_and_no_unless_line(self):
        data = {"eventmodel": 1, "title": "Until only", "slices": [
            stateChange("Open", event="Opened"),
            {"name": "Remind", "type": "automation", "readmodel": {"name": "Reminders due", "on": ["Opened"]},
             "automation": {"name": "Reminder", "on": ["Opened"], "wait": {"until": "an hour later"}},
             "command": {"name": "Send reminder"}, "events": [{"name": "Reminded", "stream": "Log"}]}]}

        svg = self.draw(data)

        self.assertEqual({1: "an hour later"}, svg.wait_labels())

    def assert_wait_label_stays_inside(self, data, until):
        svg = self.draw(data)

        label = [t for t in svg.texts if "em-note" in t.classes and t.anchor == "end"]
        with self.subTest("the label wraps into many lines and keeps every word"):
            self.assertGreater(len(label), 10)
            self.assertEqual(norm(until + " unless Opened, Closed"), svg.wait_labels()[svg.column_of(label[0].x)])
        with self.subTest("every line sits below the header rule and above the bottom of the last lane"):
            for t in label:
                self.assertTrue(svg.rules[0] < t.y < svg.bottom, f"{t.s!r} at y={t.y} is outside {svg.rules[0]}..{svg.bottom}")
        with self.subTest("every text sits inside the viewBox"):
            for t in svg.texts:
                left = t.x - render.measure(t.s, 11) if t.anchor == "end" else t.x
                self.assertTrue(0 <= t.y <= svg.view[3] and 0 <= left <= svg.view[2], f"{t.s!r} is outside the viewBox")
        with self.subTest("the last lane is tall enough for every line of the label"):
            self.assertGreaterEqual(svg.bottom - svg.rules[0], len(label) * LINE_HEIGHT["em-note"])
        with self.subTest("no line of the label reaches into the time band"):
            self.assert_label_clear_of_the_time_band(svg, label)

    def assert_label_clear_of_the_time_band(self, svg, label):
        mid = float(svg.timelines[0].get("y1"))
        band = (mid - render.TIMELINE_H / 2, mid + render.TIMELINE_H / 2)
        size, lh = 11, LINE_HEIGHT["em-note"]
        for t in label:
            top = t.y - round((lh + size * 0.7) / 2)
            self.assertTrue(top + lh <= band[0] or top >= band[1],
                            f"{t.s!r} spans {top}..{top + lh}, inside the time band {band[0]}..{band[1]}")

    def test_a_long_wait_label_in_the_middle_of_the_picture_stays_inside_the_lanes_and_the_picture(self):
        until = " ".join(f"word{i:02d}" for i in range(43))
        data = {"eventmodel": 1, "title": "Long wait", "slices": [
            stateChange("Open", event="Opened"),
            {"name": "Remind", "type": "automation", "readmodel": {"name": "Reminders due", "on": ["Opened"]},
             "automation": {"name": "Reminder", "on": ["Opened"],
                            "wait": {"until": until, "unless": ["Opened", "Closed"]}},
             "command": {"name": "Send reminder"}, "events": [{"name": "Reminded", "stream": "Log"}]},
            stateChange("Close", command="Close it", event="Closed", stream="Log")]}
        self.assertGreaterEqual(len(until), 300)

        self.assert_wait_label_stays_inside(data, until)

    def test_a_long_wait_label_whose_arrow_is_near_the_top_starts_below_the_header_rule(self):
        until = " ".join(f"word{i:02d}" for i in range(43))
        data = {"eventmodel": 1, "title": "Top wait", "slices": [
            {"name": "Remind", "type": "automation", "readmodel": {"name": "Reminders due", "on": ["Opened"]},
             "automation": {"name": "Reminder", "on": ["Opened"],
                            "wait": {"until": until, "unless": ["Opened", "Closed"]}},
             "command": {"name": "Send reminder"},
             "events": [{"name": "Opened", "stream": "Log"}, {"name": "Closed", "stream": "Log"}]}]}
        self.assertEqual(0, run_validate_layout(self.write_model(data)).returncode)

        self.assert_wait_label_stays_inside(data, until)

    def rising_wait(self, words):
        """A wait automation whose name is WORDS words long, drawn, with the y values of the arrow into it."""
        data = {"eventmodel": 1, "title": "Rising wait", "slices": [
            stateChange("Open", event="Opened"),
            {"name": "Remind", "type": "automation", "readmodel": {"name": "Reminders due", "on": ["Opened"]},
             "automation": {"name": " ".join(["Reminder sender with words"] * words), "on": ["Opened"],
                            "wait": {"until": "ten minutes later"}},
             "command": {"name": "Send reminder"}, "events": [{"name": "Reminded", "stream": "Log"}]}]}
        svg = self.draw(data)
        mid = float(svg.timelines[0].get("y1"))
        automation = next(c for c in svg.cells if c.kind == "automation")
        paths = [polyline(self, e.get("d")) for e in svg.edges]
        ys = [y for _, y in next(p for p in paths if automation.x <= p[-1][0] <= automation.x + automation.w
                                 and automation.y <= p[-1][1] <= automation.y + automation.h and p[0][1] > mid)]
        return svg, mid, ys

    def test_a_wait_label_whose_arrow_rises_through_the_time_line_is_moved_clear_of_the_time_band(self):
        # a longer automation name makes a taller sticky, which moves the middle of the rise up past the time line
        for words in range(1, 9):
            svg, mid, ys = self.rising_wait(words)
            if abs((min(ys) + max(ys)) / 2 - mid) < render.TIMELINE_H / 2:
                break
        else:
            self.fail("no automation name puts the middle of the rise inside the time band")

        label = [t for t in svg.texts if "em-note" in t.classes and t.anchor == "end"]
        with self.subTest("the label keeps its text"):
            self.assertEqual({1: "ten minutes later"}, svg.wait_labels())
        with self.subTest("the label sits clear of the time band"):
            self.assert_label_clear_of_the_time_band(svg, label)

    def test_a_scheduled_automation_shows_its_cron_text(self):
        result = drawn("counter")
        sweeper = next(c for c in result.svg.cells if result.svg.name_of(c) == "Refund sweeper")

        subs = [t.s for t in result.svg.group(sweeper) if "em-sub" in t.classes]

        self.assertEqual(["cron */15 * * * *"], subs)


# ----------------------------------------------------------------------------- text fits


LONG_WORD = "Abcdefghijklmnopqrstuvwxyzabcdefghijklmnopqrstuvwxyzabcdefgh"
LONG_METHOD = "ReconciliationService.reconcileTheDayEnd"


class TextFitsTest(RenderCase):
    def assert_texts_fit(self, svg):
        for cell in svg.cells:
            group = svg.group(cell)
            name = svg.name_of(cell)
            with self.subTest(f"{cell.kind} {name}"):
                self.assertLessEqual(sum(LINE_HEIGHT[c] for t in group for c in t.classes if c in LINE_HEIGHT),
                                     cell.h, "the lines are taller than the box")
                for t in group:
                    self.assertTrue(cell.holds(t.x, t.y), f"{t.s!r} is anchored outside {name}")
                for t in group:
                    if "em-name" in t.classes or "em-sub" in t.classes:
                        size = 11 if "em-sub" in t.classes else 14
                        self.assertLessEqual(render.measure(t.s, size), render.TEXT_W, f"{t.s!r} is wider than its box")
                    if "em-wf-heading" in t.classes:
                        self.assertLessEqual(render.measure(t.s, 14), render.SCREEN_IN, f"{t.s!r} is wider than its page")

    def test_the_lines_of_every_box_fit_its_height_and_stay_anchored_inside_it(self):
        for key in SUBJECTS:
            with self.subTest(key):
                self.assert_texts_fit(drawn(key).svg)

    def test_unbroken_words_wrap_into_several_lines_without_losing_a_character_and_the_box_grows(self):
        self.assertEqual((60, 40), (len(LONG_WORD), len(LONG_METHOD)))
        long = {"eventmodel": 1, "title": "Long words", "slices": [
            stateChange("Long", command={"name": LONG_WORD},
                        event=LONG_WORD[::-1].capitalize(), stream=LONG_METHOD.replace(".", "X"),
                        screen={"name": "Form", "to": "Staff", "shows": [LONG_WORD], "asks": [LONG_METHOD]})]}
        short = {"eventmodel": 1, "title": "Long words", "slices": [
            stateChange("Long", command={"name": "Cmd"}, event="Evt",
                        screen={"name": "Form", "to": "Staff", "shows": ["Show"], "asks": ["Ask"]})]}

        svg = self.draw(long)
        plain = self.draw(short)
        command = next(c for c in svg.cells if c.kind == "command")
        small = next(c for c in plain.cells if c.kind == "command")
        screen = next(c for c in svg.cells if c.kind == "screen")
        name_lines = [t for t in svg.group(command) if "em-name" in t.classes]

        with self.subTest("the name wraps into several lines"):
            self.assertGreater(len(name_lines), 1)
            self.assertEqual(LONG_WORD, "".join(t.s for t in name_lines))
        with self.subTest("the shows and asks lines keep every character"):
            labels = "".join(t.s for t in svg.group(screen) if set(t.classes) & {"em-wf-text", "em-wf-label"})
            self.assertEqual(LONG_WORD + LONG_METHOD, labels)
        with self.subTest("the box is taller than the box of a short name"):
            self.assertGreater(command.h, small.h)
        with self.subTest("every box still fits its lines"):
            self.assert_texts_fit(svg)
        with self.subTest("every lane band holds the lines of its label"):
            for band, label in zip(svg.bands, svg.lane_labels()):
                inside = [t for t in svg.texts if "em-lane-label" in t.classes and band.y <= t.y < band.y + band.h]
                self.assertEqual(squeeze(label), squeeze("".join(t.s for t in inside)))
                self.assertLessEqual(len(inside) * 18, band.h)

    def test_wrap_keeps_every_character_and_fits_each_line_by_estimate(self):
        texts = ["Ring up order", LONG_WORD, LONG_METHOD, "word " * 12, "注文を受ける" * 5, "A" * 30 + " " + "b" * 3]
        for size in (14, 11):
            for text in texts:
                with self.subTest(f"{size}px {text[:20]!r}"):
                    lines = render.wrap(text, size, render.TEXT_W)
                    self.assertEqual(squeeze(text), squeeze("".join(lines)))
                    self.assertTrue(all(render.measure(line, size) <= render.TEXT_W for line in lines), lines)

    def test_wrap_of_nothing_is_one_empty_line(self):
        self.assertEqual([""], render.wrap("", 14, render.TEXT_W))

    def test_esc_escapes_markup_and_replaces_characters_xml_cannot_hold(self):
        with self.subTest("markup"):
            self.assertEqual("a&lt;b&amp;c&quot;d&gt;", render.esc('a<b&c"d>'))
        with self.subTest("a control character"):
            self.assertEqual("a�b", render.esc("a\u0007b"))
        with self.subTest("tab, LF and CR stay, as references an attribute keeps"):
            self.assertEqual("a&#9;b&#10;c&#13;d", render.esc("a\tb\nc\rd"))
            self.assertEqual("a\tb\nc\rd", ET.fromstring(f'<g n="{render.esc("a\tb\nc\rd")}"/>').get("n"))


# ----------------------------------------------------------------------------- help and PyYAML


def system_python_without_yaml():
    """The path of /usr/bin/python3 when it exists and lacks PyYAML, otherwise None and the reason."""
    if not SYSTEM_PYTHON.is_file():
        return None, f"{SYSTEM_PYTHON} does not exist here"
    probe = subprocess.run([str(SYSTEM_PYTHON), "-c", "import yaml"], capture_output=True, timeout=60)
    if probe.returncode == 0:
        return None, f"{SYSTEM_PYTHON} has PyYAML installed, so it cannot stand in for a bare interpreter"
    return SYSTEM_PYTHON, ""


class HelpTest(unittest.TestCase):
    def assert_help(self, run):
        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the usage line"):
            self.assertIn("usage: render.py", run.stdout)
            self.assertIn("--stories DIR", run.stdout)
            self.assertIn("-o OUT", run.stdout)
        with self.subTest("the exit codes"):
            self.assertIn("exit codes:", run.stdout)
            self.assertIn("drawn", run.stdout)
            self.assertIn("findings, or a bad command line", run.stdout)
            self.assertIn("OUT cannot be written", run.stdout)
        with self.subTest("the PyYAML note"):
            self.assertIn("PyYAML is needed", run.stdout)
            self.assertIn("EVENT_MODEL_PYTHON", run.stdout)
        with self.subTest("it did not reach the UNSUPPORTED line and left stderr empty"):
            self.assertNotIn("UNSUPPORTED", run.stdout)
            self.assertEqual("", run.stderr)

    def test_help_under_the_interpreter_with_pyyaml(self):
        self.assert_help(run_render("--help"))

    def test_help_works_without_pyyaml_even_when_the_relaunch_is_spent(self):
        env = child_env(isolated=True, **{model.RELAUNCH_GUARD: "1"})

        self.assert_help(run_render("--help", flags=("-S",), env=env))

    def test_help_under_the_system_python_that_lacks_pyyaml(self):
        python, reason = system_python_without_yaml()
        if python is None:
            self.skipTest(reason)
        env = child_env(isolated=True)
        env.pop("EVENT_MODEL_PYTHON")

        self.assert_help(run_render("--help", python=python, env=env))


class WithoutPyYamlTest(RenderCase):
    """-S starts the interpreter without site-packages, which hides PyYAML the way a bare python3 does.
    The relaunch guard stands for a launcher that found no interpreter with PyYAML."""

    def assert_unsupported_and_nothing_written(self, run, beside, out):
        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        with self.subTest("stdout is exactly the UNSUPPORTED line"):
            self.assertEqual([UNSUPPORTED_LINE], run.lines)
        with self.subTest("no traceback anywhere"):
            self.assertNotIn("Traceback", run.stdout + run.stderr)
        with self.subTest("no file is written beside the model or at -o"):
            self.assertEqual(["model.eventmodel.yml"], self.listing(beside))
            self.assertFalse(out.exists())

    def prepare(self):
        beside = self.tmp / "beside"
        beside.mkdir()
        shutil.copy(COUNTER, beside / "model.eventmodel.yml")
        return beside, self.tmp / "picture.svg"

    def test_with_the_relaunch_spent_a_missing_pyyaml_exits_2_with_the_unsupported_line(self):
        beside, out = self.prepare()
        env = child_env(isolated=True, **{model.RELAUNCH_GUARD: "1"})

        run = run_render(beside / "model.eventmodel.yml", "-o", out, flags=("-S",), env=env)

        self.assert_unsupported_and_nothing_written(run, beside, out)

    def test_the_system_python_without_pyyaml_exits_2_with_the_unsupported_line(self):
        python, reason = system_python_without_yaml()
        if python is None:
            self.skipTest(reason)
        beside, out = self.prepare()
        env = child_env(isolated=True, **{model.RELAUNCH_GUARD: "1"})
        env.pop("EVENT_MODEL_PYTHON")

        run = run_render(beside / "model.eventmodel.yml", "-o", out, python=python, env=env)

        self.assert_unsupported_and_nothing_written(run, beside, out)

    def test_without_site_packages_the_script_recovers_through_the_launcher_and_keeps_its_arguments(self):
        beside, out = self.prepare()

        run = run_render(beside / "model.eventmodel.yml", "-o", out, flags=("-S",), env=child_env(isolated=True))

        grid = render.scenarios_out(out)
        with self.subTest("exit status is 0 and the relaunched run reports both pictures"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            self.assertEqual([f"wrote: {out}: 10 slices, 6 lanes", f"wrote: {grid}: 0 scenarios"], run.lines)
        with self.subTest("the pictures are the ones a direct run draws"):
            self.assertEqual(drawn("counter").bytes, out.read_bytes())
            self.assertEqual(drawn("counter").grid_bytes, grid.read_bytes())
        with self.subTest("nothing was written beside the model"):
            self.assertEqual(["model.eventmodel.yml"], self.listing(beside))
        with self.subTest("no traceback and no UNSUPPORTED line"):
            self.assertNotIn("Traceback", run.stderr)
            self.assertNotIn("UNSUPPORTED", run.stdout)


# ----------------------------------------------------------------------------- model shapes


class ModelShapesTest(RenderCase):
    def assert_draws(self, data):
        path = self.write_model(data)
        out = self.tmp / "drawn.svg"

        run = run_render(path, "-o", out)
        data_checked, findings = model.check(path)
        checked = model.Model(data_checked)

        with self.subTest("exit status is 0 with the counts of the checked model"):
            self.assertEqual([], findings)
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            count = sum(len(s.get("scenarios") or []) for s in checked.slices)
            self.assertEqual([f"wrote: {out}: {len(checked.slices)} slices, {len(checked.lanes())} lanes",
                              f"wrote: {render.scenarios_out(out)}: {count} scenarios"], run.lines)
        svg = Svg(out.read_text(encoding="utf-8"))
        with self.subTest("the viewBox is positive"):
            self.assertGreater(svg.view[2], 0)
            self.assertGreater(svg.view[3], 0)
        with self.subTest("every slice has its column and every slice name line is above the rule"):
            self.assertEqual(len(data["slices"]), len(svg.seps))
            self.assertTrue(all(t.y < svg.rules[0] for t in svg.texts if "em-head" in t.classes))
        return svg

    def test_a_one_slice_model_draws(self):
        self.assert_draws({"eventmodel": 1, "title": "One", "slices": [stateChange("Only")]})

    def test_a_model_of_one_scheduled_automation_and_a_view_draws(self):
        svg = self.assert_draws({"eventmodel": 1, "title": "Sweeping", "slices": [
            {"name": "Sweep", "type": "automation", "automation": {"name": "Sweeper", "schedule": "0 3 * * *"},
             "command": {"name": "Sweep up"}, "events": [{"name": "Swept", "stream": "Floor"}]},
            {"name": "Show swept", "type": "stateView", "readmodel": {"name": "Swept list", "on": ["Swept"]},
             "screen": {"name": "List", "to": "Staff"}}]})

        self.assertEqual(["Staff", "Automations", "Commands and views", "Floor"], svg.lane_labels())

    def test_a_long_slice_name_wraps_in_the_header_and_still_draws(self):
        name = " ".join(["Reconcile"] * 12) + " " + "Z" * 70

        svg = self.assert_draws({"eventmodel": 1, "title": "Long header", "slices": [stateChange(name)]})

        self.assertEqual(squeeze(name), squeeze(svg.column_heads()[0]))


class FlowsRenderTest(RenderCase):
    """A `flows` model draws one model picture and one scenario grid per flow, named and identified per flow."""

    FLOW_NAMES = {"pay-at-the-counter": "Pay at the counter", "card-declined": "Card declined"}
    COUNTS = [("pay-at-the-counter", "4 slices, 6 lanes", "5 scenarios"),
              ("card-declined", "3 slices, 4 lanes", "1 scenarios")]

    def copy_model(self, name="order-coffee.eventmodel.yml"):
        path = self.tmp / name
        shutil.copy(FLOWS, path)
        return path

    def wrote(self, base):
        """The wrote lines the two flows give for the picture path base, in flow order, model before grid."""
        lines = []
        for flow, counts, scenarios in self.COUNTS:
            model_path = f"{base}.{flow}.svg"
            lines += [f"wrote: {model_path}: {counts}",
                      f"wrote: {model_path[:-len('.svg')]}.scenarios.svg: {scenarios}"]
        return lines

    def pictures(self, directory=None, stem="order-coffee.eventmodel"):
        """flow id -> (model svg text, grid svg text), read from the files render.py wrote."""
        directory = directory or self.tmp
        return {flow: ((directory / f"{stem}.{flow}.svg").read_text(encoding="utf-8"),
                       (directory / f"{stem}.{flow}.scenarios.svg").read_text(encoding="utf-8"))
                for flow in self.FLOW_NAMES}

    def ids(self, text):
        return [el.get("id") for el in ET.fromstring(text).iter() if el.get("id")]

    # -- file names

    def test_the_default_out_puts_the_flow_id_before_svg_and_scenarios_before_that(self):
        path = self.copy_model()

        run = run_render(path)

        with self.subTest("exit 0, nothing on stderr and the wrote lines pair per flow in flow order"):
            self.assertEqual((0, ""), (run.returncode, run.stderr))
            self.assertEqual(self.wrote(self.tmp / "order-coffee.eventmodel"), run.lines)
        with self.subTest("the model and four pictures are the only files"):
            self.assertEqual(["order-coffee.eventmodel.card-declined.scenarios.svg",
                              "order-coffee.eventmodel.card-declined.svg",
                              "order-coffee.eventmodel.pay-at-the-counter.scenarios.svg",
                              "order-coffee.eventmodel.pay-at-the-counter.svg",
                              "order-coffee.eventmodel.yml"], self.listing())

    def test_dash_o_ending_in_svg_takes_the_flow_id_before_that_svg(self):
        path = self.copy_model()
        out = self.tmp / "x.svg"

        run = run_render(path, "-o", out)

        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(self.wrote(self.tmp / "x"), run.lines)
        self.assertEqual(["order-coffee.eventmodel.yml", "x.card-declined.scenarios.svg", "x.card-declined.svg",
                          "x.pay-at-the-counter.scenarios.svg", "x.pay-at-the-counter.svg"], self.listing())

    def test_dash_o_without_svg_appends_the_flow_id_and_svg_to_it_whole(self):
        path = self.copy_model()
        out = self.tmp / "x"

        run = run_render(path, "-o", out)

        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(self.wrote(self.tmp / "x"), run.lines)
        self.assertEqual(["order-coffee.eventmodel.yml", "x.card-declined.scenarios.svg", "x.card-declined.svg",
                          "x.pay-at-the-counter.scenarios.svg", "x.pay-at-the-counter.svg"], self.listing())

    def test_a_slices_model_keeps_the_names_it_had_before_flows(self):
        path = self.tmp / "counter.eventmodel.yml"
        shutil.copy(COUNTER, path)

        run = run_render(path)

        self.assertEqual(0, run.returncode, run.stderr)
        self.assertEqual(["counter.eventmodel.scenarios.svg", "counter.eventmodel.svg", "counter.eventmodel.yml"],
                         self.listing())

    def test_a_story_named_like_the_model_stem_shares_no_path_with_a_flow_picture(self):
        path = self.copy_model()
        run_render(path)
        board_suffixes = (".egn.svg", ".board.svg")
        story_stem = "order-coffee.eventmodel"
        boards = {story_stem + suffix for suffix in board_suffixes}

        written = {name for name in self.listing() if name != path.name}

        with self.subTest("four pictures were written"):
            self.assertEqual(4, len(written))
        with self.subTest("none is a story board path"):
            self.assertEqual(set(), written & boards)
            self.assertFalse([name for name in written if name.endswith(board_suffixes)], written)

    # -- ids and groups

    def test_ids_carry_the_title_id_the_flow_id_and_for_a_grid_scenarios(self):
        path = self.copy_model()
        run_render(path)

        for flow, (picture, grid) in self.pictures().items():
            with self.subTest(flow):
                screens = len(re.findall(r'<g class="em-el" data-element="screen:', picture))
                stickies = len(re.findall(r'<g class="em-el"', picture)) - screens
                self.assertTrue(screens)
                self.assertEqual({f"order-coffee-{flow}-title", f"order-coffee-{flow}-desc", f"order-coffee-{flow}-arrow",
                                  *(f"order-coffee-{flow}-s{n}-title" for n in range(1, screens + 1)),
                                  *(f"order-coffee-{flow}-e{n}-title" for n in range(1, stickies + 1))},
                                 set(self.ids(picture)))
                self.assertEqual({f"order-coffee-{flow}-scenarios-title", f"order-coffee-{flow}-scenarios-desc"},
                                 set(self.ids(grid)))

    def test_no_id_is_shared_between_any_two_pictures_of_one_model(self):
        path = self.copy_model()
        run_render(path)

        ids = [i for picture, grid in self.pictures().values() for text in (picture, grid) for i in self.ids(text)]

        stickies = sum(picture.count('<g class="em-el"') for picture, _ in self.pictures().values())
        self.assertEqual(10 + stickies, len(ids))
        self.assertEqual([], [i for i, n in Counter(ids).items() if n > 1])

    def test_aria_labelledby_in_each_picture_points_at_its_own_ids(self):
        path = self.copy_model()
        run_render(path)

        for flow, (picture, grid) in self.pictures().items():
            for label, text, prefix in (("model", picture, f"order-coffee-{flow}"),
                                        ("grid", grid, f"order-coffee-{flow}-scenarios")):
                with self.subTest(f"{flow} {label}"):
                    self.assertEqual(f"{prefix}-title {prefix}-desc",
                                     ET.fromstring(text).get("aria-labelledby"))

    def test_the_root_group_of_each_picture_names_its_flow_and_follows_title_and_desc(self):
        path = self.copy_model()
        run_render(path)

        for flow, (picture, grid) in self.pictures().items():
            for label, text, cls in (("model", picture, FLOW_GROUP), ("grid", grid, SCENARIOS_GROUP)):
                with self.subTest(f"{flow} {label}"):
                    root = ET.fromstring(text)
                    roots = [el for el in root if local(el.tag) == "g" and el.get("class") == cls]
                    order = [local(el.tag) for el in root]
                    self.assertEqual([self.FLOW_NAMES[flow]], [el.get("data-name") for el in roots])
                    self.assertEqual(["title", "desc"], order[:2])
                    self.assertGreater(order.index("g"), 1)
                    self.assertEqual(self.FLOW_NAMES[flow], root.find(f"{{{SVG_NS}}}title").text)

    # -- lanes and references

    def test_the_wrote_lines_pair_in_flow_order_with_each_flows_lanes(self):
        path = self.copy_model()

        run = run_render(path)

        self.assertEqual([("pay-at-the-counter", "4 slices, 6 lanes"), ("card-declined", "3 slices, 4 lanes")],
                         [(re.search(r"eventmodel\.([a-z-]+)\.svg", line).group(1), line.rpartition(": ")[2])
                          for line in run.lines[0::2]])
        self.assertEqual(["5 scenarios", "1 scenarios"], [line.rpartition(": ")[2] for line in run.lines[1::2]])

    def test_each_flow_draws_the_lanes_of_its_own_elements(self):
        path = self.copy_model()
        run_render(path)
        pictures = self.pictures()

        counter = Svg(pictures["pay-at-the-counter"][0]).lane_labels()
        declined = Svg(pictures["card-declined"][0]).lane_labels()

        self.assertEqual(["Barista", "Customer", "Automations", "Commands and views", "Orders", "Payments"], counter)
        self.assertEqual(["Customer", "Automations", "Commands and views", "Payments"], declined)

    def test_an_element_another_flow_defines_is_drawn_dashed_and_one_it_defines_is_not(self):
        path = self.copy_model()
        run_render(path)
        pictures = self.pictures()

        def refs(flow):
            svg = Svg(pictures[flow][0])
            drawn_as = {}
            for cell in svg.cells:
                drawn_as.setdefault((cell.kind, svg.name_of(cell)), set()).add("dashed" if cell.ref else "solid")
            return drawn_as

        counter, declined = refs("pay-at-the-counter"), refs("card-declined")
        with self.subTest("a screen another flow defines is only dashed here"):
            self.assertEqual({"dashed"}, declined[("screen", "Card terminal")])
        with self.subTest("the same screen is solid where it is defined"):
            self.assertIn("solid", counter[("screen", "Card terminal")])
        with self.subTest("a read model the flow defines itself is solid"):
            self.assertEqual({"solid"}, declined[("readmodel", "Declined orders")])
        with self.subTest("a read model only another flow defines is not drawn here, the automation reads its own"):
            self.assertNotIn(("readmodel", "Unpaid orders"), declined)
            self.assertEqual({"solid"}, declined[("readmodel", "Cards to retry")])

    def test_a_flow_without_scenarios_still_gets_a_grid_that_says_zero(self):
        data = model.load(FLOWS)
        for raw in data["flows"][1]["slices"]:
            raw.pop("scenarios", None)
        path = self.write_model(data, "order-coffee.eventmodel.yml")

        run = run_render(path)

        with self.subTest("the lines still pair"):
            self.assertEqual(f"wrote: {self.tmp / 'order-coffee.eventmodel.card-declined.scenarios.svg'}: 0 scenarios",
                             run.lines[3])
            self.assertEqual(4, len(run.lines))
        with self.subTest("the grid is a picture of its flow"):
            grid = ET.fromstring((self.tmp / "order-coffee.eventmodel.card-declined.scenarios.svg")
                                 .read_text(encoding="utf-8"))
            groups = [el for el in grid if local(el.tag) == "g" and el.get("class") == SCENARIOS_GROUP]
            self.assertEqual(["Card declined"], [el.get("data-name") for el in groups])

    # -- refusals

    def test_a_symbolic_link_at_any_flow_target_refuses_and_writes_nothing(self):
        targets = ["order-coffee.eventmodel.pay-at-the-counter.svg",
                   "order-coffee.eventmodel.pay-at-the-counter.scenarios.svg",
                   "order-coffee.eventmodel.card-declined.svg",
                   "order-coffee.eventmodel.card-declined.scenarios.svg"]
        for target in targets:
            with self.subTest(target):
                folder = self.tmp / target.split(".", 2)[2]
                folder.mkdir()
                path = folder / "order-coffee.eventmodel.yml"
                shutil.copy(FLOWS, path)
                victim = folder / "victim.txt"
                victim.write_text("keep", encoding="utf-8")
                (folder / target).symlink_to(victim)

                run = run_render(path)

                self.assertEqual(2, run.returncode, run.stdout + run.stderr)
                self.assertIn("refusing to write through a symbolic link", run.stderr)
                self.assertEqual("", run.stdout)
                self.assertEqual("keep", victim.read_text(encoding="utf-8"))
                self.assertEqual(sorted([path.name, "victim.txt", target]), self.listing(folder))

    def test_a_flow_picture_that_would_overwrite_the_model_refuses_and_writes_nothing(self):
        names = {"the first model picture": "out.pay-at-the-counter.svg",
                 "the last model picture": "out.card-declined.svg",
                 "the first grid": "out.pay-at-the-counter.scenarios.svg",
                 "the last grid": "out.card-declined.scenarios.svg"}
        for label, name in names.items():
            with self.subTest(label):
                folder = self.tmp / name
                folder.mkdir()
                path = folder / name
                shutil.copy(FLOWS, path)
                original = path.read_bytes()

                run = run_render(path, "-o", folder / "out.svg")

                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
                self.assertIn("refusing to overwrite the model", run.stderr)
                self.assertEqual("", run.stdout)
                self.assertEqual(original, path.read_bytes())
                self.assertEqual([name], self.listing(folder))

    def test_a_flow_named_for_a_story_board_is_refused_before_anything_is_drawn(self):
        data = model.load(FLOWS)
        data["flows"][1]["name"] = "Board"
        path = self.write_model(data, "order-coffee.eventmodel.yml")

        run = run_render(path)

        self.assertEqual(1, run.returncode)
        self.assertTrue(run.stdout.rstrip().endswith("[R4]"), run.stdout)
        self.assertEqual([path.name], self.listing())


class FlowsDrawnTest(RenderCase):
    """What a flow's lanes promise and what its picture draws stay the same, and the flow's own words reach its picture."""

    def models(self):
        return valid_models()

    def lane_names(self, text):
        return [squeeze(label) for label in Svg(text).lane_labels()]

    def test_every_example_and_fixture_draws_per_flow_with_the_lanes_its_flow_names(self):
        drawn_models = 0
        for label, data, stories in self.models():
            parsed = model.Model(data)
            for flow in parsed.flows():
                with self.subTest(f"{label} {flow.name}"):
                    text, _ = render.render_svg(parsed, flow, stories or self.tmp)
                    self.assertEqual([squeeze(lane.name) for lane in parsed.lanes(flow)], self.lane_names(text))
            drawn_models += 1
        self.assertGreaterEqual(drawn_models, 20)

    def test_every_model_draws_with_each_slice_in_a_flow_of_its_own(self):
        """Every slice is cut loose from the elements it names, so each picture draws them as another flow's."""
        for label, data, stories in self.models():
            if "slices" not in data:
                continue
            split = {key: value for key, value in data.items() if key != "slices"}
            split["flows"] = [{"name": f"Flow {i}", "slices": [raw]} for i, raw in enumerate(data["slices"], 1)]
            parsed = model.Model(split)
            for flow in parsed.flows():
                with self.subTest(f"{label} {flow.name}"):
                    text, _ = render.render_svg(parsed, flow, stories or self.tmp)
                    self.assertEqual([squeeze(lane.name) for lane in parsed.lanes(flow)], self.lane_names(text))

    def test_a_target_that_exists_and_is_not_a_regular_file_refuses_and_writes_nothing(self):
        targets = ["order-coffee.eventmodel.pay-at-the-counter.svg",
                   "order-coffee.eventmodel.pay-at-the-counter.scenarios.svg",
                   "order-coffee.eventmodel.card-declined.svg",
                   "order-coffee.eventmodel.card-declined.scenarios.svg"]
        for target in targets:
            with self.subTest(target):
                folder = self.tmp / target.split(".", 2)[2]
                folder.mkdir()
                path = folder / "order-coffee.eventmodel.yml"
                shutil.copy(FLOWS, path)
                (folder / target).mkdir()

                run = run_render(path)

                self.assertEqual(2, run.returncode, run.stdout + run.stderr)
                self.assertIn("refusing to overwrite what is not a regular file", run.stderr)
                self.assertEqual("", run.stdout)
                self.assertEqual(sorted([path.name, target]), self.listing(folder))
                self.assertEqual([], list((folder / target).iterdir()))

    def test_a_flow_picture_describes_itself_with_its_own_description_else_the_models(self):
        path = self.tmp / "order-coffee.eventmodel.yml"
        shutil.copy(FLOWS, path)
        run_render(path)

        def desc(flow):
            text = (self.tmp / f"order-coffee.eventmodel.{flow}.svg").read_text(encoding="utf-8")
            return ET.fromstring(text).find(f"{{{SVG_NS}}}desc").text

        with self.subTest("a flow with a description of its own opens with it"):
            self.assertTrue(desc("pay-at-the-counter").startswith("The order is rung up, paid and printed. Event model"),
                            desc("pay-at-the-counter"))
        with self.subTest("a flow without one opens with the model's"):
            self.assertTrue(desc("card-declined").startswith(
                "The counter once the till records orders as events. Event model"), desc("card-declined"))


# ----------------------------------------------------------------------------- --steps


WORKSHOP = FIXTURES / "workshop"
PARKING_MODEL = WORKSHOP / "book-a-parking-space.eventmodel.yml"
PARKING_STEPS = WORKSHOP / "book-a-parking-space.steps.json"
STEPS_ATTRIBUTES = ("data-em-steps", "data-em-flow", "data-em-flow-index", "data-em-flow-count", "data-em-story-steps")


def story(title, *texts, key=None):
    """One entry of a steps file, its sentences numbered from 1."""
    return {"title": title, "key": key or model.ident(title),
            "sentences": [{"n": n, "text": text} for n, text in enumerate(texts, 1)]}


def step(board, n):
    return {"board": board, "n": n}


def em_attributes(element):
    return {k: v for k, v in element.attrib.items() if k.startswith("data-em-")}


def parking_texts():
    return {s["n"]: s["text"] for s in json.loads(PARKING_STEPS.read_text(encoding="utf-8"))[0]["sentences"]}


class WorkshopStepsRenderTest(RenderCase):
    """`render.py --steps FILE` heads the columns from a workshop's list of stories and marks the root of each
    model picture with the sentences the whole model is drawn against and the flow's place among the flows."""

    STORIES = [story("Park the car", "Driver arrives at Car park", "Driver takes Ticket from Barrier",
                     "Driver pays Fee at Pay station"),
               story("Leave the car park", "Driver inserts Ticket in Exit gate", "Exit gate opens for Driver")]
    # YAML order Zebra, Apple, Mango, which sorts apple-pickup, mango-return, zebra-crossing as file names
    THREE_FLOWS = {"eventmodel": 1, "title": "Three flows", "flows": [
        {"name": "Zebra crossing", "slices": [
            stateChange("Arrive", command="Arrive at car park", event="Car arrived", step=step("Park the car", 3)),
            stateChange("Take ticket", command="Take ticket", event="Ticket taken", step=step("Park the car", 1))]},
        {"name": "Apple pickup", "slices": [
            stateChange("Enter again", command="Enter again", event="Car entered", step=step("Park the car", 1)),
            stateChange("Insert ticket", command="Insert ticket", event="Ticket inserted",
                        step=step("Leave the car park", 1))]},
        {"name": "Mango return", "slices": [
            stateChange("Open gate", command="Open gate", event="Gate opened", step=step("Leave the car park", 2)),
            stateChange("Leave", command="Leave", event="Car left", step=step("Leave the car park", 1))]}]}
    # the whole model's sentences, each once in the order the slices first name them across the flows
    THREE_FLOWS_STEPS = [
        {"board": "Park the car", "n": 3, "text": "Driver pays Fee at Pay station"},
        {"board": "Park the car", "n": 1, "text": "Driver arrives at Car park"},
        {"board": "Leave the car park", "n": 1, "text": "Driver inserts Ticket in Exit gate"},
        {"board": "Leave the car park", "n": 2, "text": "Exit gate opens for Driver"}]

    def steps_file(self, entries=None, name="steps.json"):
        return self.write(name, json.dumps(self.STORIES if entries is None else entries, indent=1))

    def render_parking(self, entries=None):
        out = self.tmp / "parking.svg"
        run = run_render(PARKING_MODEL, "--steps", self.steps_file(entries) if entries else PARKING_STEPS, "-o", out)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        return Svg(out.read_text(encoding="utf-8"))

    def render_three_flows(self, entries=None):
        """flow picture file name -> its Svg, for the three model pictures, the scenario grids left out."""
        path = self.write_model(self.THREE_FLOWS)
        out = self.tmp / "pictures"
        out.mkdir()
        run = run_render(path, "--steps", self.steps_file(entries), "-o", out / "drawn.svg")
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        return {p.name: Svg(p.read_text(encoding="utf-8")) for p in sorted(out.glob("drawn.*.svg"))
                if not p.name.endswith(".scenarios.svg")}

    # -- the five attributes on a `slices` model

    def test_a_slices_model_root_carries_the_five_attributes_with_an_empty_flow_id(self):
        root = self.render_parking().root

        self.assertEqual(set(STEPS_ATTRIBUTES), set(em_attributes(root)))
        self.assertEqual(("", "1", "1"), tuple(root.get(a) for a in STEPS_ATTRIBUTES[1:4]))

    def test_data_em_steps_lists_the_sentences_the_slices_name_with_the_text_of_the_steps_file(self):
        texts = parking_texts()

        raw = self.render_parking().root.get("data-em-steps")

        self.assertEqual([{"board": "Book a parking space", "n": n, "text": texts[n]} for n in (2, 3, 4, 5)],
                         json.loads(raw))
        self.assertEqual(json.dumps(json.loads(raw), ensure_ascii=False, separators=(",", ":")), raw)

    def test_the_column_headers_carry_the_text_of_the_steps_file(self):
        texts = parking_texts()

        self.assertEqual([f"{n}. {texts[n]}" for n in (2, 3, 4, 5)], self.render_parking().column_notes())

    def test_a_changed_sentence_in_the_steps_file_changes_the_header_and_the_attribute(self):
        edited = json.loads(PARKING_STEPS.read_text(encoding="utf-8"))
        edited[0]["sentences"][1]["text"] = "Driver reserves Parking space in Parking app"

        svg = self.render_parking(edited)

        self.assertEqual("2. Driver reserves Parking space in Parking app", svg.column_notes()[0])
        self.assertEqual("Driver reserves Parking space in Parking app",
                         json.loads(svg.root.get("data-em-steps"))[0]["text"])

    def test_a_steps_file_needs_no_story_file_beside_the_model(self):
        beside = self.tmp / "beside"
        beside.mkdir()
        shutil.copy(PARKING_MODEL, beside / PARKING_MODEL.name)

        run = run_render(beside / PARKING_MODEL.name, "--steps", PARKING_STEPS, "-o", self.tmp / "o.svg")

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertEqual([], list(beside.glob("*.story.json")))

    # -- the flow's place on a model of three flows

    def test_a_three_flow_model_numbers_its_flows_in_yaml_order_and_counts_three(self):
        pictures = self.render_three_flows()

        self.assertEqual({"drawn.apple-pickup.svg": ("apple-pickup", "2", "3"),
                          "drawn.mango-return.svg": ("mango-return", "3", "3"),
                          "drawn.zebra-crossing.svg": ("zebra-crossing", "1", "3")},
                         {name: tuple(svg.root.get(a) for a in STEPS_ATTRIBUTES[1:4]) for name, svg in pictures.items()})

    def test_the_picture_whose_file_name_sorts_first_is_not_the_first_flow(self):
        pictures = self.render_three_flows()

        by_file_name = [svg.root.get("data-em-flow-index") for _, svg in sorted(pictures.items())]

        self.assertEqual(["2", "3", "1"], by_file_name)

    def test_every_picture_of_a_three_flow_model_carries_the_same_steps_each_sentence_once_in_first_named_order(self):
        pictures = self.render_three_flows()

        self.assertEqual(3, len(pictures))
        for name, svg in pictures.items():
            with self.subTest(name):
                self.assertEqual(self.THREE_FLOWS_STEPS, json.loads(svg.root.get("data-em-steps")))
        self.assertEqual(1, len({svg.root.get("data-em-steps") for svg in pictures.values()}))

    def test_a_picture_heads_its_columns_with_the_sentences_of_its_own_flow_only(self):
        pictures = self.render_three_flows()

        self.assertEqual(["3. Driver pays Fee at Pay station", "1. Driver arrives at Car park"],
                         pictures["drawn.zebra-crossing.svg"].column_notes())
        self.assertEqual(["Park the car 1. Driver arrives at Car park",
                          "Leave the car park 1. Driver inserts Ticket in Exit gate"],
                         pictures["drawn.apple-pickup.svg"].column_notes())
        self.assertEqual(["2. Exit gate opens for Driver", "1. Driver inserts Ticket in Exit gate"],
                         pictures["drawn.mango-return.svg"].column_notes())

    def test_only_the_root_of_each_model_picture_carries_data_em_attributes(self):
        for name, svg in self.render_three_flows().items():
            with self.subTest(name):
                self.assertEqual(set(STEPS_ATTRIBUTES), set(em_attributes(svg.root)))
                self.assertEqual([], [e.tag for e in svg.root.iter() if e is not svg.root and em_attributes(e)])

    # -- data-em-story-steps, every sentence of every board the model names

    @staticmethod
    def story_of(svg):
        return json.loads(svg.root.get("data-em-story-steps"))

    def test_data_em_story_steps_lists_every_sentence_of_the_board_including_those_the_slices_skip(self):
        texts = parking_texts()

        root = self.render_parking().root
        listed = json.loads(root.get("data-em-story-steps"))
        drawn = json.loads(root.get("data-em-steps"))

        self.assertEqual([{"board": "Book a parking space", "n": n, "text": texts[n]} for n in sorted(texts)], listed)
        self.assertEqual([1, 6], [e["n"] for e in listed if e not in drawn])
        self.assertTrue(all(e in listed for e in drawn))
        self.assertLess(len(drawn), len(listed))
        self.assertEqual(json.dumps(listed, ensure_ascii=False, separators=(",", ":")), root.get("data-em-story-steps"))

    def test_a_board_no_slice_names_is_absent_from_data_em_story_steps(self):
        unnamed = story("Pay the fine", "Driver pays Fine at Desk", "Clerk stamps Fine")
        entries = self.STORIES + [unnamed]

        for name, svg in self.render_three_flows(entries).items():
            with self.subTest(name):
                self.assertEqual({"Park the car", "Leave the car park"}, {e["board"] for e in self.story_of(svg)})

    def test_every_picture_of_a_three_flow_model_carries_the_same_story_steps_of_every_named_board(self):
        pictures = self.render_three_flows()
        expected = [{"board": entry["title"], "n": s["n"], "text": s["text"]}
                    for entry in self.STORIES for s in entry["sentences"]]

        self.assertEqual(3, len(pictures))
        for name, svg in pictures.items():
            with self.subTest(name):
                self.assertEqual(expected, self.story_of(svg))
        self.assertEqual(1, len({svg.root.get("data-em-story-steps") for svg in pictures.values()}))

    def test_data_em_story_steps_follows_the_board_order_of_the_steps_file_then_n_even_if_the_file_lists_sentences_out_of_order(self):
        leave = story("Leave the car park", "Driver inserts Ticket in Exit gate", "Exit gate opens for Driver")
        park = story("Park the car", "Driver arrives at Car park", "Driver takes Ticket from Barrier",
                     "Driver pays Fee at Pay station")
        leave["sentences"].reverse()
        park["sentences"] = [park["sentences"][2], park["sentences"][0], park["sentences"][1]]

        svg = next(iter(self.render_three_flows([leave, park]).values()))

        self.assertEqual([("Leave the car park", 1), ("Leave the car park", 2),
                          ("Park the car", 1), ("Park the car", 2), ("Park the car", 3)],
                         [(e["board"], e["n"]) for e in self.story_of(svg)])

    def test_sentences_sharing_a_number_stay_separate_entries_of_data_em_story_steps(self):
        park = story("Park the car", "Driver arrives at Car park", "Driver takes Ticket from Barrier",
                     "Driver pays Fee at Pay station")
        park["sentences"].append({"n": 1, "text": "Barrier lifts for Driver"})

        svg = next(iter(self.render_three_flows([park, self.STORIES[1]]).values()))

        self.assertEqual(["Driver arrives at Car park", "Barrier lifts for Driver"],
                         [e["text"] for e in self.story_of(svg) if (e["board"], e["n"]) == ("Park the car", 1)])

    def test_a_changed_sentence_in_the_steps_file_shows_in_data_em_story_steps_also_where_no_slice_names_it(self):
        edited = json.loads(PARKING_STEPS.read_text(encoding="utf-8"))
        edited[0]["sentences"][0]["text"] = "Driver opens Parking app"
        edited[0]["sentences"][1]["text"] = "Driver reserves Parking space in Parking app"

        listed = self.story_of(self.render_parking(edited))

        self.assertEqual(["Driver opens Parking app", "Driver reserves Parking space in Parking app"],
                         [e["text"] for e in listed[:2]])

    def test_xml_invalid_characters_in_sentence_text_come_back_from_both_attributes_as_given(self):
        named = "Driver takes Ticket\x01 from a￿b Barrier"
        unnamed = "Driver pays a￿b Fee\x01 at Pay station"
        park = story("Park the car", named, unnamed, "Driver pays Fee at Pay station")

        pictures = self.render_three_flows([park, self.STORIES[1]])

        self.assertEqual(3, len(pictures))
        for name, svg in pictures.items():
            with self.subTest(name):
                drawn = json.loads(svg.root.get("data-em-steps"))
                listed = self.story_of(svg)
                self.assertIn({"board": "Park the car", "n": 1, "text": named}, drawn)
                self.assertIn({"board": "Park the car", "n": 1, "text": named}, listed)
                self.assertNotIn({"board": "Park the car", "n": 2, "text": unnamed}, drawn)
                self.assertIn({"board": "Park the car", "n": 2, "text": unnamed}, listed)

    # -- what carries none

    def test_the_scenario_grids_of_a_flows_model_carry_no_data_em_attribute(self):
        path = self.write_model(self.THREE_FLOWS)
        out = self.tmp / "pictures"
        out.mkdir()
        run_render(path, "--steps", self.steps_file(), "-o", out / "drawn.svg")
        grids = sorted(out.glob("drawn.*.scenarios.svg"))

        self.assertEqual(3, len(grids))
        for grid in grids:
            with self.subTest(grid.name):
                self.assertEqual([], [e.tag for e in ET.fromstring(grid.read_bytes()).iter() if em_attributes(e)])

    def test_the_scenario_grid_of_a_slices_model_carries_no_data_em_attribute(self):
        out = self.tmp / "parking.svg"
        run_render(PARKING_MODEL, "--steps", PARKING_STEPS, "-o", out)

        grid = ET.fromstring((self.tmp / "parking.scenarios.svg").read_bytes())

        self.assertEqual([], [e.tag for e in grid.iter() if em_attributes(e)])

    def test_without_steps_the_root_of_a_flows_picture_carries_no_data_em_attribute(self):
        path = self.tmp / "flows.eventmodel.yml"
        shutil.copy(FLOWS, path)
        run_render(path, "-o", self.tmp / "flows.svg")
        found = [p for p in sorted(self.tmp.glob("flows.*.svg")) if not p.name.endswith(".scenarios.svg")]

        self.assertEqual(2, len(found))
        for p in found:
            with self.subTest(p.name):
                self.assertEqual({}, em_attributes(ET.fromstring(p.read_bytes())))

    def test_without_steps_the_root_of_a_slices_picture_carries_no_data_em_attribute(self):
        for key in ("counter", "example"):
            with self.subTest(key):
                self.assertEqual({}, em_attributes(drawn(key).svg.root))

    # -- screens are buttons

    @staticmethod
    def screens_model():
        """A screen defined in the first flow and named again in the second, which draws it dashed."""
        return {"eventmodel": 1, "title": "Screens", "flows": [
            {"name": "One", "slices": [stateChange("Open", command="Open it", event="Opened",
                                                    screen={"name": "Till", "to": "Barista"})]},
            {"name": "Two", "slices": [stateChange("Close", command="Close it", event="Closed", screen="Till")]}]}

    def test_a_defined_and_a_dashed_screen_are_buttons_keyed_by_the_screen_name_with_a_title(self):
        data = self.screens_model()
        for index in (0, 1):
            with self.subTest(f"flow {index + 1}"):
                svg = self.draw_flow(data, index)
                screens = [g for g in svg.stickies() if g.get("data-element") == "screen:Till"]
                self.assertEqual(1, len(screens))
                g = screens[0]
                self.assertEqual((STICKY_GROUP, "button", "0"), (g.get("class"), g.get("role"), g.get("tabindex")))
                self.assertEqual("title", local(g[0].tag))
                self.assertEqual("Screen: Till", g[0].text)
                self.assertEqual(index == 1, any("em-ref" in k.get("class", "").split() for k in g))

    def test_every_aria_labelledby_of_a_box_resolves_to_exactly_one_title_id_and_no_id_repeats(self):
        for key in SUBJECTS:
            with self.subTest(key):
                root = drawn(key).svg.root
                title_ids = Counter(e.get("id") for e in root.iter() if local(e.tag) == "title" and e.get("id"))
                labelled = [e.get("aria-labelledby") for e in root.iter() if e.get("class") == STICKY_GROUP]
                self.assertTrue(labelled)
                for ref in labelled:
                    self.assertEqual(1, title_ids[ref], ref)
                ids = [e.get("id") for e in root.iter() if e.get("id")]
                self.assertEqual([], [i for i, n in Counter(ids).items() if n > 1])

    def test_a_screen_title_id_and_a_sticky_title_id_of_one_picture_are_apart(self):
        svg = self.draw_flow(self.screens_model(), 0)

        ids = svg.ids()

        self.assertEqual(sorted(ids), sorted(set(ids)))
        self.assertIn("screens-one-s1-title", ids)
        self.assertIn("screens-one-e1-title", ids)

    # -- the workshop story as a whole

    def test_the_parking_story_renders_with_its_columns_headed_and_its_boxes_keyed(self):
        svg = self.render_parking()

        self.assertEqual(["Book a space", "Show the booking", "Remind about the booking", "Cancel the booking"],
                         svg.column_heads())
        self.assertEqual(["2. Driver books Parking space for Time slot in Parking app",
                          "3. Parking app confirms Booking to Driver",
                          "4. Parking app reminds Driver about Booking",
                          "5. Driver cancels Booking in Parking app"], svg.column_notes())
        self.assertEqual({"screen:Booking form", "screen:Booking receipt", "command:Book space",
                          "command:Send reminder", "command:Cancel booking", "event:Space booked",
                          "event:Reminder sent", "event:Booking cancelled", "readmodel:Booking confirmation", "readmodel:Reminder sender to-do",
                          "automation:Reminder sender"}, {g.get("data-element") for g in svg.stickies()})

    # -- a slice without a step is refused

    def test_a_slice_without_a_step_is_refused_under_steps_with_the_validators_lines_and_nothing_written(self):
        path = self.write_model({"eventmodel": 1, "title": "No step", "slices": [
            stateChange("Arrive", step=step("Park the car", 1)), stateChange("Wander")]})
        steps = self.steps_file()
        out = self.tmp / "pictures"
        out.mkdir()

        expected = run_validate(path, "--steps", steps)
        run = run_render(path, "--steps", steps, "-o", out / "o.svg")

        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertEqual(expected.stdout, run.stdout)
        self.assertIn("Wander", run.stdout)
        self.assertIn("[R10]", run.stdout)
        self.assertIn("has no `step`", run.stdout)
        self.assertEqual([], self.listing(out))

    def test_a_model_without_any_step_still_renders_without_the_flag(self):
        path = self.write_model({"eventmodel": 1, "title": "No step", "slices": [stateChange("Wander")]})

        run = run_render(path, "-o", self.tmp / "o.svg")

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)

    # -- a bad command line or an unreadable steps file

    def test_steps_together_with_stories_is_a_bad_command_line_that_writes_nothing(self):
        path = self.write_model({"eventmodel": 1, "title": "Both", "slices": [
            stateChange("A", step=step("Park the car", 1))]})
        out = self.tmp / "pictures"
        out.mkdir()

        run = run_render(path, "--steps", self.steps_file(), "--stories", self.tmp, "-o", out / "o.svg")

        self.assertEqual(1, run.returncode)
        self.assertIn("--steps", run.stderr)
        self.assertEqual([], self.listing(out))

    def test_an_empty_steps_path_is_an_unreadable_file_and_writes_nothing(self):
        out = self.tmp / "pictures"
        out.mkdir()

        run = run_render(PARKING_MODEL, "--steps", "", "-o", out / "o.svg")

        self.assertEqual((2, ""), (run.returncode, run.stdout))
        self.assertIn("cannot read", run.stderr)
        self.assertEqual([], self.listing(out))

    def test_a_malformed_or_missing_steps_file_exits_2_and_writes_nothing(self):
        sentence = lambda n, text: json.dumps([{"title": "T", "key": "t", "sentences": [{"n": n, "text": text}]}])
        bad = {"not JSON": "{", "not a list": "{}",
               "an entry without key": json.dumps([{"title": "T", "sentences": []}]),
               "n of 0": sentence(0, "x"), "n a bool": sentence(True, "x"), "text not a string": sentence(1, 7)}
        path = self.write_model({"eventmodel": 1, "title": "Bad", "slices": [stateChange("A", step=step("T", 1))]})
        for label, text in bad.items():
            with self.subTest(label):
                out = Path(tempfile.mkdtemp(dir=self.tmp))
                run = run_render(path, "--steps", self.write("bad.json", text), "-o", out / "o.svg")
                self.assertEqual((2, ""), (run.returncode, run.stdout))
                self.assertIn("cannot read", run.stderr)
                self.assertEqual([], self.listing(out))
        with self.subTest("missing file"):
            out = Path(tempfile.mkdtemp(dir=self.tmp))
            run = run_render(path, "--steps", self.tmp / "nope.json", "-o", out / "o.svg")
            self.assertEqual((2, ""), (run.returncode, run.stdout))
            self.assertEqual([], self.listing(out))


class ReadModelArrowsTest(RenderCase):
    """ADR 0025, the last sentence: every event a flow records that a readmodel is built `on` has an arrow into a box of
    that readmodel the flow draws. An event only another flow records is drawn as a dashed copy, with no such rule."""

    def test_every_event_a_flow_records_reaches_each_readmodel_it_feeds_by_an_arrow_unless_the_readmodels_own_slice_records_it(self):
        seen = skipped = 0
        for label, data, stories in valid_models():
            parsed = model.Model(data)
            for flow in parsed.flows():
                svg = Svg(render.render_svg(parsed, flow, stories or self.tmp)[0])
                recorded = {norm(name_of_slot(e)) for s in flow.slices for e in s.get("events", [])}
                arrows = {(svg.name_of(start), svg.name_of(end)) for _, start, end in connect(self, svg)
                          if start.kind == "event" and end.kind == "readmodel"}
                for s in flow.slices:
                    if "readmodel" not in s or s["type"] == "stateChange":
                        continue
                    view = norm(name_of_slot(s["readmodel"]))
                    own = {norm(name_of_slot(e)) for e in s.get("events", [])}
                    for event in parsed.elements["readmodel"][next(n for n in parsed.elements["readmodel"]
                                                                   if norm(n) == view)]["on"]:
                        if norm(event) in own:
                            skipped += 1
                            with self.subTest(f"{label} {flow.name}: {event} of its own slice into {view}"):
                                self.assertNotIn((norm(event), view), arrows)
                        elif norm(event) in recorded:
                            seen += 1
                            with self.subTest(f"{label} {flow.name}: {event} into {view}"):
                                self.assertIn((norm(event), view), arrows)
        self.assertGreater(seen, 5)
        self.assertGreater(skipped, 0)

    def test_the_validators_shows_names_the_read_models_the_picture_draws_slice_by_slice(self):
        seen = 0
        for label, data, stories in valid_models():
            parsed = model.Model(data)
            validator = model._Validator(stories or self.tmp)
            validator.run(data)
            for k, flow in enumerate(parsed.flows()):
                svg = Svg(render.render_svg(parsed, flow, stories or self.tmp)[0])
                slices = [sl for sl in validator.slices if sl.flow == k]
                self.assertEqual(len(slices), len(svg.slice_els), f"{label} {flow.name}")
                # a read model linked from an earlier box has no box in its slice, one built only on the events its
                # own slice records has a box and no event arrow into it
                drawn = {svg.slice_of(c): svg.name_of(c) for c in svg.cells if c.kind == "readmodel"}
                claimed = {i: norm(validator.shows(sl)) for i, sl in enumerate(slices) if validator.shows(sl)}
                seen += len(drawn)
                with self.subTest(f"{label} {flow.name}"):
                    self.assertEqual(drawn, claimed)
        self.assertGreater(seen, 5)


# ----------------------------------------------------------------------------- arrows never run left


@functools.lru_cache(maxsize=None)
def arrow_pictures():
    """(subject, picture file name, picture) of the slices picture of every flow of each subject, rendered once.
    A subject is the skill's example, every fixture here and the workshop refund drawn from its steps. One the
    renderer refuses, by its exit status, is meant to fail and left out. render.main is the command line's own
    entry, run in this process so that over eighty renders stay quick."""
    subjects = [("example", EXAMPLE, ("--stories", EXAMPLE_STORIES))]
    subjects += [(path.name, path, ("--stories", FIXTURES)) for path in sorted(FIXTURES.glob("*.eventmodel.yml"))
                 if path != REFUND]
    subjects.append((REFUND.name, REFUND, ("--steps", REFUND_STEPS)))
    found = []
    for label, path, args in subjects:
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    code = render.main([str(path), *map(str, args), "-o", str(Path(tmp) / "drawn.svg")])
                except SystemExit as stop:
                    code = stop.code
            if code == 0:
                for file in sorted(Path(tmp).glob("drawn*.svg")):
                    text = file.read_text(encoding="utf-8")
                    if not file.name.endswith(".scenarios.svg") and f'class="{SLICE_GROUP}"' in text:
                        found.append((label, file.name, Svg(text)))
    return tuple(found)


def has_wait_label(svg, edge):
    """Whether the text drawn right after the edge is a wait label, a note the arrow's slice anchors at its end."""
    after = svg.kids[svg.kids.index(edge) + 1:][:1]
    return any(local(e.tag) == "text" and "em-note" in e.get("class", "").split() and e.get("text-anchor") == "end"
               for e in after)


def arrow_kinds(case, svg):
    """Per arrow of the picture the kinds of arrow it is, read off the boxes it joins and how it is drawn."""
    out = []
    for edge, (points, start, end) in zip(svg.edges, connect(case, svg)):
        dashed = "em-edge-reads" in edge.get("class").split()
        labelled = has_wait_label(svg, edge)
        kinds = {
            "button to command": start.kind == "screen" and end.kind == "command"
            and any(points[0][1] == b.y + b.h for b in svg.buttons),
            "command to event": start.kind == "command" and end.kind == "event",
            "event to read model": start.kind == "event" and end.kind == "readmodel",
            "read model to screen": start.kind == "readmodel" and end.kind == "screen",
            "dashed read model to automation": dashed and start.kind == "readmodel" and end.kind == "automation"
            and not labelled,
            "dashed read model to automation with a wait label": dashed and start.kind == "readmodel"
            and end.kind == "automation" and labelled,
            "automation to command": start.kind == "automation" and end.kind == "command",
            "dashed copy as a source": start.ref,
            "between slices through the corridor": between_slices(svg, points)}
        out.append(({k for k, hit in kinds.items() if hit}, points))
    return out


ARROW_KINDS = ("button to command", "command to event", "event to read model", "read model to screen",
               "dashed read model to automation", "dashed read model to automation with a wait label",
               "automation to command", "dashed copy as a source", "between slices through the corridor")


class ArrowsRunRightTest(RenderCase):
    """Time runs left to right, so no arrow the renderer draws points left. For every arrow in the slices picture
    of every flow of the subjects, solid and dashed, inside a slice and between slices through the corridor, each
    segment ends at an x no less than where it starts. The subjects, the example, every fixture the renderer
    accepts and the workshop refund, together draw every kind of arrow."""

    def test_every_segment_of_every_arrow_ends_at_an_x_no_less_than_where_it_starts(self):
        seen = 0
        for label, file, svg in arrow_pictures():
            with self.subTest(f"{label} {file}"):
                seen += len(svg.edges)
                for edge in svg.edges:
                    for (x1, y1), (x2, y2) in segments(polyline(self, edge.get("d"))):
                        self.assertGreaterEqual(x2, x1, f"{edge.get('d')} runs left from {x1} {y1} to {x2} {y2}")
        self.assertGreater(seen, 100)

    def test_the_subjects_draw_the_workshop_refund_and_most_of_the_fixtures(self):
        drawn_subjects = {label for label, _, _ in arrow_pictures()}

        self.assertIn(REFUND.name, drawn_subjects)
        self.assertIn("example", drawn_subjects)
        self.assertGreater(len(drawn_subjects), 25)

    def test_the_subjects_together_draw_at_least_one_arrow_of_every_kind(self):
        seen = Counter()
        for label, file, svg in arrow_pictures():
            for kinds, _ in arrow_kinds(self, svg):
                seen.update(kinds)

        self.assertEqual([], [kind for kind in ARROW_KINDS if not seen[kind]])


class WorkshopRefundButtonTest(RenderCase):
    """The reported defect, in the workshop refund model drawn from its steps: the Accept button of the Payout
    queue sends the Accept money transfer command by an arrow that ran sideways and left."""

    def test_the_arrow_from_the_payout_queues_accept_button_into_the_accept_money_transfer_command_is_one_vertical_segment(self):
        svg = next(svg for label, _, svg in arrow_pictures() if label == REFUND.name)
        found = [(points, start) for points, start, end in connect(self, svg)
                 if start.kind == "screen" and svg.name_of(start) == norm("Payout queue")
                 and end.kind == "command" and svg.name_of(end) == norm("Accept money transfer")]

        (points, screen), = found

        with self.subTest("it leaves the bottom of the button that says Accept"):
            button, = [b for b in svg.buttons if b.y + b.h == points[0][1] and b.x <= points[0][0] <= b.x + b.w
                       and screen.holds(b.x, b.y)]
            self.assertEqual(["Accept"], [t.s for t in svg.texts if "em-wf-btn" in t.classes and button.holds(t.x, t.y)])
        with self.subTest("it is one segment, straight down"):
            self.assertEqual(2, len(points))
            self.assertEqual(points[0][0], points[1][0])
            self.assertLess(points[0][1], points[1][1])


class InputColumnLayoutTest(RenderCase):
    """An automation whose to-do list is built on events in three streams, drawn in a slice of its own so every
    event is a dashed copy in its column. The inputs step right one at a time, so each arrow into the list has a
    channel of its own. No arrow runs from an event into the automation: the list's one dashed arrow carries the
    label of its wait."""

    ON = ["Alpha", "Beta", "Gamma"]

    def automation_on_three_streams(self):
        data = {"eventmodel": 1, "title": "Inputs", "slices": [
            stateChange("Make alpha", command="Make a", event="Alpha", stream="Aa"),
            stateChange("Make beta", command="Make b", event="Beta", stream="Bb"),
            stateChange("Make gamma", command="Make c", event="Gamma", stream="Cc"),
            {"name": "Nudge", "type": "automation",
             "readmodel": {"name": "Nudges due", "on": self.ON},
             "automation": {"name": "Nudger", "on": self.ON, "wait": {"until": "an hour later"}},
             "command": {"name": "Send nudge"}, "events": [{"name": "Nudged", "stream": "Log"}]}]}
        return self.draw_flow(one_flow_each(data))

    def arrows_into_the_automation(self, svg):
        return [(points, end) for points, start, end in connect(self, svg) if end.kind == "automation"]

    def arrows_into_the_list(self, svg):
        return [(points, end) for points, start, end in connect(self, svg) if end.kind == "readmodel"]

    def test_the_inputs_sit_one_step_right_of_each_other_from_the_lowest_lane_up_and_nothing_else_starts_left_of_the_step_after_the_last(self):
        svg = self.automation_on_three_streams()

        with self.subTest("each input has one arrow into the list and none runs from an event into the automation"):
            self.assertEqual(3, len(self.arrows_into_the_list(svg)))
            self.assertEqual([], [1 for _, start, end in connect(self, svg)
                                  if start.kind == "event" and end.kind == "automation"])

        inputs = sorted((c for c in svg.cells if c.kind == "event" and svg.name_of(c) in self.ON), key=lambda c: -c.y)

        with self.subTest("the input in the lowest lane is leftmost"):
            self.assertEqual(["Gamma", "Beta", "Alpha"], [svg.name_of(c) for c in inputs])
        with self.subTest("each further input is one step right of the one below it"):
            self.assertEqual([inputs[0].x + render.DX * k for k in range(3)], [c.x for c in inputs])
        with self.subTest("the rest of the column is a step right of the last input"):
            rest = [c for c in svg.cells if c not in inputs]
            self.assertGreaterEqual(min(c.x for c in rest), inputs[-1].x + render.DX)

    def test_the_one_arrow_with_a_wait_label_enters_the_automation_from_the_left_side_horizontally(self):
        svg = self.automation_on_three_streams()

        into = self.arrows_into_the_automation(svg)

        self.assertEqual(1, len(into))
        for points, automation in into:
            (x1, y1), (x2, y2) = segments(points)[-1]
            self.assertEqual((automation.x, y1), (x2, y2))
            self.assertLess(x1, x2)

    def test_the_wait_label_ends_in_the_left_margin_of_the_column_however_many_events_the_list_is_built_on(self):
        """The label hangs on the one arrow into the automation and ends in the margin left of the column's
        leftmost box, a lane margin clear of it, left of the rise however far right the list's arrow starts."""
        svg = self.automation_on_three_streams()
        label_end = max(t.x for t in svg.texts if "em-note" in t.classes and t.anchor == "end")

        rise, = [points[0][0] for points, _ in self.arrows_into_the_automation(svg)]

        self.assertLess(label_end, rise)
        self.assertEqual(min(c.x for c in svg.cells) - 8 - render.LANE_DX * (render.MARGIN_LANES - 1), label_end)


class ButtonToCommandLayoutTest(RenderCase):
    """A command sent from a button sits under the screen's page, its right edge level with the page's right edge,
    so the arrow from the button runs straight down. The edges are read off the pictures, whatever UNDER says."""

    def test_a_command_sent_from_a_button_has_its_right_edge_on_the_right_edge_of_its_screen_in_the_example_and_the_refund(self):
        seen = 0
        for label, file, svg in arrow_pictures():
            if label not in ("example", REFUND.name):
                continue
            for points, screen, command in connect(self, svg):
                if screen.kind == "screen" and command.kind == "command" \
                        and any(points[0][1] == b.y + b.h for b in svg.buttons):
                    seen += 1
                    with self.subTest(f"{label} {svg.name_of(command)}"):
                        self.assertEqual(screen.x + screen.w, command.x + command.w)
        self.assertGreater(seen, 5)


class BeforeEventsTest(RenderCase):
    """An event listed in `before` is drawn dashed to the left of the slice that reads it, once per flow."""

    CAPTION = "Recorded before this story"
    READ = {"name": "Show the menu", "type": "stateView", "readmodel": {"name": "Menu", "on": ["Menu published"]},
            "screen": {"name": "Board", "to": "Customer", "shows": ["Drink"]}}

    def data(self, before=None, *slices):
        data = {"eventmodel": 1, "title": "Menu", "slices": list(slices or [self.READ])}
        if before is not None:
            data["before"] = before
        return data

    def menu_events(self, svg):
        return [c for c in svg.cells if c.kind == "event" and svg.name_of(c) == "Menu published"]

    def test_it_is_drawn_once_dashed_and_left_of_the_read_model_with_an_arrow_to_it(self):
        svg = self.draw(self.data([{"name": "Menu published", "stream": "Menu"}]))
        [event] = self.menu_events(svg)
        readmodel = next(c for c in svg.cells if c.kind == "readmodel")

        with self.subTest("dashed"):
            self.assertIn("em-ref", event.classes)
        with self.subTest("left of the read model"):
            self.assertLess(event.x, readmodel.x)
        with self.subTest("one arrow to the read model"):
            self.assertEqual(1, len([1 for _, start, end in connect(self, svg) if start is event and end is readmodel]))

    def test_the_legend_names_it(self):
        svg = self.draw(self.data([{"name": "Menu published", "stream": "Menu"}]))

        self.assertEqual([self.CAPTION], [t.s for t in svg.texts if t.s == self.CAPTION])

    def test_the_legend_has_no_entry_for_a_model_without_before(self):
        pay = stateChange("Pay", command="Pay order", event="Order paid")
        read = {**self.READ, "readmodel": {"name": "Paid orders", "on": ["Order paid"]}}

        svg = self.draw(self.data(None, pay, read))

        self.assertNotIn(self.CAPTION, [t.s for t in svg.texts])

    def test_a_before_event_does_not_use_the_named_in_another_slice_legend_entry(self):
        svg = self.draw(self.data([{"name": "Menu published", "stream": "Menu"}]))

        self.assertNotIn("Named here, defined in another slice", [t.s for t in svg.texts])

    def test_a_before_event_nothing_reads_is_not_drawn(self):
        svg = self.draw(self.data([{"name": "Menu published", "stream": "Menu"}, {"name": "Prices set", "stream": "Menu"}]))

        self.assertEqual(["Menu published"], [svg.name_of(c) for c in svg.cells if c.kind == "event"])

    def test_it_is_drawn_once_in_each_flow_that_reads_it(self):
        again = {**self.READ, "name": "Show the menu again", "readmodel": {"name": "Menu again", "on": ["Menu published"]},
                 "screen": {"name": "Poster", "to": "Customer", "shows": ["Drink"]}}
        data = {"eventmodel": 1, "title": "Menu", "before": [{"name": "Menu published", "stream": "Menu"}],
                "flows": [{"name": "First", "slices": [self.READ]}, {"name": "Second", "slices": [again]}]}

        for index in (0, 1):
            with self.subTest(f"flow {index + 1}"):
                svg = self.draw_flow(data, index)
                [event] = self.menu_events(svg)
                self.assertIn("em-ref", event.classes)

    def test_a_model_without_before_draws_the_same_picture(self):
        data = self.data(None, stateChange("Pay", command="Pay order", event="Order paid"))
        plain = self.draw(data)
        empty = self.draw({**data, "before": []})

        self.assertEqual(plain.text, empty.text)


if __name__ == "__main__":
    unittest.main()
