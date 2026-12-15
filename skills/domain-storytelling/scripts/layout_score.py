#!/usr/bin/env python3
"""Score how well an Egon.io story is laid out, as the file draws it.

    python3 layout_score.py story.egn

Reads only the geometry the file holds, which is shape and note boxes, arrow waypoints
and note lines. Lower `cost` is better. relayout.py uses it to refuse a layout that reads worse
than the one it was given.

Standard library only.
"""
import json
import math
import sys
from pathlib import Path

import story2egn as S

ACTOR, WORK_OBJECT = "domainStory:actor", "domainStory:workObject"
ACTIVITY, CONNECTION = "domainStory:activity", "domainStory:connection"
NOTE = "domainStory:textAnnotation"
GROUP = "domainStory:group"

# How far an arrow's end may lie from its shape's icon and name and still be drawn to it
REACH = 30

# What one of each costs, in pixels of arrow. An arrow or a note's line that doesn't reach its
# ends isn't drawn at all, as a page leaves the ones it adds with no route, so it costs more than
# any drawn arrow could. A shape on top of another hides one of them,
# an arrow through a shape reads as a step it doesn't take, a shape that sticks out of its frame
# reads as half outside it, and a crossing makes the reader pick the right line out of two. Length, the longest arrow and a note's distance from its
# shape only make the picture harder to scan, so they count per pixel. Each pair of numbered
# steps drawn against the direction most pairs run in costs 100.
WEIGHTS = {"undrawn": 10000, "overlaps": 1500, "through_shapes": 400, "outside_frames": 400, "crossings": 250,
           "arrow_length": 1.0, "longest_arrow": 2.0, "note_distance": 2.0, "against_order": 100}


def _is_shape(el):
    return el.get("type", "").startswith((ACTOR, WORK_OBJECT))


def _box(el):
    if _is_shape(el):
        return (el.get("x", 0), el.get("y", 0), el.get("width") or S.SHAPE, el.get("height") or S.SHAPE)
    return (el.get("x", 0), el.get("y", 0), el.get("width") or S.NOTE_W, el.get("height") or S.NOTE_MIN_H)


def _label_box(el):
    """The name printed under a shape, where story2egn and Egon draw it."""
    x, y, w, h = _box(el)
    lines = S.wrap(el.get("name") or "") or [""]
    lw = max(len(line) for line in lines) * S.CHAR_W
    return (x + w / 2 - lw / 2, y + h + S.NAME_TOP - S.NAME_PT, lw, len(lines) * S.NAME_LINE_H)


def _extent(el):
    """A shape's icon and name as one box."""
    a, b = _box(el), _label_box(el)
    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
    return (x0, y0, max(a[0] + a[2], b[0] + b[2]) - x0, max(a[1] + a[3], b[1] + b[3]) - y0)


def _centre(box):
    return (box[0] + box[2] / 2, box[1] + box[3] / 2)


def _inset(box, d):
    return (box[0] + d, box[1] + d, box[2] - 2 * d, box[3] - 2 * d)


def _overlap(a, b):
    return (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


def _gap(a, b):
    dx = max(a[0] - (b[0] + b[2]), b[0] - (a[0] + a[2]), 0)
    dy = max(a[1] - (b[1] + b[3]), b[1] - (a[1] + a[3]), 0)
    return math.hypot(dx, dy)


def _points(el):
    return [(p["x"], p["y"]) for p in el.get("waypoints") or [] if "x" in p and "y" in p]


def _length(points):
    return sum(math.dist(points[i], points[i + 1]) for i in range(len(points) - 1))


def _cross(p, q, r):
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def _segments_cross(a, b, c, d):
    """Whether segment ab and segment cd cross at a point inside both."""
    d1, d2, d3, d4 = _cross(c, d, a), _cross(c, d, b), _cross(a, b, c), _cross(a, b, d)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and 0 not in (d1, d2, d3, d4)


def _polylines_cross(p, q):
    if any(_segments_cross(p[i], p[i + 1], q[j], q[j + 1])
           for i in range(len(p) - 1) for j in range(len(q) - 1)):
        return True
    return _bends_across(p, q) or _bends_across(q, p)


def _bends_across(p, q):
    """Whether p crosses q at one of p's own bends, which _segments_cross leaves out since the
    bend lies on q rather than either side of it."""
    for i in range(1, len(p) - 1):
        v = p[i]
        for k in range(1, len(q) - 1):
            if q[k] == v and _interleave(v, (p[i - 1], p[i + 1]), (q[k - 1], q[k + 1])):
                return True
        for j in range(len(q) - 1):
            c, d = q[j], q[j + 1]
            if _cross(c, d, v) != 0 or v in (c, d) or not (
                    min(c[0], d[0]) <= v[0] <= max(c[0], d[0]) and min(c[1], d[1]) <= v[1] <= max(c[1], d[1])):
                continue
            if _cross(c, d, p[i - 1]) * _cross(c, d, p[i + 1]) < 0:
                return True
    return False


def _interleave(v, ps, qs):
    """Whether two lines that both bend at v cross there: going round v, one of q's two
    directions falls between p's two and the other does not. A shared direction is a touch."""
    def angle(w):
        return math.atan2(w[1] - v[1], w[0] - v[0])
    a1, a2 = angle(ps[0]), angle(ps[1])
    b = [angle(w) for w in qs]
    if any(abs(math.remainder(x - y, 2 * math.pi)) < 1e-9 for x in b for y in (a1, a2)):
        return False
    span = (a2 - a1) % (2 * math.pi)
    inside = [0 < (x - a1) % (2 * math.pi) < span for x in b]
    return inside[0] != inside[1]


def _segment_hits_box(a, b, box):
    """Whether segment ab passes through box (Liang-Barsky clip)."""
    x0, y0, w, h = box
    if w <= 0 or h <= 0:
        return False
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - x0), (dx, x0 + w - a[0]), (-dy, a[1] - y0), (dy, y0 + h - a[1])):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return False
    return True


def _against_order(steps):
    """Pairs of numbered steps drawn against the story's reading direction.

    steps is a list of (number, (x, y)). The reading direction is whichever of right, left,
    down and up the most pairs agree with, so a story that runs top to bottom scores as well
    as one that runs left to right.
    """
    pairs = [(a, b) for i, a in enumerate(steps) for b in steps[i + 1:] if a[0] != b[0]]
    if not pairs:
        return 0
    best = 0
    for axis in (0, 1):
        ahead = sum(1 for a, b in pairs if (b[1][axis] - a[1][axis]) * (b[0] - a[0]) > 0)
        behind = sum(1 for a, b in pairs if (b[1][axis] - a[1][axis]) * (b[0] - a[0]) < 0)
        best = max(best, ahead, behind)
    return len(pairs) - best


def _holds(box, point, d=0):
    return box[0] - d <= point[0] <= box[0] + box[2] + d and box[1] - d <= point[1] <= box[1] + box[3] + d


def _end_box(el):
    return _extent(el) if _is_shape(el) else _box(el)


def step_number(el):
    """The sentence number an arrow carries, or None."""
    n = el.get("number")
    if n is None or isinstance(n, bool) or n == "":
        return None
    try:
        return int(n)
    except (TypeError, ValueError):
        return None


def attached(el, by_id):
    """Whether an arrow or a note's line is drawn from its source to its target."""
    src, dst = by_id.get(el.get("source")), by_id.get(el.get("target"))
    points = _points(el)
    if src is None or dst is None or len(points) < 2 or _length(points) < 1:
        return False
    return _holds(_end_box(src), points[0], REACH) and _holds(_end_box(dst), points[-1], REACH)


def _inside(el, box):
    cx, cy = el.get("x", 0) + S.HALF, el.get("y", 0) + S.HALF
    return (box.get("x", 0) <= cx <= box.get("x", 0) + box.get("width", 0)
            and box.get("y", 0) <= cy <= box.get("y", 0) + box.get("height", 0))


def frame_of(shape, frames):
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


def _outside_frames(shapes, notes, lines, els):
    """Shapes whose icon or name reaches past their frame, and notes outside the frame of the
    shape their line joins."""
    frames = [el for el in els if el.get("type") == GROUP]
    by_id = {el["id"]: el for el in frames}
    def frame_box(shape):
        f = frame_of(shape, frames)
        return None if f is None else (by_id[f].get("x", 0), by_id[f].get("y", 0),
                                       by_id[f].get("width", 0), by_id[f].get("height", 0))
    def within(inner, outer):
        return (outer[0] <= inner[0] and outer[1] <= inner[1] and inner[0] + inner[2] <= outer[0] + outer[2]
                and inner[1] + inner[3] <= outer[1] + outer[3])
    count = sum(1 for el in shapes.values() if frame_box(el) and not within(_extent(el), frame_box(el)))
    for el in lines:
        ends = (el.get("source"), el.get("target"))
        shape = next((shapes[e] for e in ends if e in shapes), None)
        note = next((notes[e] for e in ends if e in notes), None)
        if shape is not None and note is not None and frame_box(shape) and not within(_box(note), frame_box(shape)):
            count += 1
    return count


def score(doc):
    """The layout's measurements and its cost, lower being better."""
    els = [el for el in doc.get("dst", []) if isinstance(el, dict)]
    shapes = {el["id"]: el for el in els if _is_shape(el) and "id" in el}
    notes = {el["id"]: el for el in els if el.get("type") == NOTE and "id" in el}
    arrows = [el for el in els if el.get("type") == ACTIVITY
              and el.get("source") in shapes and el.get("target") in shapes]
    lines = [el for el in els if el.get("type") == CONNECTION]

    boxes = [(eid, _extent(el)) for eid, el in shapes.items()] + [(eid, _box(el)) for eid, el in notes.items()]
    overlaps = sum(1 for i, (_, a) in enumerate(boxes) for _, b in boxes[i + 1:]
                   if _overlap(_inset(a, 2), _inset(b, 2)))

    paths = [(el, _points(el)) for el in arrows]
    lengths = [_length(p) for _, p in paths if len(p) > 1]
    drawn = paths + [(el, _points(el)) for el in lines]
    crossings = 0
    for i, (a, p) in enumerate(drawn):
        for b, q in drawn[i + 1:]:
            if a.get("type") == CONNECTION and b.get("type") == CONNECTION:
                continue
            if {a.get("source"), a.get("target")} & {b.get("source"), b.get("target")}:
                continue
            if len(p) > 1 and len(q) > 1 and _polylines_cross(p, q):
                crossings += 1
    # An arrow or a note's line drawn through a shape's icon or a note's text, other than its own ends
    obstacles = [(sid, _inset(_box(s), 10)) for sid, s in shapes.items()] \
        + [(nid, _inset(_box(n), 4)) for nid, n in notes.items()]
    through = 0
    for el, p in drawn:
        for oid, box in obstacles:
            if oid in (el.get("source"), el.get("target")):
                continue
            if any(_segment_hits_box(p[i], p[i + 1], box) for i in range(len(p) - 1)):
                through += 1

    distances = []
    for el in lines:
        ends = {el.get("source"), el.get("target")}
        note = next((notes[e] for e in ends if e in notes), None)
        shape = next((shapes[e] for e in ends if e in shapes), None)
        if note and shape:
            distances.append(_gap(_box(note), _extent(shape)))

    steps = []
    for el, p in paths:
        number = step_number(el)
        if number is not None and p:
            steps.append((number, (sum(x for x, _ in p) / len(p), sum(y for _, y in p) / len(p))))
    steps.sort(key=lambda s: s[0])

    by_id = {**shapes, **notes}
    outside = _outside_frames(shapes, notes, lines, els)
    undrawn = sum(1 for el in arrows + lines if not attached(el, by_id))
    m = {"undrawn": undrawn, "overlaps": overlaps, "through_shapes": through, "outside_frames": outside,
         "crossings": crossings,
         "arrow_length": round(sum(lengths)), "longest_arrow": round(max(lengths, default=0)),
         "note_distance": round(sum(distances)), "against_order": _against_order(steps)}
    m["cost"] = round(sum(WEIGHTS[k] * v for k, v in m.items()))
    return m


def main(argv=None):
    for path in (argv if argv is not None else sys.argv[1:]):
        print(json.dumps({"story": Path(path).name, **score(json.loads(Path(path).read_text(encoding="utf-8")))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
