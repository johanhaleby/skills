#!/usr/bin/env python3
"""Lay out an existing Egon.io story again, changing its geometry and nothing else.

Reads an Egon v3 `.egn`, draws it with story2egn's own layout, and writes the same
file back with new `x`, `y`, `width`, `height` and `waypoints`. Every other value,
the element ids and the element order stay as they were, so anything that links to
a step by its element id keeps working.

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
import sys
from pathlib import Path

import story2egn as S

ACTOR, WORK_OBJECT = "domainStory:actor", "domainStory:workObject"
ACTIVITY, CONNECTION = "domainStory:activity", "domainStory:connection"
GROUP, NOTE = "domainStory:group", "domainStory:textAnnotation"
PREPOSITIONS = {"about", "according", "after", "against", "along", "at", "based", "before", "by",
                "for", "from", "in", "into", "of", "on", "onto", "over", "through", "to",
                "together", "towards", "via", "with", "without"}
RELATION_VERBS = {"is", "are", "was", "were", "has", "have", "belongs", "owns", "contains",
                  "includes", "holds", "references", "refers", "describes", "becomes"}


def _number(el):
    """The sentence number, or None for an arrow that carries no number."""
    n = el.get("number")
    if n is None or isinstance(n, bool) or n == "":
        return None
    try:
        return int(n)
    except (TypeError, ValueError):
        return None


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
    if not isinstance(doc, dict) or not isinstance(doc.get("dst"), list):
        raise ValueError("not an Egon v3 story: expected an object with a 'dst' list")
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
        out, untouched = relayout(doc)
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: {args.story.name}: {exc}", file=sys.stderr)
        return 1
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
