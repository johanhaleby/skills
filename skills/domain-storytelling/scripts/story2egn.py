#!/usr/bin/env python3
"""Render a domain story spec into Egon.io files and an SVG picture.

Reads a compact JSON story spec and writes any of:
    .egn.svg  picture with the Egon model embedded (default)
    .svg      picture only
    .egn      Egon model only
    .png      best effort, needs rsvg-convert / cairosvg / inkscape, or macOS Quick Look
    .board.svg  picture for a page, every element tagged with its steps (default)

Usage:
    python3 story2egn.py story.json [more.json ...]
    python3 story2egn.py --format egn.svg,egn --out-dir docs story.json
    python3 story2egn.py --preview /tmp/look story.json   # plus a .png to look at

Standard library only. See references/spec.md for the spec schema.

Adding a layout check: a note box and its leader line can each land on a shape
or on an arrow, so cover all four pairs rather than the case in front of you.
Report a problem only when some placement could have avoided it, because a
check no author can fix is noise. Every piece of text needs a paper halo or an
opaque shape under it (node, group and edge labels carry a halo, sequence
numbers a filled circle, note text an opaque note, and the title block sits
above the drawing), so a new kind of text needs one of those four.
"""
import argparse
import datetime
import functools
import itertools
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import zlib
from pathlib import Path

EGN_VERSION = "3.0.0"
ACCENT_EGN = "#c8341bff"    # Egon wants eight hex digits, not six
SHAPE = 76                  # Egon shape box, verified against real .egn files
HALF = SHAPE // 2
PIN_X, PIN_Y = 240, 190     # grid step for an explicit "at" override
BOW = 190                   # unit of sideways travel when an arrow has to dodge
GRID = 10                   # Egon snaps to a 10px grid
# The ring, the shapes and the reach between them are fixed pixels, so the type grows
# into whitespace that does not grow with it. Measured on the bundled stories, 1.25 costs
# 0.8% per dimension and 1.4 starts dropping labels onto shapes.
TYPE = 1.25
NAME_PT = round(13 * TYPE)  # a shape's name, a group's name, an arrow's verb
NOTE_PT = round(12 * TYPE)  # a note's body
LABEL_H = round(34 * TYPE)  # room under a shape for its name
NOTE_W = 210                # a note is a fixed width and grows downwards
NOTE_MIN_H = round(52 * TYPE)
NOTE_LINE_H = round(15 * TYPE)
NOTE_PAD_Y = round(26 * TYPE)   # the fold at the top plus a baseline of breathing room
NOTE_TOP = round(20 * TYPE)     # first baseline inside a note, the pair NOTE_PAD_Y is measured against
# A note wraps sooner as the type grows because its box is a hard 210px edge. A name is
# not held to its shape the same way, so wrap() keeps its own character budget and a long
# name is allowed to run wider than the icon above it.
NOTE_CHARS = int(34 / TYPE)     # characters per line in a 210px note, so it wraps sooner
CHAR_W = 6.6 * TYPE         # sans-serif average advance, for geometry checks only
BAND_CHAR_W = 6.6           # the title band keeps 13px, so it keeps the original advance
NAME_LINE_H = round(15 * TYPE)  # baseline to baseline for a two-line name
NAME_TOP = round(4 * TYPE)      # shape bottom to first baseline, the name's clearance from the icon
BADGE_ALONG = 0.16              # where a sequence number parks along its own arrow
NAME_GAP = 4                   # clearance between a name and an arrow that starts under it
DETOUR_RATIO = 1.15     # a route this much longer than the straight line is a detour...
DETOUR_SLACK = 60       # ...once it also wastes this many pixels
SEATING_LIMIT = 8               # outer actors, past which the seatings outnumber what is worth ranking
TRIALS = 8                      # seatings per opener seat worth drawing in full before keeping the one we have
CANVAS_PAD = 90                 # margin around the drawing, and the band's own left inset
COLUMN = 760.0                  # the width a review brief embeds a picture into
LEGIBLE = 7.0                   # the smallest a name may render at once it is force-fit there
BADGE_PT = round(12 * TYPE)     # the digit in the disc, sized with the disc and not with a note
BADGE_R = round(11 * TYPE)      # the disc a sequence number sits in
BADGE_BOX = 2 * BADGE_R + 4     # the room it needs, disc plus a hair of clearance
LABEL_BOX_H = round(20 * TYPE)  # room an arrow's verb needs above the line
LABEL_CHARS = 22                # a longer verb or preposition wraps, so it stays a short run beside its arrow
LABEL_LINE_H = round(15 * TYPE)  # each extra line of a wrapped label
SLIDES = (12, -12, 24, -24, 36, -36)  # sideways nudges a verb may take to clear a tight fan
LABEL_GAP = round(6 * TYPE)     # clearance between an arrow and a verb set beside it
LABEL_LIFT = round(7 * TYPE)    # verb baseline above the line, so the ink sits in the box reserved for it

ICONS_PATH = Path(__file__).resolve().parent / "icons.json"


class SpecError(Exception):
    pass


# --------------------------------------------------------------------------- spec


def _require(cond, msg):
    if not cond:
        raise SpecError(msg)


def load_spec(path: Path) -> dict:
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpecError(f"{path.name}: invalid JSON: {exc}") from exc
    _require(isinstance(spec, dict), f"{path.name}: top level must be an object")
    return spec


SPEC_KEYS = {"title", "scope", "description", "actors", "sentences", "relations", "groups"}
ACTOR_KEYS = {"name", "icon", "note", "at"}
SENTENCE_KEYS = {"n", "from", "verb", "object", "chain", "prep", "to", "note", "changed"}
CHAIN_KEYS = {"prep", "object"}
OBJECT_KEYS = {"name", "icon", "id", "at"}
RELATION_KEYS = {"from", "to", "verb"}
GROUP_KEYS = {"name", "members"}
SCOPE_KEYS = {"granularity", "time", "purity"}


def _no_strays(obj, allowed, where):
    """A key the generator does not know is a key whose content never reaches the picture.

    A spec is hand-written and every field is optional-looking, so a plausible
    invention such as a top-level notes list reads as accepted and then draws
    nothing. Say so at the point the file is read rather than in the drawing.
    """
    stray = sorted(k for k in obj if k not in allowed)
    _require(not stray, f"{where}: unknown field{'s' if len(stray) > 1 else ''} "
                        f"{', '.join(repr(k) for k in stray)}. "
                        f"Known here: {', '.join(sorted(allowed))}")


def validate(spec: dict, icons: dict) -> None:
    _no_strays(spec, SPEC_KEYS, "story")
    if isinstance(spec.get("scope"), dict):
        _no_strays(spec["scope"], SCOPE_KEYS, "scope")
    _require(spec.get("title"), "title is required")
    actors = spec.get("actors") or []
    sentences = spec.get("sentences") or []
    _require(actors, "at least one actor is required")
    _require(sentences, "at least one sentence is required")

    seen = set()
    # First declarer wins, so a collision names one actor and names the same one every run.
    actor_icons = {}
    for a in actors:
        name = a.get("name")
        _require(name, "every actor needs a name")
        _no_strays(a, ACTOR_KEYS, f"actor {name!r}")
        _require(name not in seen, f"actor {name!r} is declared twice; actors appear once per story")
        seen.add(name)
        _require(a.get("icon") in icons, f"actor {name!r} uses unknown icon {a.get('icon')!r}")
        actor_icons.setdefault(a["icon"], name)

    wo_ids = {}
    for i, s in enumerate(sentences, 1):
        where = f"sentence {s.get('n', i)}"
        _no_strays(s, SENTENCE_KEYS, where)
        _require(s.get("from") in seen, f"{where}: 'from' names undeclared actor {s.get('from')!r}")
        if s.get("to") is not None:
            _require(s["to"] in seen, f"{where}: 'to' names undeclared actor {s['to']!r}")
        _require(not s.get("chain") or s.get("object"), f"{where}: a chain continues a work object, so it needs one")
        for h in s.get("chain") or []:
            _no_strays(h, CHAIN_KEYS, f"{where}: chain")
            _require(h.get("object"), f"{where}: every chain hop needs a work object")
        hops = [s.get("object")] + [h.get("object") for h in s.get("chain") or []]
        for obj in (o for o in hops if o is not None):
            _no_strays(obj, OBJECT_KEYS, f"{where}: work object")
            _require(obj.get("name"), f"{where}: work object needs a name")
            _require(obj.get("icon") in icons, f"{where}: unknown icon {obj.get('icon')!r}")
            # The kind survives only as a type string in the .egn, so two shapes sharing an
            # icon are drawn identically and no reading of the picture tells them apart.
            owner = actor_icons.get(obj["icon"])
            _require(owner is None, f"{where}: work object {obj['name']!r} uses icon {obj['icon']!r}, "
                                    f"which actor {owner!r} already has, so one glyph would stand for "
                                    f"both kinds and the reader cannot tell them apart")
            oid = obj.get("id")
            if oid:
                _require(oid not in wo_ids, f"{where}: work object id {oid!r} is already used")
                _require(oid not in seen, f"{where}: work object id {oid!r} collides with an actor name")
                wo_ids[oid] = obj
        if s.get("object") is None:
            _require(s.get("to"), f"{where}: a sentence without a work object must still have a 'to'")

    used = {s.get("from") for s in sentences} | {s.get("to") for s in sentences}
    for name in seen:
        _require(name in used, f"actor {name!r} is declared but never used in a sentence")

    addressable = seen | set(wo_ids)
    for r in spec.get("relations") or []:
        _no_strays(r, RELATION_KEYS, f"relation {r.get('from')!r} -> {r.get('to')!r}")
        for end in ("from", "to"):
            _require(r.get(end) in addressable,
                     f"relation {r.get('from')!r} -> {r.get('to')!r}: {end} names "
                     f"{r.get(end)!r}, which is neither an actor nor a work object id")
    for g in spec.get("groups") or []:
        _no_strays(g, GROUP_KEYS, f"group {g.get('name')!r}")
        _require(g.get("name"), "every group needs a name")
        for m in g.get("members") or []:
            _require(m in addressable,
                     f"group {g['name']!r} has member {m!r}, which is neither an actor "
                     f"nor a work object id")


# --------------------------------------------------------------------------- model


class Node:
    def __init__(self, key, kind, name, icon, pinned=None, changed=False):
        self.key, self.kind, self.name, self.icon = key, kind, name, icon
        self.pinned = pinned
        self.changed = changed
        self.spoke = ()
        self.frame = None       # the frame it is drawn inside, if any
        self.frame_name = ""
        self.steps = set()      # numbers of the sentences that mention it, for the board's tags
        self.cx = self.cy = 0.0
        self.eid = None

    @property
    def box(self):
        return (self.cx - HALF, self.cy - HALF, SHAPE, SHAPE)

    @property
    def label_box(self):
        w = max(len(self.name) * CHAR_W, SHAPE)
        return (self.cx - w / 2, self.cy + HALF, w, LABEL_H)

    @property
    def text_box(self):
        """The box the name is drawn in, sized from its wrapped lines and not from the room label_box reserves."""
        lines = wrap(self.name) or [""]
        w = max(len(line) for line in lines) * CHAR_W
        return (self.cx - w / 2, self.cy + HALF + NAME_TOP - NAME_PT,
                w, NAME_PT * 1.3 + (len(lines) - 1) * NAME_LINE_H)


class Note:
    def __init__(self, key, text, anchor, steps=()):
        self.key, self.text, self.anchor = key, text, anchor
        self.steps = set(steps)
        self.cx = self.cy = 0.0
        self.eid = None
        self.leader = None
        # True when no clear route existed anywhere, so the crossing is the layout's
        # doing and not something the author of the story can move out of the way.
        self.leader_forced = False
        # Every line of the annotation is drawn. A truncated note is a note the
        # reader cannot act on, so the shape grows instead of the text shrinking.
        self.lines = wrap_note(text, NOTE_CHARS)

    @property
    def name(self):
        return f"note on {self.anchor.name}"

    @property
    def height(self):
        return max(NOTE_MIN_H, len(self.lines) * NOTE_LINE_H + NOTE_PAD_Y)

    @property
    def box(self):
        return (self.cx - NOTE_W / 2, self.cy - self.height / 2, NOTE_W, self.height)


class Edge:
    def __init__(self, src, dst, label="", number=None, structural=False, changed=False, step=None):
        self.src, self.dst, self.label = src, dst, label
        self.step = step
        self.number, self.structural = number, structural
        self.changed = changed
        self.path = None
        self.label_at = self.number_at = None
        self.label_box = None

    @property
    def label_lines(self):
        """The verb as drawn. A long run wraps, because one line wider than its arrow runs
        through the actors at either end."""
        return wrap(self.label, width=LABEL_CHARS, lines=None) if self.label else []

    @property
    def label_size(self):
        lines = self.label_lines
        w = max((len(line) for line in lines), default=0) * CHAR_W + 10
        return w, LABEL_BOX_H + (len(lines) - 1) * LABEL_LINE_H


def build(spec):
    """Turn a validated spec into nodes, edges, notes and groups."""
    nodes, edges, notes = {}, [], []
    for a in spec["actors"]:
        nodes[a["name"]] = Node(a["name"], "actor", a["name"], a["icon"], a.get("at"))

    # An anonymous shape gets a generated key, which must not take one an author declared,
    # in this sentence or a later one, nor an actor's name.
    reserved = set(nodes) | {o["id"] for s in spec["sentences"]
                             for o in [s.get("object")] + [h.get("object") for h in s.get("chain") or []]
                             if o and o.get("id")}

    def fresh(key):
        while key in reserved:
            key += "_"
        reserved.add(key)
        return key

    for i, s in enumerate(spec["sentences"]):
        n = s.get("n", i + 1)
        src = nodes[s["from"]]
        obj = s.get("object")
        changed = bool(s.get("changed"))
        src.steps.add(n)
        if s.get("to"):
            nodes[s["to"]].steps.add(n)
        if obj is None:
            edges.append(Edge(src, nodes[s["to"]], s.get("verb", ""), n, changed=changed, step=n))
            continue
        key = obj.get("id") or fresh(f"__wo{i}")
        wo = Node(key, "wo", obj["name"], obj["icon"], obj.get("at"), changed=changed)
        wo.spoke = tuple(sorted(k for k in (s["from"], s.get("to")) if k))
        wo.steps.add(n)
        nodes[key] = wo
        edges.append(Edge(src, wo, s.get("verb", ""), n, changed=changed, step=n))
        # A sentence can pass through several work objects, as in the book's "based on" arrows.
        # Each hop is a shape of its own, reached by an unnumbered arrow carrying its preposition.
        last = wo
        for j, h in enumerate(s.get("chain") or []):
            o = h["object"]
            hk = o.get("id") or fresh(f"__wo{i}_{j}")
            hop = Node(hk, "wo", o["name"], o["icon"], o.get("at"), changed=changed)
            hop.spoke = wo.spoke
            hop.steps.add(n)
            nodes[hk] = hop
            edges.append(Edge(last, hop, h.get("prep", ""), changed=changed, step=n))
            last = hop
        if s.get("to"):
            edges.append(Edge(last, nodes[s["to"]], s.get("prep", ""), changed=changed, step=n))
        if s.get("note"):
            notes.append(Note(f"__note{len(notes)}", s["note"], wo, (n,)))

    for a in spec["actors"]:
        if a.get("note"):
            notes.append(Note(f"__note{len(notes)}", a["note"], nodes[a["name"]]))

    for r in spec.get("relations") or []:
        edges.append(Edge(nodes[r["from"]], nodes[r["to"]], r.get("verb", ""), structural=True))

    groups = [(g["name"], [nodes[m] for m in g.get("members") or []])
              for g in spec.get("groups") or []]
    # A shape is drawn inside one frame, so a member two groups name stays in the first
    for i, (name, members) in enumerate(groups):
        for m in members:
            if m.frame is None:
                m.frame, m.frame_name = i, name
    groups = [(name, [m for m in members if m.frame == i]) for i, (name, members) in enumerate(groups)]
    return nodes, edges, notes, groups


# --------------------------------------------------------------------------- layout


def _snap(v):
    return int(round(v / GRID) * GRID)


RING_STEP = 300      # arc length reserved for each outer actor
SPOKE_SPREAD = 150   # gap between work objects sharing a spoke
SOLO_REACH = 190     # how far a work object with no second actor sits from its actor
STRANGER_REACH = 420 # how far an object may slide to get clear of an actor it has no sentence with
STRANGER_STEP = 20   # how far each slide moves it



def _owners(edges):
    """Which actors each work object shares a sentence with.

    An arrow only names the actor next to it, so a work object in the middle of a chain
    would own neither end of its sentence. Its spoke names both, which covers every hop.
    """
    own = {}
    actors = {}
    for e in edges:
        for n in (e.src, e.dst):
            if n.kind == "actor":
                actors[n.key] = n
        if e.src.kind == "actor" and e.dst.kind != "actor":
            own.setdefault(id(e.dst), set()).add(e.src)
        if e.dst.kind == "actor" and e.src.kind != "actor":
            own.setdefault(id(e.src), set()).add(e.dst)
    for e in edges:
        for n in (e.src, e.dst):
            if n.kind != "actor":
                own.setdefault(id(n), set()).update(actors[k] for k in n.spoke if k in actors)
    return own


def _clear_of_strangers(mx, my, px, py, ends, actors):
    """Slide a work object off a stranger's doorstep, along its own chord.

    A reader attributes a work object to whoever it sits nearest rather than to
    whoever the arrow comes from, and two actors facing each other across the ring
    have their midpoint in the middle of the ring, where the protagonist stands.
    Sliding along the chord's outward normal keeps the two arrows symmetric.
    """
    strangers = [a for a in actors if a not in ends]
    if not strangers:
        return mx, my

    def nearest(x, y, group):
        return min(math.hypot(x - a.cx, y - a.cy) for a in group)

    # Outwards, because that is the side with canvas to spare. Sliding the other way
    # cleared nothing extra when it was measured, so it is not worth the code.
    ux, uy = (px, py) if (mx * px + my * py) >= 0 else (-px, -py)
    landing = (mx, my)
    for step in range(1, int(STRANGER_REACH / STRANGER_STEP) + 1):
        x, y = mx + ux * step * STRANGER_STEP, my + uy * step * STRANGER_STEP
        if nearest(x, y, ends) <= nearest(x, y, strangers):
            return x, y
        landing = (x, y)

    # Two actors sitting exactly opposite have the stranger on their midpoint, and no
    # perpendicular slide reaches past that, because the stranger stays on the shorter
    # side of every right triangle the slide makes. Move along the chord towards the
    # nearer of the object's own actors instead, which always clears and which leans the
    # object towards one of the two actors it belongs to rather than towards a third.
    near = min(ends, key=lambda a: math.hypot(landing[0] - a.cx, landing[1] - a.cy))
    span = math.hypot(near.cx - landing[0], near.cy - landing[1]) or 1.0
    vx, vy = (near.cx - landing[0]) / span, (near.cy - landing[1]) / span
    for step in range(1, int(span / STRANGER_STEP) + 1):
        x, y = landing[0] + vx * step * STRANGER_STEP, landing[1] + vy * step * STRANGER_STEP
        if nearest(x, y, ends) <= nearest(x, y, strangers):
            return x, y
    return landing


def _cast(nodes, edges):
    """Who holds the middle, who sits round it, and which actors each work object joins.

    The seating search asks the same question the layout does, and two answers built from
    two different counts once put a work object's own actor in nobody's seat.
    """
    actors = [n for n in nodes.values() if n.kind == "actor"]
    work = [n for n in nodes.values() if n.kind == "wo"]
    partners, order = {}, {}
    for i, e in enumerate(edges):
        for a, b in ((e.src, e.dst), (e.dst, e.src)):
            if b.kind == "wo" and a.kind == "actor":
                partners.setdefault(b.key, [])
                if a.key not in partners[b.key]:
                    partners[b.key].append(a.key)
                order.setdefault(a.key, i)
    for a in actors:
        order.setdefault(a.key, len(edges))
    load = {a.key: sum(1 for w in work if a.key in partners.get(w.key, [])) for a in actors}
    hero = max(actors, key=lambda a: (load[a.key], -order[a.key]))
    return hero, sorted((a for a in actors if a is not hero), key=lambda a: order[a.key]), partners


def layout(nodes, edges, seating=None):
    """Protagonist in the middle, other actors around it, work objects on the spokes.

    This is the layout the book's own examples use: the cinema story puts the
    moviegoer at the centre, cashier, concession stand, usher and projectionist
    around the outside, and every ticket, snack and movie on the line between the
    two actors that sentence involves. Sequence is carried by the numbers, not by
    position, which is why a left-to-right band reads wrong.
    """
    actors = [n for n in nodes.values() if n.kind == "actor"]
    work = [n for n in nodes.values() if n.kind == "wo"]
    hero, others, partners = _cast(nodes, edges)

    hero.cx = hero.cy = 0.0
    n = max(len(others), 1)
    # The ring has to grow with the number of work objects too, not just the
    # number of actors, or a long story packs its spokes until nothing fits.
    radius = max(430.0, RING_STEP * n / (2 * math.pi), 130.0 + 34.0 * len(work))
    # Wider than tall, because diagrams get read on landscape screens and pages,
    # and offset by half a step so two actors do not stack straight above one another.
    rx, ry = radius * 1.35, radius * 0.82
    # Sequence is carried by the numbers, but the eye still starts on the left, so
    # the ring is turned to open the story there. Whoever speaks first takes the
    # first seat and the ring is walked leftwards from it. The tilt below can leave
    # another seat further left in a cast of five or more, and the seating search
    # tries the opener there too. When the protagonist
    # is the one who speaks first it already holds the middle, so sentence one has
    # to run outwards instead and the ring is walked the other way.
    numbered = [e for e in edges if e.number is not None]
    opener = min(numbered, key=lambda e: e.number).src if numbered else hero
    outwards = opener is hero
    turn = 1.0 if outwards else -1.0
    first_seat = 0.0 if outwards else math.pi
    # Half a step, so that with an even cast no two actors stack up the same
    # vertical line. One actor round the hub has nothing to stand clear of, and
    # tilting it there would only push it off the reading line.
    tilt = turn * (math.pi / n - math.pi / 2) if n > 1 else 0.0
    seats = [(rx * math.cos(first_seat + tilt + turn * 2 * math.pi * i / n),
              ry * math.sin(first_seat + tilt + turn * 2 * math.pi * i / n)) for i in range(n)]
    if seating:
        by_key = {a.key: a for a in others}
        # A seating naming anyone else would drop an actor on the floor and leave it wherever
        # the last draw put it, which is usually somebody else's seat.
        _require(sorted(seating) == sorted(by_key), "seating must name every outer actor once")
        others = [by_key[k] for k in seating]
    for a, (x, y) in zip(others, seats):
        a.cx, a.cy = x, y

    spokes = {}
    for w in work:
        keys = w.spoke or tuple(sorted(partners.get(w.key, [])))
        spokes.setdefault(keys, []).append(w)

    for keys, members in spokes.items():
        ends = [nodes[k] for k in keys if k in nodes]
        k = len(members)
        if len(ends) >= 2:
            ax, ay, bx, by = ends[0].cx, ends[0].cy, ends[1].cx, ends[1].cy
            mx, my = (ax + bx) / 2, (ay + by) / 2
            dx, dy = bx - ax, by - ay
            span = math.hypot(dx, dy) or 1.0
            px, py = -dy / span, dx / span      # perpendicular to the spoke
        elif ends:
            a = ends[0]
            span = math.hypot(a.cx, a.cy) or 1.0
            ux, uy = (a.cx / span, a.cy / span) if span > 1 else (0.0, -1.0)
            mx, my = a.cx + ux * SOLO_REACH, a.cy + uy * SOLO_REACH
            px, py = -uy, ux
        else:
            mx, my, px, py = 0.0, -radius - SOLO_REACH, 1.0, 0.0
        if len(ends) >= 2:
            mx, my = _clear_of_strangers(mx, my, px, py, ends, actors)
        for j, w in enumerate(members):
            off = (j - (k - 1) / 2) * SPOKE_SPREAD
            w.cx, w.cy = mx + px * off, my + py * off

    for n in nodes.values():
        if n.pinned:
            col, row = n.pinned
            n.cx, n.cy = col * PIN_X, row * PIN_Y

    _gather_frames(nodes)
    _separate(nodes)
    _clear_frames(nodes)
    # Stepping a work object out of a frame can put it on another shape
    for _ in range(FRAME_SETTLE if _frames(nodes) else 0):
        if not _crowded(nodes):
            break
        _separate(nodes)
        _clear_frames(nodes)
    for n in nodes.values():
        n.cx, n.cy = _snap(n.cx), _snap(n.cy)


FRAME_PITCH = 200   # centre to centre, the nearest two members of a frame are drawn
FRAME_SIDE = 30     # a frame's margin left and right of its members
FRAME_TOP = 40      # room above the members for the frame's name
FRAME_BOTTOM = 10   # margin under the lowest name
FRAME_GAP = 20      # clearance between a frame and anything outside it
FRAME_ROUNDS = 200
FRAME_PROGRESS = 1.0  # square pixels an accepted move must take off an overlap
FRAME_SETTLE = 3    # rounds of separating shapes and clearing frames again


def _frames(nodes):
    frames = {}
    for n in nodes.values():
        if n.frame is not None:
            frames.setdefault(n.frame, []).append(n)
    return frames


def frame_rect(members, notes=(), name=""):
    """The box a frame is drawn as: its members' icons and names, their notes, and its own name."""
    boxes = [b for m in members for b in (m.box, m.text_box)] + [n.box for n in notes]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    w = max(x1 - x0 + 2 * FRAME_SIDE, len(name) * CHAR_W + 2 * FRAME_SIDE)
    return (x0 - FRAME_SIDE, y0 - FRAME_TOP, w, y1 - y0 + FRAME_TOP + FRAME_BOTTOM)


def _gather_frames(nodes):
    """Pull each frame's members together round their middle, keeping where each sits from the others.

    The ring seats actors by who they talk to, not by frame, so two members can start a
    whole ring apart with strangers between them.
    """
    for members in _frames(nodes).values():
        free = [m for m in members if not m.pinned]
        if len(free) < 2:
            continue
        mx = sum(m.cx for m in free) / len(free)
        my = sum(m.cy for m in free) / len(free)
        closest = min(math.hypot(a.cx - b.cx, a.cy - b.cy) for a, b in itertools.combinations(free, 2))
        if closest <= FRAME_PITCH:
            continue
        f = FRAME_PITCH / closest
        for m in free:
            m.cx, m.cy = mx + (m.cx - mx) * f, my + (m.cy - my) * f


def _ways_out(inner, outer):
    """The four moves that take box inner clear of box outer, shortest first."""
    ix, iy, iw, ih = inner
    ox, oy, ow, oh = outer
    moves = ((ox - FRAME_GAP - (ix + iw), 0.0), (ox + ow + FRAME_GAP - ix, 0.0),
             (0.0, oy - FRAME_GAP - (iy + ih)), (0.0, oy + oh + FRAME_GAP - iy))
    return sorted(moves, key=lambda m: abs(m[0]) + abs(m[1]))


def _clear_frames(nodes):
    """Move what does not belong in a frame out of it, and frames off each other.

    A work object that strays into a frame steps out. An actor holds its seat on the ring
    and the frame moves off it instead, and of two frames on top of each other the later
    one moves.

    Some layouts only clear by passing one actor over another on the way, and others end with
    an actor left on another that way, so the frames are cleared twice from the same start,
    once allowing such a pass and once refusing it. The run whose frames overlap less wins,
    since a shape inside a frame it is not in misstates who belongs there, then the one with
    fewer actors on one another, and on a tie the first.
    """
    start = _positions(nodes)
    _clear_frames_once(nodes, strict=False)
    loose, score = _positions(nodes), (_frame_trouble(nodes), _actors_on_actors(nodes))
    _restore(nodes, start)
    _clear_frames_once(nodes, strict=True)
    if (_frame_trouble(nodes), _actors_on_actors(nodes)) >= score:
        _restore(nodes, loose)


def _positions(nodes):
    return {key: (n.cx, n.cy) for key, n in nodes.items()}


def _restore(nodes, positions):
    for key, (x, y) in positions.items():
        nodes[key].cx, nodes[key].cy = x, y


def _clear_frames_once(nodes, strict):
    stuck = set()   # pairs that pins hold together, so no move can part them
    seen = {_layout(nodes)}   # a move back to one of these would start a cycle
    for _ in range(FRAME_ROUNDS):
        moved = False
        frames = _frames(nodes)
        rect = lambda key: frame_rect(frames[key], name=frames[key][0].frame_name)
        rects = {key: rect(key) for key in frames}
        for earlier, later in itertools.combinations(rects, 2):
            if (earlier, later) in stuck or not _overlap(rects[later], rects[earlier], pad=FRAME_GAP):
                continue
            gap = lambda: _overlap_area(_grown(rect(later), FRAME_GAP), rect(earlier))
            attempt = lambda shapes, dx, dy: _try(shapes, dx, dy, gap, nodes, seen, strict)
            # A frame held by pins stays, and the other one moves the opposite way
            moved = any(attempt(frames[later], dx, dy) or attempt(frames[earlier], -dx, -dy)
                        for dx, dy in _ways_out(rects[later], rects[earlier]))
            if moved:
                break
            stuck.add((earlier, later))
        if moved:
            stuck.clear()
            continue
        for key, members in frames.items():
            for n in nodes.values():
                if (key, n.key) in stuck or n.frame == key \
                        or not _overlap(_footprint(n), rects[key], pad=FRAME_GAP):
                    continue
                ways = _ways_out(_footprint(n), rects[key])
                gap = lambda: _overlap_area(_grown(_footprint(n), FRAME_GAP), rect(key))
                walls = [r for k, r in rects.items() if k not in (key, n.frame)]
                # A stranger only steps out onto free ground, by the nearest side that has some
                landings = lambda: sorted((m for m in (_landing(n, dx, dy, nodes, walls) for dx, dy in ways) if m),
                                          key=lambda m: abs(m[0]) + abs(m[1]))
                step = lambda: any(_try([n], *move, gap, nodes, seen, strict) for move in landings())
                shove = lambda: any(_try(members, -dx, -dy, gap, nodes, seen, strict) for dx, dy in ways)
                moved = step() or shove() if n.kind == "wo" and n.frame is None else shove() or step()
                if moved:
                    break
                stuck.add((key, n.key))
            if moved:
                break
        if not moved:
            return
        # A move elsewhere can open a way the pins blocked before
        stuck.clear()


def _frame_trouble(nodes):
    """How much the frames overlap each other and the shapes that are not in them, in square pixels."""
    frames = _frames(nodes)
    rects = {key: frame_rect(members, name=members[0].frame_name) for key, members in frames.items()}
    trouble = sum(_overlap_area(_grown(a, FRAME_GAP), b) for a, b in itertools.combinations(rects.values(), 2))
    for key, r in rects.items():
        trouble += sum(_overlap_area(_grown(_footprint(n), FRAME_GAP), r) for n in nodes.values() if n.frame != key)
    return trouble


def _actors_on_actors(nodes):
    """Pairs of actors whose icons overlap, which separating the work objects afterwards cannot undo."""
    actors = [n for n in nodes.values() if n.kind == "actor"]
    return sum(1 for a, b in itertools.combinations(actors, 2) if _overlap(a.box, b.box, pad=0))


def _layout(nodes):
    return tuple((round(n.cx), round(n.cy)) for n in nodes.values())


def _try(shapes, dx, dy, gap, nodes, seen, strict):
    """Move the unpinned shapes by dx, dy, keep the move if it helps, and say whether it was kept.

    A move helps when it shrinks gap(), the overlap it was made for, by more than rounding
    without adding to the frames' trouble elsewhere, and when strict, without laying one actor
    on another. A move that leaves gap() alone still helps when it shrinks that trouble overall
    and lifts one actor off another, which nothing after this step would do. Either way it must
    not go back to a layout already seen. A pinned member can hold a frame across the same edge
    however far the others go, and two strangers can trade one frame between them, so both
    checks matter.
    """
    free = [s for s in shapes if not s.pinned]
    if not free:
        return False
    before, trouble, crowding = gap(), _frame_trouble(nodes), _actors_on_actors(nodes)
    for s in free:
        s.cx, s.cy = s.cx + dx, s.cy + dy
    layout, after = _layout(nodes), _frame_trouble(nodes)
    crowded = _actors_on_actors(nodes)
    helps = (gap() < before - FRAME_PROGRESS and after <= trouble and (crowded <= crowding or not strict)) or (
        after < trouble - FRAME_PROGRESS and crowded < crowding)
    if helps and layout not in seen:
        seen.add(layout)
        return True
    for s in free:
        s.cx, s.cy = s.cx - dx, s.cy - dy
    return False


def _grown(box, pad):
    x, y, w, h = box
    return (x - pad, y - pad, w + 2 * pad, h + 2 * pad)


def _landing(node, dx, dy, nodes, walls):
    """The move along dx, dy that takes node past any frame in its way onto free ground, or None."""
    x, y, w, h = _footprint(node)
    for _ in range(len(walls) + 1):
        hit = next((wall for wall in walls if _overlap((x + dx, y + dy, w, h), wall, pad=FRAME_GAP)), None)
        if hit is None:
            return (dx, dy) if _free_at(node, dx, dy, nodes, walls) else None
        wx, wy, ww, wh = hit
        # Half a pixel more, so rounding cannot leave the box touching the wall it just cleared
        clear = FRAME_GAP + 0.5
        if dx:
            dx = wx + ww + clear - x if dx > 0 else wx - clear - (x + w)
        else:
            dy = wy + wh + clear - y if dy > 0 else wy - clear - (y + h)
    return None


def _free_at(node, dx, dy, nodes, walls=()):
    """Whether node's footprint, moved by dx, dy, lands clear of every other shape and of walls."""
    x, y, w, h = _footprint(node)
    moved = (x + dx, y + dy, w, h)
    return not any(_overlap(moved, _footprint(o), pad=0) for o in nodes.values() if o is not node) \
        and not any(_overlap(moved, wall, pad=FRAME_GAP) for wall in walls)


def _crowded(nodes):
    """Whether two shapes' footprints overlap where at least one of them can move."""
    for a, b in itertools.combinations(nodes.values(), 2):
        if (a.kind == "wo" and not a.pinned) or (b.kind == "wo" and not b.pinned):
            if _overlap(_footprint(a), _footprint(b), pad=0):
                return True
    return False


def _footprint(node):
    """The shape plus the room its name needs underneath it."""
    w = max(len(node.name) * CHAR_W + 16, SHAPE)
    return (node.cx - w / 2, node.cy - HALF, w, SHAPE + LABEL_H)


def _separate(nodes, rounds=1200, damping=0.55):
    """Relax work objects apart until nothing collides.

    Displacements are accumulated over a whole pass and then applied together.
    Applying them one pair at a time makes two shapes take turns shoving each
    other and the loop never settles.
    """
    # A pin is the author's last resort after a warning, so nothing may shove it. An
    # overlap it causes is reported rather than quietly relaxed away.
    movable = [n for n in nodes.values() if n.kind == "wo" and not n.pinned]
    everything = list(nodes.values())
    for _ in range(rounds):
        push = {n.key: [0.0, 0.0] for n in movable}
        worst = 0.0
        for a in movable:
            ax, ay, aw, ah = _footprint(a)
            for b in everything:
                if b is a:
                    continue
                bx, by, bw, bh = _footprint(b)
                ox = min(ax + aw, bx + bw) - max(ax, bx)
                oy = min(ay + ah, by + bh) - max(ay, by)
                if ox <= 0 or oy <= 0:
                    continue
                worst = max(worst, min(ox, oy))
                dx, dy = a.cx - b.cx, a.cy - b.cy
                if dx == 0 and dy == 0:
                    angle = (zlib.crc32(a.key.encode()) % 360) * math.pi / 180
                    dx, dy = math.cos(angle), math.sin(angle)
                dist = math.hypot(dx, dy)
                force = min(ox, oy) / 2 + 5
                weight = 1.0 if b.kind == "actor" else 0.5
                push[a.key][0] += dx / dist * force * weight
                push[a.key][1] += dy / dist * force * weight
        if worst == 0.0:
            return
        for n in movable:
            n.cx += push[n.key][0] * damping
            n.cy += push[n.key][1] * damping


# Tried in order, so a note keeps its outward position when that position works
# and only swings round the anchor when it does not.
_NOTE_TURNS = tuple(
    t for pair in ((a, -a) for a in range(0, 181, 12)) for t in pair if -180 < t <= 180)


def _segments_cross(p1, p2, p3, p4):
    """Whether segment p1p2 crosses segment p3p4."""
    # Inlined rather than a nested helper, because layout calls this a few hundred thousand times
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = p1, p2, p3, p4
    if ((dx - cx) * (ay - cy) - (dy - cy) * (ax - cx) > 0) == ((dx - cx) * (by - cy) - (dy - cy) * (bx - cx) > 0):
        return False
    return ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax) > 0) != ((bx - ax) * (dy - ay) - (by - ay) * (dx - ax) > 0)


_LEADER_EXITS = tuple((math.cos(math.radians(d)), math.sin(math.radians(d)))
                      for d in range(0, 360, 30))


def _edge_points(e):
    """Sampled points along an arrow, with the box that contains them.

    Cached because the placement search asks thousands of times while a route is
    only sampled once per layout, and the box lets most arrows be dismissed
    without walking their segments at all.
    """
    cached = getattr(e, "_sampled", None)
    if cached is None or cached[0] is not e.path:
        pts = sample(e.path)
        xs = [x for x, _ in pts]
        ys = [y for _, y in pts]
        cached = (e.path, pts, (min(xs), min(ys), max(xs), max(ys)))
        e._sampled = cached
    return cached[1], cached[2]


def _boxes_apart(one, two):
    """Whether two min/max boxes cannot possibly touch."""
    ax0, ay0, ax1, ay1 = one
    bx0, by0, bx1, by1 = two
    return ax1 < bx0 or bx1 < ax0 or ay1 < by0 or by1 < ay0


def _leader_shapes(anchor, cx, cy, rich=False):
    """The leader routes to try, cheapest and tidiest first.

    A straight line from the anchor's border is the tidiest and usually works. The
    centre is where every arrow touching the anchor converges, so starting there
    crosses them all and also draws the dashed line over the icon.

    When the anchor is hemmed in, the straight line and the two elbows all leave in
    the direction of the note and inherit whatever stands that way. The stub routes
    leave through a gap first and only then run to the note, which is what gets a
    leader out of a crowded middle.
    """
    a = border(anchor, cx, cy)
    b = (cx, cy)
    routes = [[a, b],
              [a, (b[0], a[1]), b],
              [a, (a[0], b[1]), b]]
    if not rich:
        return routes
    for ux, uy in _LEADER_EXITS:
        for reach in (SHAPE, SHAPE * 2):
            stub = (anchor.cx + ux * reach, anchor.cy + uy * reach)
            routes.append([border(anchor, *stub), stub, b])
    return routes


def _leader_blocked(pts, anchor, nodes, notes, edges=()):
    """Whether a leader route runs through anything but its own anchor.

    Four pairs have to be checked in all, because there are two kinds of thing to
    place and two kinds of obstacle. A note is a box and its leader is a line, and
    either can land on a shape or on an arrow. Three of the four were covered
    first, and the missing one put a leader straight across an arrow.
    """
    for start, end in zip(pts, pts[1:]):
        for i in range(1, 32):
            t = i / 32
            x = start[0] + (end[0] - start[0]) * t
            y = start[1] + (end[1] - start[1]) * t
            for other in nodes:
                if other is anchor:
                    continue
                for bx, by, bw, bh in (other.box, other.label_box):
                    if bx < x < bx + bw and by < y < by + bh:
                        return True
            for other in notes:
                bx, by, bw, bh = other.box
                if bx < x < bx + bw and by < y < by + bh:
                    return True

        seg_box = (min(start[0], end[0]), min(start[1], end[1]),
                   max(start[0], end[0]), max(start[1], end[1]))
        for e in edges:
            # An arrow that ends on the anchor is crossed by definition, because the
            # leader leaves from the anchor's border and the arrow stops there too.
            if e.path is None or e.src is anchor or e.dst is anchor:
                continue
            epts, ebox = _edge_points(e)
            if _boxes_apart(seg_box, ebox):
                continue
            for a, b in zip(epts, epts[1:]):
                if _segments_cross(start, end, a, b):
                    return True
    return False


def _clear_leader(anchor, cx, cy, nodes, notes, edges=(), rich=False):
    """The first leader route with nothing in its way, or None."""
    for pts in _leader_shapes(anchor, cx, cy, rich):
        if not _leader_blocked(pts, anchor, nodes, notes, edges):
            return pts
    return None


def _note_on_edge(box, edges):
    """Whether a note box has an arrow running under it."""
    bx, by, bw, bh = box
    for e in edges:
        if e.path is None:
            continue
        epts, ebox = _edge_points(e)
        if _boxes_apart((bx, by, bx + bw, by + bh), ebox):
            continue
        for x, y in epts:
            if bx < x < bx + bw and by < y < by + bh:
                return True
    return False


# Enough near candidates to find a stub route when one exists. They are collected
# in outward scan order, so trying them in order keeps a note close to its anchor.
_RICH_CANDIDATES = 250


def _search(note, nodes, shapes, others, edges, walls=()):
    """Scan outward for a position, allowing only a straight or single-elbow leader.

    Returns the first position that needs nothing further, the fallbacks for when
    there is none, and the near positions worth retrying with a stub route.
    """
    a = note.anchor
    span = math.hypot(a.cx, a.cy)
    base = math.atan2(a.cy, a.cx) if span > 1 else math.pi / 2
    clear = off_arrows = boxes_only = astray = adrift = loose = None
    candidates = []
    for step in range(0, 1500, 50):
        for turn in _NOTE_TURNS:
            ang = base + math.radians(turn)
            note.cx = a.cx + math.cos(ang) * (SOLO_REACH + step)
            note.cy = a.cy + math.sin(ang) * (SOLO_REACH + step)
            if any(_overlap(note.box, o.box) for o in shapes + others):
                continue
            # A note inside another frame reads as part of it
            if any(_overlap(note.box, w, pad=FRAME_GAP) for w in walls):
                continue
            # A name hangs under its shape, the anchor's included, and a note must stay off it too.
            if any(_overlap(note.box, s.text_box) for s in shapes):
                continue
            # A reader takes a note for one on whatever shape sits nearest, so a spot nearer
            # another shape is only kept for when the scan finds no spot of the note's own.
            # A clear leader still says whose note it is, which a note lying on an arrow cannot.
            if _far_notes(nodes, [note]):
                if adrift is None:
                    adrift = (note.cx, note.cy)
                if not _note_on_edge(note.box, edges):
                    if loose is None:
                        loose = (note.cx, note.cy)
                    if astray is None and _clear_leader(a, note.cx, note.cy, nodes.values(), others, edges):
                        astray = (note.cx, note.cy)
                continue
            if boxes_only is None:
                boxes_only = (note.cx, note.cy)
            if _note_on_edge(note.box, edges):
                continue
            if off_arrows is None:
                off_arrows = (note.cx, note.cy)
            if len(candidates) < _RICH_CANDIDATES:
                candidates.append((note.cx, note.cy))
            if _clear_leader(a, note.cx, note.cy, nodes.values(), others, edges):
                clear = (note.cx, note.cy)
                break
        if clear:
            break
    return clear, off_arrows or astray or loose, boxes_only or adrift, candidates


def _place_one(note, nodes, shapes, others, edges, walls=()):
    """Put one note where nothing is in the way, and record the leader it gets.

    Tiers, best first. Nothing in the way beats a crossed leader line, and a crossed
    leader beats a note overlapping an arrow. A spot nearer another shape reads as that
    shape's note, but its leader line still says whose note it is, which a note lying on
    an arrow cannot. So it comes after a spot of the note's own and before any spot on an
    arrow.

    One outward scan, then the stub routes are retried over the near positions that
    scan already found, nearest first. Rescanning every position with the stub
    routes was both an order of magnitude slower and worse, because it would find a
    clear route a thousand pixels out and exile the note there rather than keep it
    beside its anchor.
    """
    a = note.anchor
    clear, off_arrows, boxes_only, candidates = _search(note, nodes, shapes, others, edges, walls)
    if clear is None:
        for cx, cy in candidates:
            if _clear_leader(a, cx, cy, nodes.values(), others, edges, rich=True):
                clear = (cx, cy)
                break
    note.cx, note.cy = clear or off_arrows or boxes_only or (a.cx, a.cy + SOLO_REACH)
    # Egon snaps to a 10px grid, and the shift is inside the overlap padding.
    note.cx, note.cy = _snap(note.cx), _snap(note.cy)
    route = _clear_leader(a, note.cx, note.cy, nodes.values(), others, edges, rich=True)
    note.leader_forced = route is None
    note.leader = route or [border(a, note.cx, note.cy), (note.cx, note.cy)]


def _place_notes(nodes, notes, edges=()):
    """Notes sit outside their anchor, turned and pushed until nothing is in the way.

    Two passes, because the first one places each note against the notes already
    down, so a note put down late can land across the leader of an early one. The
    second pass re-places every note knowing where all the others ended up.
    """
    shapes = list(nodes.values())
    frames = {key: frame_rect(members) for key, members in _frames(nodes).items()}

    def walls(note):
        return [r for key, r in frames.items() if key != note.anchor.frame]

    placed = []
    for note in notes:
        _place_one(note, nodes, shapes, placed, edges, walls(note))
        placed.append(note)

    for note in notes:
        others = [n for n in notes if n is not note]
        if _leader_blocked(note.leader, note.anchor, nodes.values(), others, edges):
            _place_one(note, nodes, shapes, others, edges, walls(note))


def _overlap(a, b, pad=8):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return (ax - pad < bx + bw and bx - pad < ax + aw
            and ay - pad < by + bh and by - pad < ay + ah)


# --------------------------------------------------------------------------- geometry


def border(node, tx, ty):
    """Where the line from node's centre towards (tx, ty) leaves its box."""
    dx, dy = tx - node.cx, ty - node.cy
    if dx == 0 and dy == 0:
        return node.cx, node.cy
    sx = HALF / abs(dx) if dx else math.inf
    sy = HALF / abs(dy) if dy else math.inf
    s = min(sx, sy)
    return node.cx + dx * s, node.cy + dy * s


def _inside(box, x, y):
    bx, by, bw, bh = box
    return bx < x < bx + bw and by < y < by + bh


def _box_exit(box, x, y, tx, ty):
    """Where the line from (x, y) towards (tx, ty) leaves box, or (x, y) when it starts outside."""
    if not _inside(box, x, y):
        return x, y
    bx, by, bw, bh = box
    t = 1.0
    for p, d, lo, hi in ((x, tx - x, bx, bx + bw), (y, ty - y, by, by + bh)):
        if d:
            t = min(t, ((hi if d > 0 else lo) - p) / d)
    return x + (tx - x) * t, y + (ty - y) * t


def _below_the_name(node, tx, ty):
    """Where an arrow towards (tx, ty) leaves node: the icon's border, or the point past the
    name when the line runs through the text under the icon."""
    return _past_the_name(node, *border(node, tx, ty), tx, ty)


def _past_the_name(node, x, y, tx, ty):
    """(x, y), or the point past node's name when the line from there towards (tx, ty) runs
    through the text under the icon."""
    bx, by, bw, bh = node.text_box
    bx, by, bw, bh = bx - NAME_GAP, by - NAME_GAP, bw + 2 * NAME_GAP, bh + 2 * NAME_GAP
    span = math.hypot(tx - x, ty - y)
    if span < 1:
        return x, y
    ux, uy = (tx - x) / span, (ty - y) / span
    reach = min(span / 2, SHAPE + LABEL_H)
    inside = [d for d in range(int(reach) + 1)
              if bx < x + ux * d < bx + bw and by < y + uy * d < by + bh]
    if not inside:
        return x, y
    d = inside[-1] + 1
    return x + ux * d, y + uy * d


def note_line(note):
    """The waypoints of note's line, its leader stopped at the anchor's icon and name and at
    the note's edge. Egon draws a note without a fill, so a line run to either centre shows
    through the icon and the note's text."""
    a = note.anchor
    route = note.leader or [(a.cx, a.cy), (note.cx, note.cy)]
    # An elbow can already lie inside the note, so the line ends where it first enters it
    i = next(i for i in range(1, len(route)) if _inside(note.box, *route[i]) or i == len(route) - 1)
    end = _box_exit(note.box, *route[i], *route[i - 1])
    start = _box_exit(a.box, *route[0], *route[1])
    named = _past_the_name(a, *start, *route[1])
    if not _inside(note.box, *named):
        start = named
    return [start, *route[1:i], end]


def endpoints(edge):
    return (_below_the_name(edge.src, edge.dst.cx, edge.dst.cy),
            _below_the_name(edge.dst, edge.src.cx, edge.src.cy))


def _bow(e, sign, amp):
    """Arc the arrow sideways off the straight line, whichever way that points.

    The offset is perpendicular to the arrow itself rather than vertical, because
    a radial layout has no privileged up.
    """
    (x1, y1), (x2, y2) = endpoints(e)
    dx, dy = x2 - x1, y2 - y1
    span = math.hypot(dx, dy) or 1.0
    px, py = -dy / span * sign * amp * BOW, dx / span * sign * amp * BOW
    return ("cubic", (x1, y1),
            (x1 + dx / 3 + px, y1 + dy / 3 + py),
            (x1 + 2 * dx / 3 + px, y1 + 2 * dy / 3 + py),
            (x2, y2))


def _candidates(e):
    yield ("line", *endpoints(e))
    for amp in (0.3, 0.5, 0.75, 1.0, 1.35, 1.8, 2.3):
        for sign in (-1, 1):
            yield _bow(e, sign, amp)


def _solid_boxes(n, e):
    """What an arrow must not run through: a foreign shape and its name, and the name
    under its own endpoints. An arrow leaves the icon itself, so only its own name is in the way."""
    if n is e.src or n is e.dst:
        return [n.text_box]
    return [n.box, n.text_box]


def _hits(r, e, nodes):
    pts = sample(r)
    x0, y0, x1, y1 = _extent(r)
    count = 0
    for n in nodes.values():
        for bx, by, bw, bh in _solid_boxes(n, e):
            if x1 <= bx or x0 >= bx + bw or y1 <= by or y0 >= by + bh:
                continue
            if any(bx < x < bx + bw and by < y < by + bh for x, y in pts):
                count += 1
    return count


def _crossing_point(p1, p2, p3, p4):
    """Where segment p1p2 crosses segment p3p4, or None when they do not cross."""
    if not _segments_cross(p1, p2, p3, p4):
        return None
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = p1, p2, p3, p4
    turn = (bx - ax) * (dy - cy) - (by - ay) * (dx - cx)
    if not turn:
        # Parallel segments that rounding lets through lie along each other, they do not cross
        return None
    s = ((cx - ax) * (dy - cy) - (cy - ay) * (dx - cx)) / turn
    return ax + s * (bx - ax), ay + s * (by - ay)


def _paths_cross(one, two):
    """Whether two routed arrows cross away from a shared endpoint."""
    shared = [n for n in (one.src, one.dst) if n in (two.src, two.dst)]
    if not shared:
        return _routes_cross(one.path, two.path)
    # Two arrows out of one hub meet at its icon and name, and may touch where both attach to it,
    # which is no crossing, but a bowed one can still swing over its neighbour just beside it
    shapes = [(x - NAME_GAP, y - NAME_GAP, w + 2 * NAME_GAP, h + 2 * NAME_GAP)
              for n in shared for x, y, w, h in (n.box, n.text_box)]
    mine, theirs = sample(one.path), sample(two.path)
    ends = [[path[0] if e.src is n else path[-1] for e, path in ((one, mine), (two, theirs))]
            for n in shared]

    def away_from_shared(x, y):
        # Contact is a point by both arrows' ends, a point by only one of them is a crossing
        return (not any(_inside(b, x, y) for b in shapes)
                and not any(all(math.hypot(x - ex, y - ey) <= NAME_GAP for ex, ey in pair)
                            for pair in ends))
    for p, q in zip(mine, mine[1:]):
        for r, t in zip(theirs, theirs[1:]):
            point = _crossing_point(p, q, r, t)
            if point and away_from_shared(*point):
                return True
    return False


def _routes_cross(one, two, n=48):
    """Whether two sampled routes cross, skipping every segment outside the other's box."""
    box = _extent(two, n)
    if _boxes_apart(_extent(one, n), box):
        return False
    one, two = sample(one, n), sample(two, n)
    for i in range(len(one) - 1):
        (ax, ay), (bx, by) = one[i], one[i + 1]
        if _boxes_apart((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)), box):
            continue
        if any(_segments_cross(one[i], one[i + 1], two[j], two[j + 1]) for j in range(len(two) - 1)):
            return True
    return False


def _route_crossings(route, edge, routed):
    return sum(_routes_cross(route, other.path, n=18)
               for other in routed
               if edge.src not in (other.src, other.dst)
               and edge.dst not in (other.src, other.dst))


def assign_routes(nodes, edges):
    """Choose a short route that avoids shapes and already routed arrows.

    Shape collisions dominate the score. Among equally clear routes, fewer arrow
    crossings win, then the earlier and therefore straighter candidate wins.
    Trying and measuring means the drawing and the geometry check agree about
    where a line goes.
    """
    routed = []
    for e in edges:
        scored = [((_hits(cand, e, nodes), _route_crossings(cand, e, routed), i), cand)
                  for i, cand in enumerate(_candidates(e))]
        _, best = min(scored, key=lambda item: item[0])
        e.path = best
        routed.append(e)


@functools.lru_cache(maxsize=4096)
def sample(r, n=48):
    """Points along the real path, so checks and labels agree with the drawing.

    Cached, and so a tuple nobody can change under the next caller, because layout scores
    every candidate route against the same routed arrows again and again.
    """
    if r[0] == "line":
        (x1, y1), (x2, y2) = r[1], r[2]
        return tuple((x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n) for i in range(n + 1))
    _, p0, c1, c2, p3 = r
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        pts.append((u ** 3 * p0[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * p3[0],
                    u ** 3 * p0[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * p3[1]))
    return tuple(pts)


@functools.lru_cache(maxsize=4096)
def _extent(r, n=48):
    """The min/max box of a sampled route."""
    pts = sample(r, n)
    return (min(x for x, _ in pts), min(y for _, y in pts),
            max(x for x, _ in pts), max(y for _, y in pts))


# A verb or a sequence number this much nearer its own arrow than any other arrow reads as
# belonging to that arrow. Below it the reader has to guess, which is the same fault as an
# unreadable label even though every glyph is perfectly crisp.
OWN_ARROW_MARGIN = 12

# How far the wrong way round it has to be before it is worth reporting. Two arrows leaving
# one actor run side by side near it, so a label there is a few pixels nearer one or the
# other by luck and the reader still traces it from the actor. Past a label's own height the
# thing has stopped being near its arrow at all and is sitting on a different one.
MISREAD_GAP = 20
MISATTRIBUTION_GAP = 60  # how much nearer a stranger must be before the object reads as theirs

# The share of a label's own area that counts as a graze rather than being buried. Used by
# the geometry check to decide what to report, and by placement to decide what to accept.
GRAZE = 0.3


def _near_path(x, y, pts):
    """Closest approach from a point to a sampled path."""
    best = float("inf")
    for px, py in pts:
        d = (px - x) ** 2 + (py - y) ** 2
        if d < best:
            best = d
    return math.sqrt(best)


def _own_arrow_margin(x, y, own, foreign, box=None):
    """How much nearer this spot is to its own arrow than to the nearest other one.

    Negative means a foreign arrow is the closer of the two, which is the case a reader
    misreads outright. A foreign arrow running through the label's box counts as the
    worst case whatever the anchor says, because a long verb is centred on its anchor
    and its far end can sit on the next arrow out of the same actor, where the reader
    cannot tell which of the two arrows it names.
    """
    if box is not None and any(_crosses_box(box, p) for p in foreign):
        return -float("inf")
    mine = _near_path(x, y, own)
    nearest = min((_near_path(x, y, p) for p in foreign), default=float("inf"))
    return nearest - mine


def _crosses_box(box, pts):
    """Whether a sampled path passes through a box, including between two samples."""
    bx, by, bw, bh = box
    right, bottom = bx + bw, by + bh
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        if bx < x1 < right and by < y1 < bottom:
            return True
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        if bx < mx < right and by < my < bottom:
            return True
    return bool(pts) and bx < pts[-1][0] < right and by < pts[-1][1] < bottom


def path_d(r):
    if r[0] == "line":
        return f"M{r[1][0]:.0f} {r[1][1]:.0f} L{r[2][0]:.0f} {r[2][1]:.0f}"
    _, p0, c1, c2, p3 = r
    return (f"M{p0[0]:.0f} {p0[1]:.0f} C{c1[0]:.0f} {c1[1]:.0f} "
            f"{c2[0]:.0f} {c2[1]:.0f} {p3[0]:.0f} {p3[1]:.0f}")


def _verb_box(edge):
    """The box an arrow's verb is drawn in, the same one placement measured."""
    return edge.label_box


def _beside(own, ends, at, box):
    """A verb set beside its own arrow, or None when the arrow runs through it after all.

    The verb is measured from the end of its text nearest the arrow, because that is where
    a reader joins the two. The point on the arrow it was moved off is no part of the text.
    A centred verb may sit against its own source or target, but one set beside the arrow
    runs along it for its whole length, so it has to clear both ends, names included.
    """
    if _crosses_box(box, own) or any(_overlap_area(box, end) for end in ends):
        return None
    return at, box


def _obstacle(node, edge):
    """What a label must dodge: everything about a foreign shape, and the name
    under its own endpoints. Sitting beside your own arrow is fine; sitting on
    top of the actor's name is not."""
    if node is edge.src or node is edge.dst:
        return node.label_box
    return _footprint(node)


def assign_labels(nodes, edges, notes=()):
    """Park each verb and each sequence number where it does not land on anything.

    A label is only measured against shapes it does not belong to. Sitting close
    to your own source or target is what a verb is supposed to do, the arrow is
    short, and refusing that would leave nowhere to put it at all.

    Notes count as obstacles. They are placed first and are the larger shape, so
    the label is the one that moves.
    """
    placed = []
    note_boxes = [n.box for n in notes]
    paths = {id(e): sample(e.path) for e in edges}
    # A wrapped verb is the big one and has the long arrow to sit beside, so it goes last and
    # the short verbs of a fan take their spots first. The sort is stable, so a story with no
    # wrapped verb is placed in the order it always was.
    for e in sorted(edges, key=lambda e: len(e.label_lines) > 1):
        pts = paths[id(e)]
        foreign = [p for o, p in paths.items() if o != id(e)]
        near_own = lambda x, y, box: _own_arrow_margin(x, y, pts, foreign, box)
        others = [_obstacle(n, e) for n in nodes.values()] + note_boxes
        if e.label:
            w, h = e.label_size
            def centred(x, y):
                box = (x - w / 2, y - h - 4, w, h)
                if h > LABEL_BOX_H:
                    # A wrapped verb is wide and tall, so on a sloped arrow its own line runs
                    # through the text. Move it up, or down when the spot is under the arrow,
                    # until the arrow passes clear of it.
                    for lift in range(0, 42, 2):
                        above = (x - w / 2, y - h - 4 - lift, w, h)
                        below = (x - w / 2, y + 4 + lift, w, h)
                        fits = [b for b in (above, below) if not _crosses_box(b, pts)]
                        if fits:
                            # Above wins a tie, and loses to a side with less in the way.
                            box = min(fits, key=lambda b: sum(_overlap_area(b, t) for t in others + placed))
                            break
                    else:
                        box = above
                    # The verb is measured from a point its text covers, so a box moved off
                    # the spot takes the anchor to its nearest edge.
                    y = min(max(y, box[1]), box[1] + box[3])
                return (x, y), box
            ends = [_footprint(e.src), _footprint(e.dst)]
            after = lambda x, y: _beside(pts, ends, (x + LABEL_GAP, y), (x + LABEL_GAP, y - h / 2, w, h))
            before = lambda x, y: _beside(pts, ends, (x - LABEL_GAP, y), (x - LABEL_GAP - w, y - h / 2, w, h))
            def slid(dx):
                # The centred verb moved along the row it sits in, for a fan of arrows so
                # tight that no centred spot is clear but a few pixels over one is. It stays
                # a stone's throw from its own arrow, which the margin test then confirms.
                def rescue(x, y):
                    (_, _), box = centred(x, y)
                    box = (box[0] + dx, box[1], box[2], box[3])
                    if any(_overlap_area(box, end) for end in ends):
                        return None
                    return (x + dx, y), box
                return rescue
            e.label_at, e.label_box = _free_spot(
                pts, (0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74, 0.18, 0.82),
                centred, others + placed, margin=near_own,
                rescues=(after, before) + tuple(slid(dx) for dx in SLIDES))
            placed.append(e.label_box)
        if e.number is not None:
            e.number_at, box = _free_spot(pts, (0.16, 0.23, 0.10, 0.30, 0.37, 0.44,
                                                    0.52, 0.60, 0.68, 0.76),
                                          lambda x, y: ((x, y), (x - BADGE_BOX / 2, y - BADGE_BOX / 2,
                                                                 BADGE_BOX, BADGE_BOX)),
                                          others + placed, offsets=(0, 18, -18, 32, -32),
                                          margin=near_own)
            placed.append(box)


def _spots(pts, fractions, offsets):
    """Positions along the path, and to either side of it."""
    last = len(pts) - 1
    for t in fractions:
        i = int(last * t)
        x, y = pts[i]
        a, b = pts[max(i - 2, 0)], pts[min(i + 2, last)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        span = math.hypot(dx, dy) or 1.0
        px, py = -dy / span, dx / span
        for off in offsets:
            yield x + px * off, y + py * off


def _free_spot(pts, fractions, box_at, taken, offsets=(0, 22, -22, 40, -40, 60, -60, 82, -82),
               margin=None, rescues=()):
    """First clear spot wins, and with a margin test, the first clear and unambiguous one.

    box_at gives the point a label is measured from and the box it takes at a spot. Each of
    rescues does the same for another shape, or gives None where that shape does not fit.
    A rescue is tried only once no spot passes. Short of passing, it wins only where every
    clear spot of the first shape has another arrow running through it, because a crossing
    is a certain misread and a tie is not. A verb is centred on its arrow, and
    its rescues set it beside the arrow, for the long verb on a short arrow whose centred
    box reaches a sibling arrow at every spot. Two arrows drawn along one line tie at every
    spot whichever shape is used, and a rescue that won such a tie would carry the verb off
    its line on a rounding difference.

    Clearing the shapes is not enough on its own. Arrows are not obstacles, because a verb
    belongs beside an arrow, so a spot that dodges every shape can still land against
    somebody else's arrow and read as that arrow's label. When margin is given, a clear
    spot has to be nearer its own arrow than any other before it is taken, and if none of
    them manages that the least ambiguous clear spot wins.

    Without margin this is the old first-clear-spot rule exactly, and with it the answer
    only changes for a label that was ambiguous anyway.
    """
    best, best_cost = None, None
    clear, scored = [], []
    for spot in _spots(pts, fractions, offsets):
        (x, y), box = box_at(*spot)
        cost = sum(_overlap_area(box, b) for b in taken)
        m = margin(x, y, box) if margin else 0.0
        if cost == 0:
            if margin is None or m >= OWN_ARROW_MARGIN:
                return (x, y), box
            clear.append(((x, y), box, m))
        scored.append(((x, y), box, cost, m))
        if best_cost is None or cost < best_cost:
            best, best_cost = ((x, y), box), cost
    rescued = []
    for placed in (rescue(*spot) for rescue in rescues for spot in _spots(pts, fractions, offsets)):
        if placed is None or sum(_overlap_area(placed[1], b) for b in taken) > 0:
            continue
        pos, box = placed
        m = margin(*pos, box) if margin else 0.0
        if margin is None or m >= OWN_ARROW_MARGIN:
            return pos, box
        rescued.append((pos, box, m))
    uncrossed = [c for c in clear if c[2] > -math.inf] or [c for c in rescued if c[2] > -math.inf]
    if uncrossed or clear:
        pos, box, _ = max(uncrossed or clear, key=lambda c: c[2])
        return pos, box
    if margin is not None and scored:
        # Nothing came out clear, so every option is a graze and the old rule spent the
        # whole budget shaving the last few square pixels off one. A graze is not a fault,
        # the geometry check says as much with the same fraction, but a verb parked against
        # somebody else's arrow is, so spend the slack on saying whose verb it is.
        _, box0, _, _ = scored[0]
        room = best_cost + GRAZE * box0[2] * box0[3]
        near = [s for s in scored if s[2] <= room]
        if near:
            pos, box, _, _ = max(near, key=lambda s: s[3])
            return pos, box
    return best


def _overlap_area(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ox = min(ax + aw, bx + bw) - max(ax, bx)
    oy = min(ay + ah, by + bh) - max(ay, by)
    return ox * oy if ox > 0 and oy > 0 else 0.0


def place(nodes, edges, notes, seating=None):
    """Draw the whole thing, in the one order the steps depend on.

    Nodes settle first. Arrows are routed against the settled nodes. Notes come
    next, because keeping one off an arrow needs the arrow to exist already.
    Labels go last, since a label is the easiest thing to move out of the way.

    A seating fixes where the cast sits and stops the search below, which is how
    that search draws a candidate without calling itself.
    """
    layout(nodes, edges, seating)
    assign_routes(nodes, edges)
    _place_notes(nodes, notes, edges)
    assign_labels(nodes, edges, notes)
    if seating is None:
        _keep_the_best_seating(nodes, edges, notes)
        _part_crossings(nodes, edges, notes)


# The widest gap a note may leave to its own shape's box. In the checked-in pictures a note with
# no nearer shape sits within 110 of its own, so 120 leaves those alone and flags one that floats.
NOTE_GAP = 120
# Small steps, so the picture grows only as much as the notes need.
ROOM_STEP = 1.06
ROOM_TRIES = 12


def _gap(a, b):
    """The empty space between two boxes, 0 when they touch or overlap."""
    dx = max(a[0] - (b[0] + b[2]), b[0] - (a[0] + a[2]), 0)
    dy = max(a[1] - (b[1] + b[3]), b[1] - (a[1] + a[3]), 0)
    return math.hypot(dx, dy)


def _shape_extent(node):
    """The icon plus the name printed under it, the two boxes an arrow already steers round."""
    boxes = [node.box, node.text_box]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    return (x0, y0, x1 - x0, y1 - y0)


def _far_notes(nodes, notes):
    """The notes that read as belonging to another shape, or to none.

    A note is far when it leaves more than NOTE_GAP to its own shape, or when some other
    shape is closer to it than its own. Both are gaps between boxes, since centres say
    little about two shapes of different sizes and a wide note.
    """
    far = []
    for n in notes:
        own = _gap(n.box, _shape_extent(n.anchor))
        rest = [_gap(n.box, _shape_extent(o)) for o in nodes.values() if o is not n.anchor]
        if own > NOTE_GAP or any(g < own for g in rest):
            far.append(n)
    return far


def _stranded(nodes, edges, notes):
    """How badly the notes sit, worst fault first: a note over an arrow hides part of a
    sentence, while one astray still has its leader line to say whose it is."""
    return (sum(1 for n in notes if _note_on_edge(n.box, edges)), len(_far_notes(nodes, notes)))


def _redraw_at(nodes, edges, notes, home, f):
    # A pin is the author's choice, so it keeps its place while the rest spreads.
    for n in nodes.values():
        if not n.pinned:
            n.cx, n.cy = _snap(home[n.key][0] * f), _snap(home[n.key][1] * f)
    assign_routes(nodes, edges)
    _place_notes(nodes, notes, edges)
    assign_labels(nodes, edges, notes)


def _shape_collisions(nodes):
    """How many pairs of shapes overlap, an icon and its name counted as one. Notes are left out,
    since the spread is judged on them."""
    shapes = list(nodes.values())
    return sum(1 for i, one in enumerate(shapes)
               for two in shapes[i + 1:] if _overlap(_shape_extent(one), _shape_extent(two), pad=0))


def _width(nodes, notes):
    min_x, _, max_x, _ = canvas_box(nodes, notes)
    return max_x - min_x


def _make_room_for_notes(nodes, edges, notes):
    """Spread the picture until every note fits beside its own shape and off the arrows.

    In a crowded picture the note search can find no spot of a note's own, and then the
    note lands nearer another shape or on an arrow. Scaling every position about the centre
    opens the gaps instead. The first scale with no stranded note wins, and when none gets
    there the smallest scale with the fewest notes on arrows, then the fewest astray, is
    kept. Only the shapes that are not pinned scale, so a scale that drops one on a pinned
    shape is skipped, and so is one that makes the picture too wide to read. A note still
    astray at the end is left for check_geometry to warn about.
    """
    faults = _stranded(nodes, edges, notes) if notes else (0, 0)
    if faults == (0, 0):
        return
    home = {n.key: (n.cx, n.cy) for n in nodes.values()}
    best = (faults, 1.0)
    collisions = _shape_collisions(nodes)
    # A spread that makes the names unreadable trades one fault for a worse one, so it stops
    # where check_reading would start to complain, or where the picture already was.
    widest = max(COLUMN * NAME_PT / LEGIBLE, _width(nodes, notes))
    for i in range(1, ROOM_TRIES + 1):
        f = ROOM_STEP ** i
        _redraw_at(nodes, edges, notes, home, f)
        if _shape_collisions(nodes) > collisions or _width(nodes, notes) > widest:
            continue
        faults = _stranded(nodes, edges, notes)
        if faults < best[0]:
            best = (faults, f)
        if faults == (0, 0):
            return
    _redraw_at(nodes, edges, notes, home, best[1])


def _seatings(nodes, edges):
    """The seating the ring gave, and the alternatives that travel least, best first.

    The opener keeps the first seat, because that is what opens the story on the left. A tilted
    ring of five or more puts that seat up and to the left of another one, and then the opener
    is also tried in the leftmost seat, with the best few of each kept, so one seat's
    alternatives cannot crowd the other's out of the trials.
    Ranking is cheap and ranks travel well, but it cannot see whether a seating drops one
    shape on another, so the caller draws these for real before believing any of them.
    """
    hero, others, _ = _cast(nodes, edges)
    today = [a.key for a in others]
    # Ranking is cheap for one seating and factorial in how many there are. Eleven actors is
    # twenty seconds, and the skill tells an author to split long before a cast gets there.
    if not 2 <= len(others) <= SEATING_LIMIT:
        return today, []

    # The seats themselves, in ring order, which is the order layout just sat them in.
    places = [(a.cx, a.cy) for a in others]
    numbered = [e for e in edges if e.number is not None]
    opener = min(numbered, key=lambda e: e.number).src if numbered else hero
    pinned = today.index(opener.key) if opener.key in today else None
    leftmost = min(range(len(places)), key=lambda i: places[i])
    steps = _steps(edges)

    ranked = []
    for first in sorted({0, leftmost} if pinned is not None else {0}):
        group = []
        for perm in itertools.permutations(range(len(others))):
            if pinned is not None and perm[pinned] != first:
                continue
            seat = {today[i]: places[perm[i]] for i in range(len(others))}
            seat[hero.key] = (0.0, 0.0)
            group.append((_eye_travel(steps, seat),
                          [today[j] for j in sorted(range(len(others)), key=lambda j: perm[j])]))
        group.sort(key=lambda r: r[0])
        ranked += group[:TRIALS]
    return today, ranked


def _crossings(edges):
    """How many pairs of activity arrows cross.

    check_geometry only reports a crossing when a shape carries a manual pin, so an
    automatic layout is never checked against it. The layout searches have to count them
    themselves, because moving a shape is the surest way to introduce one.
    """
    drawn = [e for e in edges if not e.structural]
    return sum(1 for i, one in enumerate(drawn)
               for two in drawn[i + 1:] if _paths_cross(one, two))


def _cost(nodes, edges):
    """How badly a drawn layout reads, lower is better, compared as a tuple.

    Faults first, and an opener with another actor further left is one of them, because a reader
    who cannot find sentence one reads the rest out of order. Between equal counts the layout
    that opens on the left wins. Then the ink spent on arrows, because a layout that sends one
    arrow round the whole board is worse than one that keeps every arrow near its two ends.
    """
    hero, others, _ = _cast(nodes, edges)
    numbered = [e for e in edges if e.number is not None]
    opener = min(numbered, key=lambda e: e.number).src if numbered else hero
    layout_only = check_geometry(nodes, edges, [], "", quiet=True)
    hidden_start = int(opener is not hero and any(a.cx < opener.cx for a in others))
    run = sum(math.hypot(b[0] - a[0], b[1] - a[1])
              for e in edges for a, b in zip(sample(e.path), sample(e.path)[1:]))
    return (len(layout_only) + _crossings(edges) + hidden_start, hidden_start, round(run),
            _eye_travel(_steps(edges), {n.key: (n.cx, n.cy) for n in nodes.values()}))


# Routed moves per round and kind, shortest first, so a long story cannot run the search away
MOVE_TRIALS = 20
NUDGE_STEP, NUDGE_REACH = 60, 4     # grid a lone work object slides on, and how many steps out


def _on_crossing_arrows(edges):
    drawn = [e for e in edges if not e.structural]
    return {n.key for i, one in enumerate(drawn) for two in drawn[i + 1:]
            if _paths_cross(one, two) for e in (one, two) for n in (e.src, e.dst)}


def _swaps(nodes, edges):
    """Ways for two work objects to change places and part crossing arrows, nearest pair first.

    One of the two is on an arrow that crosses. A pinned object stays where the author put it,
    and both sit in the same frame, or the swap would change who belongs where.
    """
    crossing = _on_crossing_arrows(edges)
    movable = [n for n in nodes.values() if n.kind == "wo" and not n.pinned]
    pairs = [(a, b) for a, b in itertools.combinations(movable, 2)
             if a.frame == b.frame and (a.key in crossing or b.key in crossing)]
    pairs.sort(key=lambda p: math.hypot(p[0].cx - p[1].cx, p[0].cy - p[1].cy))
    return [{a.key: (b.cx, b.cy), b.key: (a.cx, a.cy)} for a, b in pairs]


def _nudges(nodes, edges):
    """Ways to slide one work object on a crossing arrow to free ground, shortest first.

    Pinned and framed objects stay, and none slides into a frame.
    """
    crossing = _on_crossing_arrows(edges)
    walls = [frame_rect(m, name=m[0].frame_name) for m in _frames(nodes).values()]
    steps = range(-NUDGE_REACH, NUDGE_REACH + 1)
    offsets = sorted(((i * NUDGE_STEP, j * NUDGE_STEP) for i in steps for j in steps if i or j),
                     key=lambda o: math.hypot(*o))
    movable = [n for n in nodes.values()
               if n.key in crossing and n.kind == "wo" and not n.pinned and n.frame is None]
    return [{n.key: (n.cx + dx, n.cy + dy)} for dx, dy in offsets for n in movable
            if _free_at(n, dx, dy, nodes, walls)]


def _chord_crossings(edges):
    """Crossings if every arrow ran straight, a cheap stand-in for routing them."""
    drawn = [((e.src.cx, e.src.cy), (e.dst.cx, e.dst.cy), {e.src.key, e.dst.key})
             for e in edges if not e.structural]
    return sum(1 for i, (a, b, ends) in enumerate(drawn) for c, d, other in drawn[i + 1:]
               if not ends & other and _segments_cross(a, b, c, d))


def _move_one_crossing_away(nodes, edges):
    """Make the first swap, or failing that the first nudge, that leaves fewer crossings and a
    lower cost, and say whether one did.

    The arrows must be routed for the positions given, and a failed search leaves them stale.
    """
    crossings = _crossings(edges)
    if not crossings:
        return False
    best, chords = _cost(nodes, edges), _chord_crossings(edges)
    home = _positions(nodes)
    # Routing is slow on a long story, so a move pays for it only when its straight lines look
    # no worse for a swap, and better for a nudge, of which there are many more
    for moves, most_chords in ((_swaps(nodes, edges), chords), (_nudges(nodes, edges), chords - 1)):
        trials = MOVE_TRIALS
        for move in moves:
            _restore(nodes, move)
            if _chord_crossings(edges) <= most_chords:
                assign_routes(nodes, edges)
                # Labels and the geometry check are slower still, so only a move that parts arrows pays
                if _crossings(edges) < crossings:
                    assign_labels(nodes, edges)
                    if _cost(nodes, edges) < best:
                        return True
                trials -= 1
            _restore(nodes, home)
            if not trials:
                break
        # The last rejected trial left its routes behind, and both lists are judged against these
        assign_routes(nodes, edges)
    return False


def _move_out_of_crossings(nodes, edges):
    """Move work objects while that removes a crossing, and say whether any moved.

    Seating only moves actors, and a small cast can have one seating while its objects still have
    room to move.
    """
    moved = False
    while _move_one_crossing_away(nodes, edges):
        moved = True
    # A rejected trial leaves its routes behind
    assign_routes(nodes, edges)
    assign_labels(nodes, edges)
    return moved


def _part_crossings(nodes, edges, notes):
    """Move work objects out of crossings, then place the notes again and spread for them.

    The moves are judged without notes, so if a note ends on an arrow the unmoved picture is
    drawn too, and the moves are dropped when it has fewer notes on arrows.
    """
    if not _crossings(edges):
        _make_room_for_notes(nodes, edges, notes)
        return
    unmoved = _positions(nodes)

    def finish():
        assign_routes(nodes, edges)
        _place_notes(nodes, notes, edges)
        assign_labels(nodes, edges, notes)
        _make_room_for_notes(nodes, edges, notes)

    moved = _move_out_of_crossings(nodes, edges)
    parted = _positions(nodes)
    finish()
    covered = _stranded(nodes, edges, notes)[0]
    if moved and covered:
        _restore(nodes, unmoved)
        finish()
        if _stranded(nodes, edges, notes)[0] >= covered:
            _restore(nodes, parted)
            finish()


def _keep_the_best_seating(nodes, edges, notes):
    """Draw the seatings that read better and keep the best of them.

    A candidate is judged on how badly it draws first and how far the eye travels second,
    because a crossing costs a reader more than a long hop does. Only a drawn candidate can
    say either, since ranking sees positions and not what they collide with.

    Candidates are drawn without their annotations, which decides nothing about where the
    cast sits and is the one step whose cost runs away, at 75 seconds against 0.3 for the
    same story. Only the winner is drawn in full.
    """
    today, ranked = _seatings(nodes, edges)
    if not ranked:
        return

    def draw_without_notes(seating):
        layout(nodes, edges, seating)
        assign_routes(nodes, edges)
        assign_labels(nodes, edges)

    best, winner = _cost(nodes, edges), today
    for _, seating in ranked:
        if seating == today:
            continue
        draw_without_notes(seating)
        here = _cost(nodes, edges)
        if here < best:
            best, winner = here, seating

    if winner == today:
        # The annotations never moved, because no candidate was drawn with them, so putting
        # the cast back is the whole of the restoration.
        draw_without_notes(today)
    else:
        place(nodes, edges, notes, seating=winner)


def _steps(edges):
    """Each numbered sentence as the actor it leaves and the actor it reaches.

    Only the arrow out of the actor carries the number, so that arrow names the
    sentence and the work object's own spoke names the far end.
    """
    out = []
    for i, e in enumerate(edges):
        if e.number is None:
            continue
        # A sentence with no work object runs straight to its second actor, so the arrow's
        # own destination is the far end and the spoke has nothing to say about it.
        far = (e.dst.key if e.dst.kind == "actor"
               else next((k for k in (e.dst.spoke or ()) if k != e.src.key), None))
        out.append((e.number, i, e.src.key, far))
    return [(src, far) for _, _, src, far in sorted(out)]


def _eye_travel(steps, seat):
    """How far the eye covers in total between consecutive sentences.

    A sentence is read from its number to the work object, so the hop that matters runs
    from one sentence's object to the next sentence's number. A sentence whose actors are
    the same shape has no hop of its own and only contributes where the next one starts.
    """
    marks = []
    for src, far in steps:
        sx, sy = seat[src]
        fx, fy = seat[far] if far in seat else (sx, sy - SOLO_REACH)
        mid = ((sx + fx) / 2, (sy + fy) / 2)
        marks.append(((sx + BADGE_ALONG * (mid[0] - sx), sy + BADGE_ALONG * (mid[1] - sy)), mid))
    hops = sum(math.hypot(b[0][0] - a[1][0], b[0][1] - a[1][1])
               for a, b in zip(marks, marks[1:]))
    # Actors a sentence connects should sit near each other, or its arrow crosses the board.
    spans = sum(math.hypot(seat[src][0] - seat[far][0], seat[src][1] - seat[far][1])
                for src, far in steps if far in seat)
    return hops + spans


def check_geometry(nodes, edges, notes, title, quiet=False):
    """Report layout faults on stderr so an agent with no eyes can still see them.

    The seating search counts faults on candidates nobody will see, so it asks quietly.
    """
    warnings = []
    boxes = [(n.name, n.box) for n in list(nodes.values()) + notes]
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if _overlap(boxes[i][1], boxes[j][1], pad=0):
                warnings.append(f"shapes overlap: {boxes[i][0]!r} and {boxes[j][0]!r}")

    for n in nodes.values():
        for other in nodes.values():
            if other is not n and _overlap(n.label_box, other.box, pad=0):
                warnings.append(f"label {n.name!r} sits on shape {other.name!r}")

    for note in notes:
        for n in nodes.values():
            if _overlap(note.box, n.text_box, pad=0):
                warnings.append(f"{note.name} covers the label {n.name!r}")

    # A verb or a number that ended up nearer somebody else's arrow than its own. Placement
    # tries to avoid this and cannot always, and the reader has no way to recover the
    # answer, so it is worth saying out loud even though every glyph is legible.
    paths = {id(e): sample(e.path) for e in edges}
    for e in edges:
        mine = paths[id(e)]
        rivals = [(o, paths[id(o)]) for o in edges if o is not e]
        for what, at in ((f"verb {e.label!r}", e.label_at if e.label else None),
                         (f"number {e.number}", e.number_at if e.number is not None else None)):
            if at is None:
                continue
            box = (_verb_box(e) if what.startswith("verb") else
                   (at[0] - BADGE_BOX / 2, at[1] - BADGE_BOX / 2, BADGE_BOX, BADGE_BOX))
            through = [o for o, p in rivals if _crosses_box(box, p)]
            if through:
                o = through[0]
                warnings.append(
                    f"{what} on {e.src.name!r} -> {e.dst.name!r} is crossed by the arrow "
                    f"{o.src.name!r} -> {o.dst.name!r}")
                continue
            near = _near_path(at[0], at[1], mine)
            closer = [(o, d) for o, d in ((o, _near_path(at[0], at[1], p)) for o, p in rivals)
                      if near - d > MISREAD_GAP]
            if closer:
                o, _ = min(closer, key=lambda c: c[1])
                warnings.append(
                    f"{what} on {e.src.name!r} -> {e.dst.name!r} sits nearer the arrow "
                    f"{o.src.name!r} -> {o.dst.name!r}")

    # A reader attributes a work object to whoever it sits nearest. Placement slides an
    # object clear of an actor it has no sentence with, and says so when it could not get
    # far enough, because nothing in the picture then tells the reader whose work it is.
    own = _owners(edges)
    actors = [n for n in nodes.values() if n.kind == "actor"]
    for n in nodes.values():
        mine = own.get(id(n))
        if n.kind == "actor" or not mine:
            continue
        def away(a):
            return math.hypot(n.cx - a.cx, n.cy - a.cy)
        stranger = min((a for a in actors if a not in mine), key=away, default=None)
        if stranger is not None and min(away(a) for a in mine) - away(stranger) > MISATTRIBUTION_GAP:
            warnings.append(
                f"work object {n.name!r} sits nearer {stranger.name!r}, which is not in its sentence")

    labels = []
    for e in edges:
        if e.label:
            box = _verb_box(e)
            w = box[2]
            blockers = labels + [_obstacle(n, e) for n in nodes.values()] + [n.box for n in notes]
            # A graze is not a fault; report a label only when it is properly buried.
            buried = sum(_overlap_area(box, b) for b in blockers) > GRAZE * w * box[3]
            if buried:
                warnings.append(f"label {e.label!r} on {e.src.name!r} -> {e.dst.name!r} has nowhere clear to sit")
            labels.append(box)

    for e in edges:
        pts = sample(e.path)
        for n in nodes.values():
            for k, (bx, by, bw, bh) in enumerate(_solid_boxes(n, e)):
                if any(bx < x < bx + bw and by < y < by + bh for x, y in pts):
                    what = "label" if (k or n is e.src or n is e.dst) else "shape"
                    warnings.append(
                        f"arrow {e.src.name!r} -> {e.dst.name!r} crosses {what} {n.name!r}")
                    break
        straight = math.hypot(*(a - b for a, b in zip((e.src.cx, e.src.cy), (e.dst.cx, e.dst.cy))))
        run = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
        if run - straight > DETOUR_SLACK and run > DETOUR_RATIO * straight:
            warnings.append(
                f"arrow {e.src.name!r} -> {e.dst.name!r} takes a detour, "
                f"{run:.0f}px for nodes {straight:.0f}px apart")

    for i, one in enumerate(edges):
        for two in edges[i + 1:]:
            endpoints_are_pinned = any(n.pinned for n in (one.src, one.dst, two.src, two.dst))
            if endpoints_are_pinned and _paths_cross(one, two):
                warnings.append(
                    f"pinned layout makes arrow {one.src.name!r} -> {one.dst.name!r} cross arrow "
                    f"{two.src.name!r} -> {two.dst.name!r}")

    for note in notes:
        others = [n for n in notes if n is not note]
        route = note.leader or [(note.anchor.cx, note.anchor.cy), (note.cx, note.cy)]
        # A work object inside the ring of actors cannot always be reached without
        # crossing a spoke, so only report a crossing that had an alternative.
        if not note.leader_forced and _leader_blocked(route, note.anchor, nodes.values(), others, edges):
            warnings.append(f"{note.name} has a leader line crossing a shape or an arrow")
        if _note_on_edge(note.box, edges):
            warnings.append(f"{note.name} overlaps an arrow")

    # The spread stops at the reading width, so a note it could not bring home is left where it is
    # and said out loud, since a reader takes it for a note on whatever sits nearest.
    for note in _far_notes(nodes, notes):
        nearest = min(nodes.values(), key=lambda o: _gap(note.box, _shape_extent(o)))
        if nearest is note.anchor:
            warnings.append(f"{note.name} sits too far from {note.anchor.name!r} to read as its note")
        else:
            warnings.append(f"{note.name} sits nearer {nearest.name!r} than {note.anchor.name!r}")

    return warnings if quiet else _report(title, "layout", warnings)


_REPORTED = []


def _report(title, prefix, warnings):
    """Print each distinct warning once under its prefix and return them in order."""
    warnings = list(dict.fromkeys(warnings))
    for w in warnings:
        print(f"{title}: {prefix}: {w}", file=sys.stderr)
        _REPORTED.append(w)
    return warnings


def canvas_box(nodes, notes):
    """The drawn extent plus its margin, which is the picture's own size.

    The reading check and the renderer both need it, and a picture whose reported
    width is not the width it renders at would be worse than no check at all.
    """
    boxes = [b for n in nodes.values() for b in (n.box, n.label_box)]
    boxes += [n.box for n in notes]
    boxes += [frame_rect(members, [n for n in notes if n.anchor in members], members[0].frame_name)
              for members in _frames(nodes).values()]
    boxes = boxes or [(0.0, 0.0, float(SHAPE), float(SHAPE))]
    return (min(b[0] for b in boxes) - CANVAS_PAD, min(b[1] for b in boxes) - CANVAS_PAD,
            max(b[0] + b[2] for b in boxes) + CANVAS_PAD, max(b[1] + b[3] for b in boxes) + CANVAS_PAD)


def check_reading(nodes, notes, title):
    """Report a picture too wide to read where it lands.

    A markdown image is force-fit to the column it sits in, so width is what decides
    whether the names survive the trip. Nothing else measures that.

    There is no companion check on how far the eye jumps between sentences. Seating the
    cast already minimises that, so whatever is left is the best the ring allows and
    naming it would only report something nobody can act on.
    """
    warnings = []
    min_x, _, max_x, _ = canvas_box(nodes, notes)
    width = max_x - min_x
    if width > COLUMN * NAME_PT / LEGIBLE:
        bare = canvas_box(nodes, [])
        from_notes = width - (bare[2] - bare[0])
        # Naming the widest part rather than advising a split, because the advice that
        # helps depends on which one it is and a split does nothing to a wall of notes.
        many = len(notes) != 1
        blame = (f"{len(notes)} annotation{'s' if many else ''} add{'' if many else 's'} "
                 f"{from_notes:.0f}px of it" if from_notes > width / 5
                 else f"the cast and its work objects set that on their own")
        warnings.append(f"the picture is {width:.0f}px wide, so its names render at "
                        f"{NAME_PT * COLUMN / width:.1f}px in a {COLUMN:.0f}px column, and "
                        f"{blame}, so the file beside the picture is the copy anyone studies")

    return _report(title, "reading", warnings)


def check_names(nodes, title):
    """Report a name the picture cannot show in full, or one that two shapes answer to.

    A name sits under its icon in two lines and anything past that is replaced by an
    ellipsis, so a word can leave the picture while the render still succeeds. Annotations
    and group names are wrapped without a limit and never reach this.

    A cut name hides from both channels. Stderr said nothing, and a trailing ellipsis at
    thumbnail size reads as part of the name rather than as a cut.
    """
    warnings = []
    actor_names = {n.name for n in nodes.values() if n.kind == "actor"}
    for node in nodes.values():
        # A name is not an address, and a domain may use one noun for a role and a thing,
        # so this is said rather than refused the way a shared icon is.
        if node.kind != "actor" and node.name in actor_names:
            warnings.append(f"work object {node.name!r} carries an actor's name, so two "
                            f"shapes in the picture answer to it")
        drawn = wrap(node.name)
        # Against the unlimited wrap rather than a trailing ellipsis, so a name the
        # author wrote with one of their own is not reported as cut.
        if drawn == wrap(node.name, lines=None):
            continue
        kind = "work object" if node.kind == "wo" else "actor"
        warnings.append(f"{kind} {node.name!r} is drawn as {' '.join(drawn)!r}, so the rest of the name is lost")

    return _report(title, "name", warnings)


# Wording that says one story is holding two paths, which is the thing to report.
BRANCH_WORDS = ("otherwise", "or else", "any other", "depending on", "depends on which")
# Wording that reads as a condition and carries an ordinary sentence just as often, so
# it counts only next to the structure below. "alternative" sits here because a
# description naming one is usually a story that was already split off correctly, as
# "the settled two-step alternative when an administrator ..." is.
CONDITION_WORDS = ("branch", "alternative", "alternatively", "either",
                   "if", "when", "unless", "unchanged")
# Both arms of a fork named in one breath, which bare "either" is not. Kept to one
# sentence by [^.] so it cannot pair a word here with a word two sentences away, and
# "whether or not" is left out on purpose, since it means the step happens regardless.
BRANCH_PHRASES = ((r"\beither\b[^.]{0,80}\bor\b", "either ... or"),)


def _reads_as_branch(text, words, phrases=()):
    """The first of `phrases` or `words` in `text`, on word boundaries so 'neither' is
    not 'either'. A note that is not text carries no wording and rendered before this
    check existed, so it is passed over rather than raising."""
    if not isinstance(text, str):
        return None
    for pattern, label in phrases:
        if re.search(pattern, text, re.IGNORECASE):
            return label
    found = re.search(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b",
                      text, re.IGNORECASE)
    return found.group(0).lower() if found else None


def _rival_sentences(sentences):
    """Pairs where one actor works twice on a same-named object under a different verb.

    Ordinary in a linear story, where an actor opens a case and closes it later, so this
    is never a fault by itself. It is what tells a branch apart from a story that merely
    mentions a condition.
    """
    by_object = {}
    for i, s in enumerate(sentences):
        obj = s.get("object")
        if obj is not None:
            by_object.setdefault((s["from"], obj["name"]), []).append(i)
    pairs = []
    for (actor, name), group in by_object.items():
        for x, one in enumerate(group):
            for two in group[x + 1:]:
                if sentences[one].get("verb") != sentences[two].get("verb"):
                    pairs.append((one, two, actor, name))
    return sorted(pairs)


def check_branching(spec, title):
    """Report a story that numbers two alternatives into one path.

    The notation has no conditional, so branches written as one sequence make the picture
    contradict itself, and a caption cannot undo what the numbers say. The failure this
    comes from declared no notice period in sentence 4 and booked a notice period expiry
    in sentence 7, which a reader caught on sight.

    Wording is the signal that holds. Three of the six examples pair an actor with a
    same-named object under two verbs and every one of them is a plain sequence, so
    structure earns a warning only alongside a word, and the weaker words only there.
    """
    warnings = []
    sentences = spec.get("sentences") or []
    numbers = [s.get("n", i) for i, s in enumerate(sentences, 1)]
    description = spec.get("description") or ""

    both = BRANCH_WORDS + CONDITION_WORDS
    for one, two, actor, name in _rival_sentences(sentences):
        # One number across both sentences is the spec's way of saying they happen at
        # once, so the author has already ruled out one or the other.
        if numbers[one] == numbers[two]:
            continue
        word = (_reads_as_branch(description, both, BRANCH_PHRASES)
                or _reads_as_branch(sentences[one].get("note"), both, BRANCH_PHRASES)
                or _reads_as_branch(sentences[two].get("note"), both, BRANCH_PHRASES))
        if word:
            warnings.append(
                f"sentences {numbers[one]} and {numbers[two]} look like alternative branches "
                f"rather than a sequence, both have {actor!r} acting on {name!r} and {word!r} "
                f"reads as a branch, the notation has no conditional so draw one story per branch")

    if not warnings:
        sites = [("the description", description)]
        sites += [(f"the note on sentence {numbers[i]}", s.get("note"))
                  for i, s in enumerate(sentences)]
        for where, text in sites:
            word = _reads_as_branch(text, BRANCH_WORDS, BRANCH_PHRASES)
            if word:
                warnings.append(
                    f"{where} says {word!r}, which reads as a branch, the notation has no "
                    f"conditional so draw one story per branch")

    return _report(title, "branch", warnings)


# Actors drawn as people, who can act without anything handed to them. The rest of
# icons.json's defaultActors, System, needs a trigger.
SELF_STARTING_ICONS = ("Person", "Group")


def check_gaps(spec, title):
    """Report an actor that starts working without anything handed to it.

    The story this comes from had a notification job and an expiry deleter numbered into
    one sequence, and the deleter first acted at sentence 4 with nothing arriving at it.
    It really ran days later, triggered by an event the story never drew.

    A person may step in on their own initiative, as the fleet manager in
    `Onboard a fleet customer` does, so only actors that need a trigger are reported.
    """
    warnings = []
    self_starting = {a["name"] for a in spec.get("actors") or [] if a.get("icon") in SELF_STARTING_ICONS}
    sentences = spec.get("sentences") or []
    numbered = sorted(((s.get("n", i), s) for i, s in enumerate(sentences, 1)), key=lambda pair: pair[0])
    if not numbered:
        return warnings
    opening = numbered[0][0]
    started, handed_to = set(), set()
    # One number is one moment, so a hand-over shares no number with the step it enables.
    for n, group in itertools.groupby(numbered, key=lambda pair: pair[0]):
        group = [s for _, s in group]
        for s in group:
            actor = s["from"]
            if actor in started:
                continue
            started.add(actor)
            if n != opening and actor not in self_starting and actor not in handed_to:
                warnings.append(
                    f"{actor!r} first acts in sentence {n} and no earlier sentence hands it "
                    f"anything, so the story is missing the sentence that hands it the work, "
                    f"or it is two stories")
        handed_to.update(s["to"] for s in group if s.get("to"))

    return _report(title, "gap", warnings)


# Stems of a verb that reaches somebody, so a sentence with one needs a `to`. A guess
# from English prefixes, which "asks for a refund" or "offers a discount" can trip.
COMMUNICATION_STEMS = ("notif", "send", "sent", "tell", "told", "inform", "e-mail", "email",
                       "ask", "offer", "invit", "remind")
COMMUNICATION_VERB = re.compile(r"\b(" + "|".join(map(re.escape, COMMUNICATION_STEMS)) + r")",
                                re.IGNORECASE)


def check_verbs(spec, title):
    """Report a verb holding two activities, or one that reaches nobody.

    `and` in a work object's name is the SKILL.md tell for two objects, and a comma or an
    `and` in a verb is the same tell for two activities. A verb that notifies with no `to`
    usually means the actor it reaches was never modelled.
    """
    warnings = []
    sentences = spec.get("sentences") or []
    for i, s in enumerate(sentences, 1):
        n, verb = s.get("n", i), s.get("verb") or ""
        if "," in verb or re.search(r"\band\b", verb, re.IGNORECASE):
            warnings.append(
                f"sentence {n} has the verb {verb!r}, which reads as two activities, so write "
                f"two sentences, sharing a number only when neither waits for the other")
        if s.get("to") is None and COMMUNICATION_VERB.search(verb):
            warnings.append(
                f"sentence {n} has the verb {verb!r} and no 'to', so the actor it reaches is "
                f"missing from the story")

    return _report(title, "verb", warnings)


def check_icons(spec, actor_icons, title):
    """Report a work object drawn with an icon Egon gives actors by default.

    The icon is all that tells a reader which kind a shape is, so a `Person` on a driver
    account reads as a driver. Said rather than refused, because notation.md calls the
    icon split a habit rather than a law. An icon one of this story's actors uses is
    refused at load instead.
    """
    warnings = []
    for i, s in enumerate(spec.get("sentences") or [], 1):
        for obj in [s.get("object")] + [h.get("object") for h in s.get("chain") or []]:
            if obj is not None and obj.get("icon") in actor_icons:
                warnings.append(
                    f"work object {obj['name']!r} in sentence {s.get('n', i)} is drawn as "
                    f"{obj['icon']!r}, an actor icon, so it reads as an actor, pick a work-object icon")

    return _report(title, "icon", warnings)


# --------------------------------------------------------------------------- .egn


def _type_of(node):
    return ("domainStory:actor" if node.kind == "actor" else "domainStory:workObject") + node.icon


def shape_box(node):
    return {"x": int(node.cx - HALF), "y": int(node.cy - HALF)}


def group_box(members, notes=(), name=""):
    """A frame drawn round its members and their notes, with room above for its name."""
    x, y, w, h = frame_rect(members, [n for n in notes if n.anchor in members], name)
    return {"x": int(x), "y": int(y), "width": int(w), "height": int(h)}


def note_box(note):
    return {"x": int(note.cx - NOTE_W / 2), "y": int(note.cy - note.height / 2),
            "width": NOTE_W, "height": note.height}


def activity_waypoints(e):
    (x1, y1), (x2, y2) = endpoints(e)
    return [{"original": {"x": int(e.src.cx), "y": int(e.src.cy)}, "x": int(x1), "y": int(y1)},
            {"original": {"x": int(e.dst.cx), "y": int(e.dst.cy)}, "x": int(x2), "y": int(y2)}]


def note_waypoints(note):
    a = note.anchor
    points = [{"x": int(x), "y": int(y)} for x, y in note_line(note)]
    # Egon crops a line to the shapes it joins and keeps the centres it was aimed at,
    # as the activities do
    points[0] = {"original": {"x": int(a.cx), "y": int(a.cy)}, **points[0]}
    points[-1] = {"original": {"x": int(note.cx), "y": int(note.cy)}, **points[-1]}
    return points


def build_egn(spec, nodes, edges, notes, groups, icons):
    """Emit the Egon v3 element list plus the icon-set block it needs to stand alone."""
    els = []
    counter = [0]

    def next_id(prefix):
        counter[0] += 1
        return f"{prefix}_{counter[0]:04d}"

    for node in nodes.values():
        node.eid = next_id("shape")
        el = {"type": _type_of(node), "name": node.name, "id": node.eid,
              **shape_box(node)}
        if node.changed:
            el["pickedColor"] = ACCENT_EGN
        els.append(el)
    for name, members in groups:
        if not members:
            continue
        els.append({"type": "domainStory:group", "name": name, "id": next_id("shape"),
                    "pickedColor": "black", **group_box(members, notes, name)})
    for note in notes:
        note.eid = next_id("shape")
        els.append({"type": "domainStory:textAnnotation", "name": "", "id": note.eid,
                    **{k: v for k, v in note_box(note).items() if k in ("x", "y")},
                    "text": note.text, "number": note.height, "width": NOTE_W,
                    "height": note.height})

    for e in edges:
        el = {"type": "domainStory:activity", "name": e.label, "id": next_id("connection"),
              "pickedColor": ACCENT_EGN if e.changed else "black",
              "waypoints": activity_waypoints(e),
              "source": e.src.eid, "target": e.dst.eid,
              "multipleNumberAllowed": False}
        if e.number is not None:
            el["number"] = e.number
        els.append(el)

    for note in notes:
        els.append({"type": "domainStory:connection", "name": "", "id": next_id("connection"),
                    "waypoints": note_waypoints(note), "source": note.anchor.eid, "target": note.eid})

    els.append({"info": description_of(spec)})
    els.append({"version": EGN_VERSION})

    actors, work_objects = {}, {}
    lib = icons["icons"]
    for name in icons["defaultActors"]:
        actors[name] = lib[name]
    for name in icons["defaultWorkObjects"]:
        work_objects[name] = lib[name]
    for node in nodes.values():
        (actors if node.kind == "actor" else work_objects)[node.icon] = lib[node.icon]
    return {"domain": {"name": "default", "actors": actors, "workObjects": work_objects},
            "dst": els}


def description_of(spec):
    scope = spec.get("scope") or {}
    parts = [scope.get("time"), scope.get("granularity"), scope.get("purity")]
    line = " · ".join(p for p in parts if p)
    body = spec.get("description") or ""
    return f"{line}\n{body}".strip() if line else body


def subtitle_of(spec):
    """What goes under the title in the picture.

    The scope stays out of it. AS-IS, coarse-grained and digitalized are the
    method's words for the modeller, and a reader of the picture cannot decode
    them. They still travel in the Egon description, which is where a modeller
    reading the model will look for them.
    """
    return spec.get("description") or ""


# --------------------------------------------------------------------------- svg


INK = "#1b1b1b"
MUTED = "#6b6b6b"
PAPER = "#ffffff"
ACCENT = "#c8341b"          # marks the sentences a change touched
NOTE = "#fffbe6"            # the note's paper
ICON_BOX = 58
_SVG_INNER = re.compile(r"<svg[^>]*>(.*)</svg>", re.S)
_VIEWBOX = re.compile(r'viewBox="([\d.\s-]+)"')


def esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def wrap(name, width=17, lines=2):
    words, out, cur = str(name).split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if len(trial) > width and cur:
            out.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        out.append(cur)
    if lines is not None and len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][:width - 1] + "…"
    return out


def _camel_pieces(word, width):
    """A word wider than width, cut at its camel-case boundaries into runs that each fit.
    A run still wider than width, or a word with no boundary, is cut at width."""
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+|.", word)
    out, cur = [], ""
    for part in parts:
        while len(part) > width:
            if cur:
                out.append(cur)
                cur = ""
            out.append(part[:width])
            part = part[width:]
        if len(cur) + len(part) > width:
            out.append(cur)
            cur = part
        else:
            cur += part
    if cur:
        out.append(cur)
    return out


def wrap_note(text, width):
    """Every line of a note, none wider than width. A word that cannot fit a line breaks at
    a camel-case boundary, so an identifier stays inside the box instead of running out."""
    lines, cur = [], ""
    for word in str(text).split():
        if len(word) > width:
            pieces = _camel_pieces(word, width)
            if cur:
                lines.append(cur)
            lines.extend(pieces[:-1])
            cur = pieces[-1]
            continue
        trial = f"{cur} {word}".strip()
        if len(trial) > width and cur:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def icon_markup(icon_svg, cx, cy, colour=None, paint=None):
    inner = _SVG_INNER.search(icon_svg)
    if not inner:
        return ""
    vb = _VIEWBOX.search(icon_svg)
    vw, vh = (float(v) for v in vb.group(1).split()[2:4]) if vb else (24.0, 26.0)
    scale = ICON_BOX / max(vw, vh)
    tx = cx - vw * scale / 2
    ty = cy - vh * scale / 2
    return (f'<g transform="translate({tx:.1f},{ty:.1f}) scale({scale:.3f})" '
            f'{(paint or EGON).paint(fill=colour or INK)}>{inner.group(1)}</g>')


# The board names a palette role per colour so one style block can retheme it.
# Each role maps to the host page's CSS custom property of that name, with the
# literal beside it as the fallback for a page that defines none.
_LIGHT = {"ink": INK, "ink-2": MUTED, "surface": PAPER, "accent": ACCENT, "wash": NOTE}
_ROLES = {literal: role for role, literal in _LIGHT.items()}
_DARK = {"ink": "#ffffff", "ink-2": "#c3c2b7", "surface": "#1a1a19", "accent": "#ff8a73",
         "wash": "#4e372e"}
_HALO = 'paint-order="stroke" stroke-width="5" stroke-linejoin="round"'


class Paint:
    """Where a colour lands in the markup.

    Egon gets the literal in a presentation attribute, exactly as before.
    A board gets a class from its own prefixed style block, because a var()
    in a presentation attribute is not valid and would drop to black.
    """

    def __init__(self, pid=None):
        self.pid = pid

    def paint(self, fill=None, stroke=None):
        pairs = [(k, v) for k, v in (("fill", fill), ("stroke", stroke)) if v]
        if self.pid is None:
            return " ".join(f'{k}="{v}"' for k, v in pairs)
        attrs = [f'{k}="none"' for k, v in pairs if v == "none"]
        classes = [f"{self.pid}-{k[0]}-{_ROLES[v]}" for k, v in pairs if v != "none"]
        if classes:
            attrs.append(f'class="{" ".join(classes)}"')
        return " ".join(attrs)

    def halo(self, fill):
        """Text with a paper outline, so a name stays legible where an arrow runs under it."""
        if self.pid is None:
            return f'fill="{fill}" paint-order="stroke" stroke="{PAPER}" stroke-width="5" stroke-linejoin="round"'
        return f'{self.paint(fill=fill, stroke=PAPER)} {_HALO}'

    def tip(self, suffix=""):
        return f"tip{suffix}" if self.pid is None else f"{self.pid}-tip{suffix}"


EGON = Paint()


def board_id(title):
    """A prefix for ids and classes, so two boards inlined in one page cannot reach into each other."""
    return "sb" + format(zlib.crc32(str(title).encode("utf-8")), "08x")


def board_style(pid):
    def props(palette):
        return "".join(f"--{pid}-{role}:var(--{role},{literal});" for role, literal in palette.items())

    dark = props(_DARK)
    classes = "\n".join(f".{pid}-{k[0]}-{role}{{{k}:var(--{pid}-{role})}}"
                        for k in ("fill", "stroke") for role in _LIGHT)
    return (f"<style>\n.{pid}{{{props(_LIGHT)}}}\n"
            f'@media (prefers-color-scheme: dark){{:root:not([data-theme="light"]) .{pid}{{{dark}}}}}\n'
            f':root[data-theme="dark"] .{pid}{{{dark}}}\n'
            f"{classes}\n"
            f".{pid}-ring{{fill:none;stroke:var(--{pid}-accent);stroke-width:3}}\n</style>")


def _step_key(n):
    return (0, n, "") if isinstance(n, (int, float)) and not isinstance(n, bool) else (1, 0, str(n))


def _tag(kind, steps, name, inner):
    listed = ",".join(str(n) for n in sorted(steps, key=_step_key))
    return f'<g data-{kind}="{esc(listed)}" data-name="{esc(name)}">{inner}</g>'


def render_svg(spec, nodes, edges, notes, groups, icons, board=False):
    """Draw the story. With board=True the same pass also tags every element and themes it by class."""
    P = Paint(board_id(spec["title"])) if board else EGON
    # Measured from real boxes rather than from centres, because a note is as
    # tall as its text and a fixed half-shape would crop the long ones.
    min_x, min_y, max_x, max_y = canvas_box(nodes, notes)

    marked = any(e.changed for e in edges)
    # The title block is not a shape, so nothing in the boxes above reserves room
    # for it and a one-line description ran off the right edge with the viewBox
    # cutting the sentence in half. Wrapping it to the drawing's own width keeps
    # the canvas as wide as the story and lets the band grow downwards instead.
    sub = [row for line in subtitle_of(spec).splitlines()
           for row in wrap(line, max(int((max_x - min_x - 2 * CANVAS_PAD) / BAND_CHAR_W), 20), None)]
    head = 58 + max(len(sub) + (1 if marked else 0), 2) * 19
    min_y -= head
    w, h = max_x - min_x, max_y - min_y

    page = "" if board else f'style="background-color:{PAPER}" '
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" '
         f'viewBox="{min_x:.0f} {min_y:.0f} {w:.0f} {h:.0f}" '
         f'{page}version="1.2">']
    font = 'font-family="Helvetica Neue,Helvetica,Arial,sans-serif"'
    if board:
        # The root group carries the palette and the identity, so it opens first and holds the rest.
        p.append(board_style(P.pid))
        p.append(f'<g class="{P.pid}" data-name="{esc(spec["title"])}" {font}>')
    p.append(f'<rect x="{min_x:.0f}" y="{min_y:.0f}" width="{w:.0f}" height="{h:.0f}" {P.paint(fill=PAPER)}/>')
    # Only define the accent arrowhead when something uses it, so a story with
    # nothing marked renders byte for byte the way it did before.
    heads = [("", INK)] + ([("-accent", ACCENT)] if marked else [])
    tips = "".join(
        f'<marker id="{P.tip(suffix)}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        f'markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" {P.paint(fill=colour)}/>'
        "</marker>"
        for suffix, colour in heads)
    p.append(f"<defs>{tips}</defs>")
    if not board:
        p.append(f"<g {font}>")

    ty = min_y + 34
    p.append(f'<text x="{min_x + CANVAS_PAD:.0f}" y="{ty:.0f}" font-size="24" font-weight="600" '
             f'{P.paint(fill=INK)}>{esc(spec["title"])}</text>')
    for i, line in enumerate(sub):
        p.append(f'<text x="{min_x + CANVAS_PAD:.0f}" y="{ty + 24 + i * 19:.0f}" font-size="13" '
                 f'{P.paint(fill=MUTED)}>{esc(line)}</text>')
    if marked:
        ly = ty + 24 + len(sub) * 19
        p.append(f'<line x1="{min_x + CANVAS_PAD:.0f}" y1="{ly - 4:.0f}" x2="{min_x + CANVAS_PAD + 22:.0f}" '
                 f'y2="{ly - 4:.0f}" {P.paint(stroke=ACCENT)} stroke-width="3"/>')
        p.append(f'<text x="{min_x + CANVAS_PAD + 30:.0f}" y="{ly:.0f}" font-size="13" {P.paint(fill=ACCENT)}>'
                 "Highlighted: the part of the process this change affects.</text>")

    for name, members in groups:
        if not members:
            continue
        gx, gy, gw, gh = frame_rect(members, [n for n in notes if n.anchor in members], name)
        p.append(f'<rect x="{gx:.0f}" y="{gy:.0f}" width="{gw:.0f}" height="{gh:.0f}" rx="14" '
                 f'{P.paint(fill="none", stroke=MUTED)} stroke-width="1.5" stroke-dasharray="7 5"/>')
        p.append(f'<text x="{gx + 12:.0f}" y="{gy + 20:.0f}" font-size="{NAME_PT}" font-weight="600" '
                 f'{P.halo(MUTED)}>{esc(name)}</text>')

    for e in edges:
        markup = edge_markup(e, P)
        p.append(_tag("s", () if e.step is None else (e.step,), e.label, markup) if board else markup)

    def leader_of(note):
        a = note.anchor
        route = note.leader or [(a.cx, a.cy), (note.cx, note.cy)]
        d = f"M{route[0][0]:.0f} {route[0][1]:.0f}" + "".join(
            f" L{x:.0f} {y:.0f}" for x, y in route[1:])
        return (f'<path d="{d}" {P.paint(stroke=MUTED)} stroke-width="1.2" '
                f'stroke-dasharray="4 4" fill="none"/>')

    if not board:
        for note in notes:
            p.append(leader_of(note))

    for node in nodes.values():
        colour = ACCENT if node.changed else INK
        out = [icon_markup(icons["icons"][node.icon], node.cx, node.cy, colour, P)]
        for i, line in enumerate(wrap(node.name)):
            # The same paper halo the edge labels get. A name sits under its icon and
            # cannot move, so when an arrow runs through that spot the name has to win.
            out.append(f'<text x="{node.cx:.0f}" y="{node.cy + HALF + NAME_TOP + i * NAME_LINE_H:.0f}" '
                       f'font-size="{NAME_PT}" text-anchor="middle" {P.halo(colour)}>{esc(line)}</text>')
        if board:
            p.append(_tag("a" if node.kind == "actor" else "o", node.steps, node.name, "".join(out)))
        else:
            p.extend(out)

    for note in notes:
        nh = note.height
        nx, ny = note.cx - NOTE_W / 2, note.cy - nh / 2
        fold = 14
        # A board keeps the leader with its note so one group owns both, which lifts the leader
        # above the shapes. The layout already routes it clear of them.
        out = [leader_of(note)] if board else []
        out.append(f'<path d="M{nx:.0f} {ny:.0f} H{nx + NOTE_W - fold:.0f} L{nx + NOTE_W:.0f} '
                   f'{ny + fold:.0f} V{ny + nh:.0f} H{nx:.0f} Z" {P.paint(fill=NOTE, stroke=MUTED)} '
                   f'stroke-width="1.2"/>')
        for i, line in enumerate(note.lines):
            out.append(f'<text x="{nx + 10:.0f}" y="{ny + NOTE_TOP + i * NOTE_LINE_H:.0f}" '
                       f'font-size="{NOTE_PT}" {P.paint(fill=INK)}>{esc(line)}</text>')
        if board:
            p.append(_tag("n", note.steps, note.name, "".join(out)))
        else:
            p.extend(out)

    p.append("</g></svg>")
    return "\n".join(p)


def edge_markup(e, P=EGON):
    r = e.path
    dash = ' stroke-dasharray="6 4"' if e.structural else ""
    colour = ACCENT if e.changed else (MUTED if e.structural else INK)
    tip = P.tip("-accent" if e.changed else "")
    out = [f'<path d="{path_d(r)}" {P.paint(fill="none", stroke=colour)} stroke-width="1.6"{dash} '
           f'marker-end="url(#{tip})"/>']
    if e.label:
        bx, by, bw, bh = e.label_box
        lx, ly = bx + bw / 2, by + bh + 4
        lines = e.label_lines
        for i, line in enumerate(lines):
            y = ly - LABEL_LIFT - (len(lines) - 1 - i) * LABEL_LINE_H
            out.append(f'<text x="{lx:.0f}" y="{y:.0f}" font-size="{NAME_PT}" text-anchor="middle" '
                       f'{P.halo(colour)}>{esc(line)}</text>')
    if e.number is not None:
        nx, ny = e.number_at
        out.append(f'<circle cx="{nx:.0f}" cy="{ny:.0f}" r="{BADGE_R}" {P.paint(fill=colour)}/>')
        out.append(f'<text x="{nx:.0f}" y="{ny + 5:.0f}" font-size="{BADGE_PT}" text-anchor="middle" '
                   f'{P.paint(fill=PAPER)} font-weight="600">{esc(e.number)}</text>')
    return "".join(out)


# --------------------------------------------------------------------------- output


FORMATS = ("egn.svg", "board.svg", "svg", "egn", "png")
DEFAULT_FORMATS = "egn.svg,board.svg"
_UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f]+')


def safe_name(title):
    """Egon reads the story title back out of the filename, so keep it readable."""
    name = unicodedata.normalize("NFC", str(title)).strip()
    name = _UNSAFE.sub("-", name)
    name = re.sub(r"\s+", " ", name).strip(" .-")
    return name or "domain-story"


def embed_dst(svg, payload):
    # An XML comment may not hold "--", and Egon ends the payload at the first "</DST>", so
    # both go out as JSON escapes that Egon and egn2text read back as the original text.
    # Outside a string, JSON has no "--", so the replace changes only text inside strings.
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    text = text.replace("--", "-\\u002d").replace("</DST>", "\\u003c/DST>")
    return svg + "\n<!-- <DST>\n" + text + "\n </DST> -->"


def to_png(svg_path, png_path):
    for tool, args in (("rsvg-convert", ["-o", str(png_path), str(svg_path)]),
                       ("cairosvg", [str(svg_path), "-o", str(png_path)]),
                       ("inkscape", [str(svg_path), "--export-type=png",
                                     f"--export-filename={png_path}"])):
        if shutil.which(tool):
            subprocess.run([tool, *args], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    if shutil.which("qlmanage"):
        return _quick_look_png(svg_path, png_path)
    print("png: no converter found; install one of rsvg-convert, cairosvg, inkscape",
          file=sys.stderr)
    return False


_ROOT_SIZE = re.compile(r'(<svg\b[^>]*?\s)width="([\d.]+)" height="([\d.]+)" viewBox="([-\d. ]+)"')


def _quick_look_png(svg_path, png_path):
    """Rasterise with macOS Quick Look, which every Mac has and no other converter here needs.

    Quick Look always draws a square thumbnail and crops a wide picture to it, so the viewBox
    is squared first, centred on the same picture, and nothing falls off the edge.
    """
    svg = Path(svg_path).read_text(encoding="utf-8")
    side = 1600
    m = _ROOT_SIZE.search(svg)
    if m:
        w, h = float(m.group(2)), float(m.group(3))
        x, y = (float(v) for v in m.group(4).split()[:2])
        side = max(w, h)
        svg = (svg[:m.start()] + m.group(1)
               + f'width="{side:g}" height="{side:g}" '
               + f'viewBox="{x - (side - w) / 2:g} {y - (side - h) / 2:g} {side:g} {side:g}"'
               + svg[m.end():])
    with tempfile.TemporaryDirectory() as tmp:
        square = Path(tmp) / "picture.svg"
        square.write_text(svg, encoding="utf-8")
        subprocess.run(["qlmanage", "-t", "-s", str(math.ceil(side)), "-o", tmp, str(square)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        thumb = Path(tmp) / "picture.svg.png"
        if not thumb.exists():
            print("png: qlmanage wrote no thumbnail", file=sys.stderr)
            return False
        shutil.move(str(thumb), str(png_path))
    return True


def generate(path, formats, out_dir, with_date, preview_dir=None):
    icons = json.loads(ICONS_PATH.read_text(encoding="utf-8"))
    spec = load_spec(path)
    validate(spec, icons["icons"])

    nodes, edges, notes, groups = build(spec)
    place(nodes, edges, notes)
    check_geometry(nodes, edges, notes, spec["title"])
    check_names(nodes, spec["title"])
    check_reading(nodes, notes, spec["title"])
    check_branching(spec, spec["title"])
    check_gaps(spec, spec["title"])
    check_verbs(spec, spec["title"])
    check_icons(spec, icons["defaultActors"], spec["title"])

    payload = build_egn(spec, nodes, edges, notes, groups, icons)
    svg = render_svg(spec, nodes, edges, notes, groups, icons)
    board = render_svg(spec, nodes, edges, notes, groups, icons, board=True) if "board.svg" in formats else None

    stem = safe_name(spec["title"])
    if with_date:
        stem += "_" + datetime.date.today().isoformat()
    target = Path(out_dir) if out_dir else path.parent
    target.mkdir(parents=True, exist_ok=True)

    written = []
    if "egn" in formats:
        p = target / f"{stem}.egn"
        p.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
        written.append(p)
    if "svg" in formats:
        p = target / f"{stem}.svg"
        p.write_text(svg, encoding="utf-8")
        written.append(p)
    if "egn.svg" in formats:
        p = target / f"{stem}.egn.svg"
        p.write_text(embed_dst(svg, payload), encoding="utf-8")
        written.append(p)
    if board is not None:
        p = target / f"{stem}.board.svg"
        p.write_text(board, encoding="utf-8")
        written.append(p)
    pngs = [target / f"{stem}.png"] if "png" in formats else []
    if preview_dir:
        Path(preview_dir).mkdir(parents=True, exist_ok=True)
        pngs.append(Path(preview_dir) / f"{stem}.png")
    if pngs:
        # A board themes by custom property, which the converters do not read, so it is never the source.
        src = next((p for p in written if p.suffix == ".svg" and not p.name.endswith(".board.svg")), None)
        tmp = None
        if src is None:
            tmp = src = target / f"{stem}.__tmp.svg"
            src.write_text(svg, encoding="utf-8")
        try:
            for png in pngs:
                if to_png(src, png):
                    written.append(png)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
    return written


def main(argv=None):
    ap = argparse.ArgumentParser(description="Render domain story specs into Egon.io files and SVG.")
    ap.add_argument("specs", nargs="+", type=Path, help="story spec .json files")
    ap.add_argument("--format", default=DEFAULT_FORMATS,
                    help=f"comma separated, any of {', '.join(FORMATS)} (default: {DEFAULT_FORMATS})")
    ap.add_argument("--out-dir", default=None, help="where to write (default: next to the spec)")
    ap.add_argument("--date", action="store_true", help="append _YYYY-MM-DD, as Egon's export does")
    ap.add_argument("--preview", metavar="DIR", default=None,
                    help="also write <Title>.png into DIR to look at, away from the files that ship")
    args = ap.parse_args(argv)
    _REPORTED.clear()       # one run's warnings, however often main() is called in a process

    formats = [f.strip() for f in args.format.split(",") if f.strip()]
    unknown = [f for f in formats if f not in FORMATS]
    if unknown:
        ap.error(f"unknown format(s): {', '.join(unknown)}; choose from {', '.join(FORMATS)}")

    failed = False
    for path in args.specs:
        try:
            for written in generate(path, formats, args.out_dir, args.date, args.preview):
                print(written)
        except (SpecError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            failed = True
    if _REPORTED:
        print("warnings: references/warnings.md in the skill folder says how to fix each kind",
              file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
