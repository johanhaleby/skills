#!/usr/bin/env python3
"""Arrange an existing Egon.io story, changing its geometry and nothing else.

Reads an Egon v3 `.egn` and writes the same file back with new `x`, `y`, `width`,
`height` and `waypoints`. A story drawn by hand keeps its layout and is tidied. A story
whose shapes are stacked or whose arrows are undrawn is drawn with story2egn's own
layout. A result that scores worse than the story, by layout_score.py, is not returned.
Every other value, the element ids and the element order stay as they were, so anything
that links to a step by its element id keeps working.

    python3 relayout.py story.egn > tidied.egn
    python3 relayout.py story.egn --out tidied.egn

The story is read as drawn. Two shapes with one name stay two shapes, because
merging them changes the story, which is a decision for whoever owns it. A sentence
is a numbered arrow plus the unnumbered arrows that carry it on to its last actor,
the way story2egn writes one. Every other unnumbered arrow is a relation.

Standard library only.
"""
import argparse
import copy
import json
import math
import sys
from pathlib import Path

import layout_score as L
import story2egn as S

ACTOR, WORK_OBJECT = "domainStory:actor", "domainStory:workObject"
ACTIVITY, CONNECTION = "domainStory:activity", "domainStory:connection"
GROUP, NOTE = "domainStory:group", "domainStory:textAnnotation"
PREPOSITIONS = {"about", "according", "after", "against", "along", "at", "based", "before", "by",
                "for", "from", "in", "into", "of", "on", "onto", "over", "through", "to",
                "together", "towards", "via", "with", "without"}
RELATION_VERBS = {"is", "are", "was", "were", "has", "have", "belongs", "owns", "contains",
                  "includes", "holds", "references", "refers", "describes", "becomes"}


_number = L.step_number


def _icon(el):
    kind = el["type"].split(":", 1)[1]
    for prefix in ("actor", "workObject"):
        if kind.startswith(prefix):
            return kind[len(prefix):] or "Document"
    return kind


def _first_word(label):
    return (label.lower().split() or [""])[0]


def _reads_as_preposition(label):
    return _first_word(label) in PREPOSITIONS or not label.strip()


def _reads_as_relation(el):
    return _first_word(el.get("name") or "") in RELATION_VERBS


def _own_arrow(candidates):
    """Which unnumbered arrow from a sentence's last work object to an actor ends the sentence.

    The file stores a sentence's closing arrow and a relation the same way, so this goes by
    the label: one that opens with a preposition ends the sentence, and so does any other
    that does not open like a relation such as "is owed by". Among several, story2egn writes
    the sentence's own arrow first.
    """
    for test in (_reads_as_preposition, lambda label: _first_word(label) not in RELATION_VERBS):
        fits = [c for c in candidates if test(c.get("name") or "")]
        if fits:
            return fits[0]
    return None


def _changed(el):
    return str(el.get("pickedColor") or "").lower() == S.ACCENT_EGN


def _inside(el, box):
    cx, cy = el.get("x", 0) + S.HALF, el.get("y", 0) + S.HALF
    return (box.get("x", 0) <= cx <= box.get("x", 0) + box.get("width", 0)
            and box.get("y", 0) <= cy <= box.get("y", 0) + box.get("height", 0))


def read_story(elements):
    """Nodes, edges, notes and groups keyed by element id, in the order the file lists them.

    Element order is the order story2egn writes, so a story it generated is read back into
    the very structures it was drawn from and lays out the same way again.
    """
    nodes = {}
    for el in elements:
        t = el.get("type", "")
        if t.startswith(ACTOR) or t.startswith(WORK_OBJECT):
            kind = "actor" if t.startswith(ACTOR) else "wo"
            nodes[el["id"]] = S.Node(el["id"], kind, el.get("name") or "", _icon(el),
                                     changed=_changed(el))

    activities = [el for el in elements if el.get("type") == ACTIVITY
                  and el.get("source") in nodes and el.get("target") in nodes]
    numbered = sorted((el for el in activities if _number(el) is not None),
                      key=lambda el: (_number(el), activities.index(el)))
    numbered_targets = {el["target"] for el in numbered}
    leaving = {}
    for el in activities:
        if _number(el) is None:
            leaving.setdefault(el["source"], []).append(el)

    role = {}   # activity id -> the step it carries, for the arrows that belong to a sentence
    for el in numbered:
        n, src, dst = _number(el), nodes[el["source"]], nodes[el["target"]]
        role[el["id"]] = n
        src.steps.add(n)
        dst.steps.add(n)
        if dst.kind == "actor":
            continue
        ends, drawn, last = [src], [dst], dst
        while True:
            hops = [c for c in leaving.get(last.key, []) if c["id"] not in role
                    and nodes[c["target"]].kind == "wo" and c["target"] not in numbered_targets
                    and nodes[c["target"]] not in drawn and not _reads_as_relation(c)]
            if len(hops) != 1:
                break
            role[hops[0]["id"]] = n
            last = nodes[hops[0]["target"]]
            drawn.append(last)
        to = [c for c in leaving.get(last.key, []) if c["id"] not in role
              and nodes[c["target"]].kind == "actor"]
        own = _own_arrow(to)
        if own:
            role[own["id"]] = n
            ends.append(nodes[own["target"]])
            ends[-1].steps.add(n)
        spoke = tuple(a.key for a in sorted(ends, key=lambda a: a.name))
        for w in drawn:
            w.spoke = spoke
            w.steps.add(n)

    edges = []
    for el in activities:
        src, dst = nodes[el["source"]], nodes[el["target"]]
        e = S.Edge(src, dst, el.get("name") or "", _number(el), structural=el["id"] not in role,
                   changed=_changed(el), step=role.get(el["id"]))
        e.eid = el["id"]
        edges.append(e)

    texts = {el["id"]: el for el in elements if el.get("type") == NOTE}
    links = {}  # note id -> (shape, connection id, whether the line starts at the note)
    for el in elements:
        if el.get("type") != CONNECTION:
            continue
        source, target = el.get("source"), el.get("target")
        if target in texts and source in nodes:
            links.setdefault(target, []).append((nodes[source], el["id"], False))
        elif source in texts and target in nodes:
            links.setdefault(source, []).append((nodes[target], el["id"], True))
    shapes = [el for el in elements if el.get("id") in nodes]
    notes = []
    for note_id, el in texts.items():
        # The first line places the note, and every line is drawn again to where it lands. A
        # note with no line reads as the note of the shape drawn nearest it, so it is placed
        # beside that shape and still gets no line.
        anchor = links[note_id][0][0] if note_id in links else _nearest(el, shapes, nodes)
        if anchor is None:
            continue
        note = S.Note(note_id, el.get("text") or el.get("name") or "", anchor)
        note.eid, note.links = note_id, links.get(note_id, [])
        notes.append(note)

    frames = [el for el in elements if el.get("type") == GROUP]
    names = {el["id"]: el.get("name") or "" for el in frames}
    for shape in shapes:
        home = _frame_of(shape, frames)
        if home is not None:
            nodes[shape["id"]].frame, nodes[shape["id"]].frame_name = home, names[home]
    groups = [(el["id"], [n for n in nodes.values() if n.frame == el["id"]]) for el in frames]
    return nodes, edges, notes, groups


def _frame_of(shape, frames):
    """The frame a shape is drawn inside.

    Egon keeps no member list on a frame, so unless the file names the members outright,
    a shape belongs to the frame round its centre, and to the smallest of several.
    """
    for el in frames:
        if shape["id"] in (el.get("children") or el.get("members") or []) \
                or el["id"] in (shape.get("parent"), shape.get("parentId")):
            return el["id"]
    # A frame that lists its members takes no one else
    around = [el for el in frames if _inside(shape, el) and not (el.get("children") or el.get("members"))]
    if not around:
        return None
    return min(around, key=lambda el: el.get("width", 0) * el.get("height", 0))["id"]


def _nearest(el, shapes, nodes):
    if not shapes:
        return None
    cx, cy = el.get("x", 0) + el.get("width", 0) / 2, el.get("y", 0) + el.get("height", 0) / 2
    return nodes[min(shapes, key=lambda s: (s.get("x", 0) + S.HALF - cx) ** 2
                     + (s.get("y", 0) + S.HALF - cy) ** 2)["id"]]


def relayout(doc):
    """A copy of doc laid out again, and the ids of the elements whose geometry was left alone."""
    out, untouched, _ = arrange(doc)
    return out, untouched


def arrange(doc):
    """doc arranged, the ids the layout left alone, and why doc came back as it was, or None.

    A story whose shapes stand apart and whose arrows are drawn keeps its layout and is tidied
    in place, since whoever drew it chose where things go. Any other story is drawn from blank.
    Either way the result has to score better than doc, or doc comes back unchanged.
    """
    if not isinstance(doc, dict) or not isinstance(doc.get("dst"), list):
        raise ValueError("not an Egon v3 story: expected an object with a 'dst' list")
    elements = [el for el in doc["dst"] if isinstance(el, dict)]
    untouched = _unplaced(elements)
    out = tidy(doc) if _usable(elements) else _from_blank(doc)[0]
    before, after = L.score(doc)["cost"], L.score(out)["cost"]
    if after < before:
        return out, untouched, None
    if out == doc:
        return copy.deepcopy(doc), untouched, "the drawing is already tidy"
    return copy.deepcopy(doc), untouched, (f"the drawing is already tidy: arranging it scored {after}, "
                                           f"no better than the {before} it has")


def _unplaced(elements):
    """The ids of the elements no layout can place, such as an arrow with a missing end or a type it does not know."""
    nodes, edges, notes, groups = read_story(copy.deepcopy(elements))
    placed = set(nodes) | {e.eid for e in edges} | {gid for gid, _ in groups}
    for note in notes:
        placed.add(note.eid)
        placed.update(line_id for _, line_id, _ in note.links)
    return [el.get("id") for el in elements if "type" in el and el.get("id") not in placed]


def _from_blank(doc):
    out = copy.deepcopy(doc)
    elements = [el for el in out["dst"] if isinstance(el, dict)]
    nodes, edges, notes, groups = read_story(elements)
    if nodes:
        S.place(nodes, edges, notes)

    geometry = {}
    for node in nodes.values():
        geometry[node.key] = S.shape_box(node)
    for e in edges:
        geometry[e.eid] = {"waypoints": S.activity_waypoints(e)}
    for note in notes:
        geometry[note.eid] = S.note_box(note)
        for shape, line_id, from_note in note.links:
            line = copy.copy(note)
            if shape is not note.anchor:
                others = [n for n in notes if n is not note]
                line.anchor = shape
                line.leader = S._clear_leader(shape, note.cx, note.cy, nodes.values(), others, edges, rich=True)
            points = S.note_waypoints(line)
            geometry[line_id] = {"waypoints": points[::-1] if from_note else points}
    names = {el.get("id"): el.get("name") or "" for el in elements}
    for gid, members in groups:
        if members:
            geometry[gid] = S.group_box(members, notes, names[gid])
    _below_the_story([el for el in elements if el.get("id") in dict(groups)
                      and not dict(groups)[el["id"]]], nodes, notes, geometry)

    untouched = []
    for el in elements:
        if el.get("id") in geometry:
            el.update(geometry[el["id"]])
        elif "type" in el:
            untouched.append(el.get("id"))
    return out, untouched


def _below_the_story(empty, nodes, notes, geometry):
    """Empty frames keep their size and go in a row under the story, clear of everything in it."""
    if not empty:
        return
    _, _, _, bottom = S.canvas_box(nodes, notes)
    for g in geometry.values():
        if "height" in g:
            bottom = max(bottom, g["y"] + g["height"] + S.CANVAS_PAD)
    x = min(S.canvas_box(nodes, notes)[0] + S.CANVAS_PAD, 0)
    for el in empty:
        geometry[el["id"]] = {"x": int(x), "y": int(bottom)}
        x += el.get("width", 0) + S.FRAME_GAP * 2


# Two shape boxes that share this much of their area are stacked, the way a page leaves shapes
# it added with no position
STACKED = 0.5
NOTE_SPACE = (20, 40, 70)


def _shapes(elements):
    return {el["id"]: el for el in elements if "id" in el and L._is_shape(el)}


def _notes(elements):
    return {el["id"]: el for el in elements if el.get("type") == NOTE and "id" in el}


def _grown(box, d):
    return (box[0] - d, box[1] - d, box[2] + 2 * d, box[3] + 2 * d)


def _ends(el, elements):
    by = {e.get("id"): e for e in elements}
    return by.get(el.get("source")), by.get(el.get("target"))


def _attached(el, elements):
    return L.attached(el, {e.get("id"): e for e in elements if "id" in e})


def _usable(elements):
    """Whether someone drew the story, with shapes that stand apart and arrows drawn between
    them. A page that adds shapes with no position stacks them, and one that adds arrows with
    no route leaves them at the origin."""
    shapes = list(_shapes(elements).values())
    if not shapes:
        return False
    stacked = set()
    for i, a in enumerate(shapes):
        for b in shapes[i + 1:]:
            ax, ay, aw, ah = L._box(a)
            bx, by, bw, bh = L._box(b)
            w = min(ax + aw, bx + bw) - max(ax, bx)
            h = min(ay + ah, by + bh) - max(ay, by)
            if w > 0 and h > 0 and w * h >= STACKED * min(aw * ah, bw * bh):
                stacked.update((a["id"], b["id"]))
    notes = _notes(elements)
    lines = [el for el in elements if _placeable(el, _shapes(elements), notes)]
    undrawn = [el for el in lines if not _attached(el, elements)]
    return len(stacked) * 4 <= len(shapes) and len(undrawn) * 2 <= len(lines)


def tidy(doc):
    """A copy of doc with its layout kept and its faults mended.

    Shapes that overlap are pushed apart, a note that drifted from its shape or covers
    something goes next to its shape, and arrows and lines that no longer reach their ends are
    drawn again, straight. Nothing moves into or out of a frame.
    """
    out = copy.deepcopy(doc)
    elements = [el for el in out["dst"] if isinstance(el, dict)]
    shapes, notes = _shapes(elements), _notes(elements)
    frames = [el for el in elements if el.get("type") == GROUP]
    home = {sid: _frame_of(s, frames) for sid, s in shapes.items()}
    moved = set()

    order = list(shapes)
    for i, sid in enumerate(order):
        s = shapes[sid]
        others = [shapes[o] for o in order[:i]]
        if any(L._overlap(L._inset(L._extent(s), 2), L._inset(L._extent(o), 2)) for o in others):
            spot = _clear_spot(s, [shapes[o] for o in order if o != sid], frames, home[sid])
            if spot:
                s["x"], s["y"] = spot
                moved.add(sid)

    _fit_frames(shapes, frames, home)
    _redraw(elements, moved)

    anchors, linked = {}, set()
    for el in elements:
        if el.get("type") != CONNECTION:
            continue
        for a, b in ((el.get("source"), el.get("target")), (el.get("target"), el.get("source"))):
            if a in notes and b in shapes:
                anchors.setdefault(a, shapes[b])
                linked.add(a)
    arrows = [el for el in elements if el.get("type") == ACTIVITY]
    placed = set()
    for nid, n in notes.items():
        # A note with no line belongs to the shape drawn nearest it and moves only when it
        # covers something, since nothing says which shape it was meant to stand beside
        anchor = anchors.get(nid) or _nearest_shape(n, shapes)
        if anchor is None or not _note_astray(n, anchor, shapes, notes, arrows, far=nid in linked):
            continue
        spot = _note_spot(n, anchor, shapes, notes, arrows, frames)
        if spot:
            n["x"], n["y"] = spot
            placed.add(nid)
    _redraw(elements, placed)
    return out


def _redraw(elements, moved):
    """Draws again, straight, every arrow and note line that touches an element in moved or no
    longer reaches its ends. Two arrows between the same shapes share the line, as story2egn
    draws them."""
    shapes, notes = _shapes(elements), _notes(elements)
    for el in elements:
        if not _placeable(el, shapes, notes):
            continue
        if moved & {el.get("source"), el.get("target")} or not _attached(el, elements):
            el["waypoints"] = _straight(*_ends(el, elements))


def _placeable(el, shapes, notes):
    """Whether el is an arrow between two shapes or a line between a note and a shape, the
    lines a layout draws."""
    ends = {el.get("source"), el.get("target")}
    if el.get("type") == ACTIVITY:
        return el.get("source") in shapes and el.get("target") in shapes
    return el.get("type") == CONNECTION and bool(ends & set(shapes)) and bool(ends & set(notes))


def _nearest_shape(n, shapes):
    if not shapes:
        return None
    centre = L._centre(L._box(n))
    return min(shapes.values(), key=lambda s: math.dist(L._centre(L._box(s)), centre))


def _fit_frames(shapes, frames, home):
    """Grows each frame round a member that sticks out of it, with story2egn's margins, unless
    the frame would then take in a shape of another frame or cut into another frame."""
    for f in frames:
        members = [s for sid, s in shapes.items() if home[sid] == f["id"]]
        fb = _frame_box(f)
        out = [L._extent(m) for m in members if not _within(L._extent(m), fb)]
        if not out:
            continue
        x0 = min([fb[0]] + [e[0] - S.FRAME_SIDE for e in out])
        y0 = min([fb[1]] + [e[1] - S.FRAME_TOP for e in out])
        x1 = max([fb[0] + fb[2]] + [e[0] + e[2] + S.FRAME_SIDE for e in out])
        y1 = max([fb[1] + fb[3]] + [e[1] + e[3] + S.FRAME_BOTTOM for e in out])
        grown = (x0, y0, x1 - x0, y1 - y0)
        if any(home[sid] != f["id"] and L._overlap(grown, L._extent(s)) for sid, s in shapes.items()):
            continue
        if any(g is not f and L._overlap(grown, _frame_box(g)) and not _within(_frame_box(g), fb)
               and not _within(fb, _frame_box(g)) for g in frames):
            continue
        f["x"], f["y"], f["width"], f["height"] = (int(v) for v in grown)


def _note_astray(n, anchor, shapes, notes, arrows, far=True):
    """Whether note n covers a shape or another note or lies under an arrow, or, when far is
    set, stands further from anchor than NOTE_GAP or nearer some other shape."""
    box = L._box(n)
    if any(L._overlap(L._inset(box, 2), L._inset(L._extent(s), 2)) for s in shapes.values()):
        return True
    under = L._inset(box, 4)
    if any(L._segment_hits_box(p[i], p[i + 1], under) for p in map(L._points, arrows) for i in range(len(p) - 1)):
        return True
    own = L._gap(box, L._extent(anchor))
    if far and (own > S.NOTE_GAP
                or any(s is not anchor and L._gap(box, L._extent(s)) < own for s in shapes.values())):
        return True
    return any(o is not n and L._overlap(L._inset(box, 2), L._inset(L._box(o), 2)) for o in notes.values())


def _frame_box(el):
    return (el.get("x", 0), el.get("y", 0), el.get("width", 0), el.get("height", 0))


def _within(inner, outer):
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and inner[0] + inner[2] <= outer[0] + outer[2] and inner[1] + inner[3] <= outer[1] + outer[3])


def _keeps_frames(box, frames, inside):
    """Whether box sits wholly inside the frames in inside and clear of every other frame."""
    for f in frames:
        fb = _frame_box(f)
        if f["id"] in inside:
            if not _within(box, fb):
                return False
        elif L._overlap(box, fb) and not _within(fb, box):
            return False
    return True


def _clear_spot(s, others, frames, frame):
    """The nearest place on the grid for shape s where it overlaps no other shape and stays in its frame."""
    x0, y0 = s.get("x", 0), s.get("y", 0)
    taken = [L._extent(o) for o in others]
    home = next((f for f in frames if f["id"] == frame), None)
    inside = {f["id"] for f in frames if _within(L._extent(s), _frame_box(f))
              or home is not None and _within(_frame_box(home), _frame_box(f))}
    if home is not None:
        inside.add(frame)
    for r in range(S.GRID, 40 * S.GRID, S.GRID):
        spots = sorted({(x0 + dx, y0 + dy) for dx in range(-r, r + 1, S.GRID) for dy in (-r, r)}
                       | {(x0 + dx, y0 + dy) for dy in range(-r, r + 1, S.GRID) for dx in (-r, r)},
                       key=lambda p: (math.dist(p, (x0, y0)), p))
        for x, y in spots:
            trial = {**s, "x": x, "y": y}
            ext = L._extent(trial)
            if any(L._overlap(_grown(ext, S.GRID), t) for t in taken):
                continue
            if _frame_of(trial, frames) != frame or not _keeps_frames(ext, frames, inside):
                continue
            return x, y
    return None


def _note_spot(n, anchor, shapes, notes, arrows, frames):
    """The free spot beside anchor nearest where note n is now, or None.

    The spot covers nothing, no arrow crosses it or the note's line, and it is inside the
    frames anchor is in and outside the others. A spot no nearer another shape than anchor
    wins over one that is."""
    _, _, w, h = L._box(n)
    ax, ay, aw, ah = L._extent(anchor)
    inside = {f["id"] for f in frames if _within(L._box(anchor), _frame_box(f))}
    taken = [L._extent(s) for s in shapes.values()] + [L._box(o) for o in notes.values() if o is not n]
    paths = [L._points(a) for a in arrows]
    crossable = [L._points(a) for a in arrows if anchor["id"] not in (a.get("source"), a.get("target"))]
    centre = L._centre(L._box(n))
    fallback = None
    for gap in NOTE_SPACE:
        spots = [(ax + aw + gap, ay + ah / 2 - h / 2), (ax - gap - w, ay + ah / 2 - h / 2),
                 (ax + aw / 2 - w / 2, ay - gap - h), (ax + aw / 2 - w / 2, ay + ah + gap),
                 (ax + aw + gap, ay - gap - h), (ax - gap - w, ay - gap - h),
                 (ax + aw + gap, ay + ah + gap), (ax - gap - w, ay + ah + gap)]
        fits = []
        for x, y in spots:
            x, y = round(x), round(y)
            box = (x, y, w, h)
            if any(L._overlap(_grown(box, 4), t) for t in taken):
                continue
            if any(L._segment_hits_box(p[i], p[i + 1], box) for p in paths for i in range(len(p) - 1)):
                continue
            if not _keeps_frames(box, frames, inside):
                continue
            line = (L._centre(L._extent(anchor)), L._centre(box))
            if any(L._segment_hits_box(*line, L._inset(t, 10)) for t in taken
                   if t != L._extent(anchor)):
                continue
            if any(L._polylines_cross(list(line), p) for p in crossable if len(p) > 1):
                continue
            own = L._gap(box, L._extent(anchor))
            astray = any(s is not anchor and L._gap(box, L._extent(s)) < own for s in shapes.values())
            fits.append((astray, math.dist(L._centre(box), centre), x, y))
        if fits and not min(fits)[0]:
            return min(fits)[2:]
        fallback = fallback or (min(fits)[2:] if fits else None)
    # Where every free spot beside anchor is nearer another shape, the nearest of them still
    # beats a note far from anchor
    return fallback


def _rim(box, toward):
    """Where the line from box's centre towards a point leaves box."""
    cx, cy = L._centre(box)
    return S._box_exit(box, cx, cy, *toward)


def _straight(src, dst):
    """A straight line from src to dst, cut at both ends and aimed at both centres, as Egon stores
    one. At a shape the line starts below its name when it leaves downwards, as story2egn draws it."""
    ca, cb = L._centre(L._box(src)), L._centre(L._box(dst))
    start, end = _cut(src, ca, cb), _cut(dst, cb, ca)
    return [{"original": {"x": int(ca[0]), "y": int(ca[1])}, "x": int(start[0]), "y": int(start[1])},
            {"original": {"x": int(cb[0]), "y": int(cb[1])}, "x": int(end[0]), "y": int(end[1])}]


def _cut(el, centre, toward):
    if not L._is_shape(el):
        return _rim(L._box(el), toward)
    node = S.Node(el["id"], "actor", el.get("name") or "", "")
    node.cx, node.cy = centre
    return S._below_the_name(node, *toward)


GEOMETRY = ("x", "y", "width", "height", "waypoints")


def geometry_patch(before, after):
    """Each element whose geometry moved, keyed by its id, with only the fields that changed."""
    old = {el.get("id"): el for el in before["dst"] if isinstance(el, dict)}
    patch = {}
    for el in after["dst"]:
        if not isinstance(el, dict) or "type" not in el:
            continue
        was = old.get(el.get("id"), {})
        moved = {k: el[k] for k in GEOMETRY if k in el and was.get(k) != el[k]}
        if moved:
            patch[el["id"]] = moved
    return patch


def dump(doc):
    """The serialisation story2egn writes, so a file it generated changes only where geometry did."""
    return json.dumps(doc, indent=1, ensure_ascii=False)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Lay out an Egon.io story again, keeping every id.")
    ap.add_argument("story", type=Path, help="an Egon v3 .egn file")
    ap.add_argument("--out", type=Path, default=None, help="write here instead of to stdout")
    ap.add_argument("--patch", action="store_true",
                    help="print only the changed geometry, as JSON keyed by element id")
    args = ap.parse_args(argv)
    try:
        # samefile also catches a hard link or a name in another case on a case-blind disk
        if args.patch and args.out and args.out.exists() and args.out.samefile(args.story):
            print(f"error: {args.story.name}: --patch would replace the story with its patch, "
                  "so write the patch somewhere else", file=sys.stderr)
            return 1
        doc = json.loads(args.story.read_text(encoding="utf-8"))
        out, untouched, kept = arrange(doc)
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: {args.story.name}: {exc}", file=sys.stderr)
        return 1
    if kept:
        print(f"kept: {args.story.name}: {kept}", file=sys.stderr)
    for eid in untouched:
        print(f"warning: {args.story.name}: left {eid} where it was, the layout does not place it",
              file=sys.stderr)
    text = json.dumps(geometry_patch(doc, out), indent=1, ensure_ascii=False) if args.patch else dump(out)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
