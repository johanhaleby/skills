#!/usr/bin/env python3
"""Run with: python3 -m unittest test_story2egn -v"""
import functools
import itertools
import json
import re
import tempfile
import math
import unittest
import xml.dom.minidom
from unittest import mock
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

import story2egn as S

ICONS = json.loads(S.ICONS_PATH.read_text(encoding="utf-8"))
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
HUB_NOT_OPENER = Path(__file__).resolve().parent / "fixtures" / "hub-not-opener.story.json"

STORY = {
    "title": "Order coffee",
    "scope": {"granularity": "coarse-grained", "time": "AS-IS", "purity": "pure"},
    "description": "The typical case.",
    "actors": [
        {"name": "Customer", "icon": "Person"},
        {"name": "Barista", "icon": "Person"},
    ],
    "sentences": [
        {"n": 1, "from": "Customer", "verb": "orders",
         "object": {"name": "Coffee", "icon": "Dining", "id": "coffee"},
         "prep": "from", "to": "Barista"},
        {"n": 2, "from": "Barista", "verb": "serves",
         "object": {"name": "Cup", "icon": "Dining"}, "prep": "to", "to": "Customer",
         "note": "Only for drinking in."},
    ],
    "relations": [{"from": "coffee", "verb": "is paid by", "to": "Customer"}],
    "groups": [{"name": "Counter", "members": ["Barista"]}],
}

REPEATED_EXCHANGE = {
    "title": "Check parking spot availability",
    "actors": [
        {"name": "Driver", "icon": "Person"},
        {"name": "Platform", "icon": "System"},
    ],
    "sentences": [
        {"n": 1, "from": "Driver", "verb": "requests",
         "object": {"name": "Parking zone details", "icon": "Document"},
         "prep": "from", "to": "Platform"},
        {"n": 2, "from": "Platform", "verb": "returns",
         "object": {"name": "Unavailable parking spots", "icon": "Place"},
         "prep": "to", "to": "Driver"},
        {"n": 3, "from": "Driver", "verb": "requests",
         "object": {"name": "Parking spot claim", "icon": "Document"},
         "prep": "from", "to": "Platform"},
        {"n": 4, "from": "Platform", "verb": "rejects",
         "object": {"name": "Rejected parking spot claim", "icon": "Thumb-down"},
         "prep": "to", "to": "Driver"},
    ],
}


BRANCHED = {
    "title": "Cancel a parking spot allocation",
    "description": "What the system frees depends on which ticket was cancelled.",
    "actors": [
        {"name": "Parking system", "icon": "System"},
        {"name": "Renewal job", "icon": "System"},
        {"name": "Scheduling service", "icon": "System"},
    ],
    "sentences": [
        {"n": 4, "from": "Parking system", "verb": "cancels the occupation on",
         "object": {"name": "Allocation", "icon": "Place"},
         "note": "The claim's own ticket, so no notice period."},
        {"n": 5, "from": "Parking system", "verb": "announces",
         "object": {"name": "Occupation cancelled", "icon": "Document"},
         "prep": "to", "to": "Renewal job"},
        {"n": 6, "from": "Parking system", "verb": "cancels the reservation on",
         "object": {"name": "Allocation", "icon": "Place"},
         "note": "Any other purchase cause, so the spot winds down over its notice period."},
        {"n": 7, "from": "Parking system", "verb": "books",
         "object": {"name": "Notice period expiry", "icon": "Document"},
         "prep": "in", "to": "Scheduling service"},
    ],
}


def render(spec, formats=("egn.svg",)):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "story.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        written = S.generate(path, list(formats), d, with_date=False)
        return {p.name: p.read_text(encoding="utf-8") for p in written}


# Three arrows leave one actor close together, and the middle one carries a verb far longer
# than the arrow, so a verb centred on it reaches across to the arrow beside it.
FANNING_OUT = {
    "title": "Terminate a claim",
    "actors": [
        {"name": "Backoffice", "icon": "Desktop"},
        {"name": "Platform", "icon": "System"},
        {"name": "Driver account history", "icon": "Folder"},
    ],
    "sentences": [
        {"n": 1, "from": "Backoffice", "verb": "sends", "object": {"name": "Termination", "icon": "Gavel"},
         "prep": "to", "to": "Platform"},
        {"n": 2, "from": "Platform", "verb": "ends the occupation when the last bought ticket ends",
         "object": {"name": "Allocation", "icon": "Key"}},
        {"n": 3, "from": "Platform", "verb": "announces", "object": {"name": "Claim terminated", "icon": "Flag"},
         "prep": "to", "to": "Driver account history"},
        {"n": 3, "from": "Platform", "verb": "announces", "object": {"name": "Claim ended", "icon": "Info"}},
    ],
}


def model(spec):
    S.validate(spec, ICONS["icons"])
    nodes, edges, notes, groups = S.build(spec)
    S.place(nodes, edges, notes)
    return nodes, edges, notes, groups


def framed_story(actors, groups, steps=None):
    """A story in which each actor sends the next a work object, with the given frames."""
    steps = steps or [(a, f"Form {i}", "Document", b) for i, (a, b) in enumerate(zip(actors, actors[1:]), 1)]
    sentences = []
    for n, (src, obj, icon, dst) in enumerate(steps, 1):
        sentence = {"n": n, "from": src, "verb": "sends", "object": {"name": obj, "icon": icon}}
        if dst:
            sentence.update({"prep": "to", "to": dst})
        sentences.append(sentence)
    return {"title": "Framed", "actors": [{"name": a, "icon": "Person"} for a in actors],
            "sentences": sentences, "groups": groups}


def broken(**changes):
    spec = json.loads(json.dumps(STORY))
    spec.update(changes)
    return spec


def names_reported(spec):
    nodes, _, _, _ = model(spec)
    with redirect_stderr(StringIO()):
        return S.check_names(nodes, spec["title"])


def first_object_named(name):
    spec = json.loads(json.dumps(STORY))
    spec["sentences"][0]["object"]["name"] = name
    return names_reported(spec)


class WritesWhatEgonReads(unittest.TestCase):
    def test_envelope_matches_the_v3_format(self):
        nodes, edges, notes, groups = model(STORY)
        payload = S.build_egn(STORY, nodes, edges, notes, groups, ICONS)
        self.assertEqual(set(payload), {"domain", "dst"})
        self.assertEqual(payload["dst"][-1], {"version": "3.0.0"})
        self.assertIn("info", payload["dst"][-2])
        shapes = [e for e in payload["dst"] if str(e.get("type", "")).startswith(
            ("domainStory:actor", "domainStory:workObject"))]
        self.assertTrue(shapes)
        for shape in shapes:
            self.assertEqual(set(shape), {"type", "name", "id", "x", "y"})

    def test_every_activity_reference_resolves(self):
        # Egon drops activities whose endpoints are missing and calls the import broken.
        nodes, edges, notes, groups = model(STORY)
        payload = S.build_egn(STORY, nodes, edges, notes, groups, ICONS)
        ids = {e["id"] for e in payload["dst"] if "id" in e}
        links = [e for e in payload["dst"]
                 if e.get("type") in ("domainStory:activity", "domainStory:connection")]
        self.assertTrue(links)
        for link in links:
            self.assertIn(link["source"], ids)
            self.assertIn(link["target"], ids)

    def test_the_scope_reaches_the_description(self):
        self.assertTrue(S.description_of(STORY).startswith("AS-IS · coarse-grained · pure"))

    def test_groups_carry_a_box_and_no_children(self):
        nodes, edges, notes, groups = model(STORY)
        payload = S.build_egn(STORY, nodes, edges, notes, groups, ICONS)
        g = next(e for e in payload["dst"] if e.get("type") == "domainStory:group")
        self.assertEqual(set(g), {"type", "name", "id", "pickedColor", "x", "y", "width", "height"})

    def test_no_shape_outside_a_frame_has_its_centre_inside_it_and_its_notes_stay_in(self):
        specs = [EXAMPLES / "grouped-refund.story.json",
                 Path(__file__).resolve().parent / "fixtures" / "review-a-claim.story.json"]
        for path in specs:
            with self.subTest(story=path.name):
                nodes, edges, notes, groups = model(json.loads(path.read_text(encoding="utf-8")))
                self.assertTrue(groups)
                for name, members in groups:
                    mine = [n for n in notes if n.anchor in members]
                    x, y, w, h = S.frame_rect(members, mine, name)
                    for n in nodes.values():
                        if n not in members:
                            self.assertFalse(x <= n.cx <= x + w and y <= n.cy <= y + h,
                                             f"{n.name} sits inside the frame {name}")
                    for n in mine:
                        nx, ny, nw, nh = n.box
                        self.assertTrue(x <= nx and y <= ny and nx + nw <= x + w
                                        and ny + nh <= y + h, f"note on {n.anchor.name} is outside {name}")
                    self.assertGreaterEqual(w, len(name) * S.CHAR_W)

    def test_a_frame_with_a_name_wider_than_its_members_is_cleared_with_its_title(self):
        title = "Subdomain " + "x" * 50
        one = framed_story(["Ann", "Bob", "Cy", "Dee"], [{"name": title, "members": ["Ann"]}])
        two = framed_story(["Ann", "Bob", "Cy", "Dee"],
                           [{"name": "Subdomain " + "x" * 60, "members": ["Ann", "Bob"]},
                            {"name": "Subdomain " + "x" * 61, "members": ["Cy", "Dee"]}])
        for label, spec in (("one frame", one), ("two frames", two)):
            with self.subTest(story=label):
                nodes, edges, notes, groups = model(spec)
                rects = []
                for name, members in groups:
                    rects.append(S.frame_rect(members, [n for n in notes if n.anchor in members], name))
                    x, y, w, h = rects[-1]
                    for n in nodes.values():
                        if n not in members:
                            self.assertFalse(x <= n.cx <= x + w and y <= n.cy <= y + h,
                                             f"{n.name} sits inside the frame {name}")
                for a, b in itertools.combinations(rects, 2):
                    self.assertFalse(S._overlap(a, b, pad=0), "two frames overlap")

    def test_a_frame_whose_members_are_all_pinned_does_not_hold_a_free_frame_in_its_way(self):
        spec = framed_story(["Ann", "Bob", "Cy", "Dee"],
                            [{"name": "One", "members": ["Ann", "Bob"]},
                             {"name": "Two", "members": ["Cy", "Dee"]}])
        spec["actors"][2]["at"], spec["actors"][3]["at"] = [-1, -1], [-1, 0]
        nodes, edges, notes, groups = model(spec)
        rects = [S.frame_rect(members, [n for n in notes if n.anchor in members], name)
                 for name, members in groups]
        self.assertEqual([nodes["Cy"].pinned, nodes["Dee"].pinned], [[-1, -1], [-1, 0]])
        self.assertFalse(S._overlap(rects[0], rects[1], pad=0))

    def test_a_work_object_stepped_out_of_a_frame_does_not_land_on_another_shape(self):
        spec = framed_story(["Ann", "Bob"], [{"name": "Frame", "members": ["Bob", "Ann"]}], steps=[
            ("Bob", "Order0", "Document", "Ann"), ("Ann", "A long invoice name here1", "Thumb-down", "Bob"),
            ("Bob", "Order2", "Place", None), ("Bob", "Receipt3", "Document", "Ann")])
        nodes, edges, notes, groups = model(spec)
        for a, b in itertools.combinations(nodes.values(), 2):
            if (a.kind == "wo" and not a.pinned) or (b.kind == "wo" and not b.pinned):
                self.assertFalse(S._overlap(S._footprint(a), S._footprint(b), pad=0),
                                 f"{a.name} and {b.name} overlap")

    def test_two_overlapping_frames_held_by_pins_do_not_send_a_free_actor_far_away(self):
        spec = framed_story(["Ann", "Bob", "Cy", "Dee"],
                            [{"name": "One", "members": ["Ann", "Bob"]},
                             {"name": "Two", "members": ["Cy", "Dee"]}])
        for actor, cell in zip(spec["actors"], ([0, 0], [1, 0], None, [-1, 0])):
            if cell:
                actor["at"] = cell
        nodes, edges, notes, groups = model(spec)
        for n in nodes.values():
            self.assertLess(max(abs(n.cx), abs(n.cy)), 2000, f"{n.name} was pushed away to {(n.cx, n.cy)}")

    def test_an_actor_stepped_out_of_a_fully_pinned_frame_does_not_land_on_another_actor(self):
        spec = framed_story(["Ann", "Bob", "Cy", "Dee"], [{"name": "One", "members": ["Ann", "Bob"]}])
        for actor, cell in zip(spec["actors"], ([1, 0], [-1, 1], None, [0, 2])):
            if cell:
                actor["at"] = cell
        nodes, edges, notes, groups = model(spec)
        for a, b in itertools.combinations(nodes.values(), 2):
            self.assertFalse(S._overlap(a.box, b.box, pad=0), f"{a.name} and {b.name} overlap")

    def assert_no_stranger_inside_a_frame(self, spec):
        nodes, edges, notes, groups = model(spec)
        for key, members in S._frames(nodes).items():
            x, y, w, h = S.frame_rect(members, [n for n in notes if n.anchor in members], members[0].frame_name)
            for n in nodes.values():
                if n.frame != key:
                    self.assertFalse(x < n.cx < x + w and y < n.cy < y + h,
                                     f"{n.name} sits inside the frame {members[0].frame_name}")

    def test_a_stranger_in_a_pinned_frame_steps_out_by_another_side_when_the_nearest_is_blocked(self):
        spec = framed_story(["Ann", "Bob", "Cy", "Dee"], [{"name": "One", "members": ["Cy"]}])
        spec["actors"][2]["at"] = [-2, -1]
        self.assert_no_stranger_inside_a_frame(spec)

    def test_a_move_by_one_frame_lets_another_clear_a_stranger_it_could_not_before(self):
        spec = framed_story(["Ann", "Bob", "Cy", "Dee"],
                            [{"name": "One", "members": ["Ann", "Dee"]}, {"name": "Two", "members": ["Bob"]}])
        for actor, cell in zip(spec["actors"], ([-2, 2], [-1, 1], [-1, 0], None)):
            if cell:
                actor["at"] = cell
        self.assert_no_stranger_inside_a_frame(spec)

    def test_a_stranger_does_not_step_out_of_a_frame_into_the_clearance_of_another(self):
        spec = framed_story(["Ann", "Bob", "Cy", "Dee"],
                            [{"name": "FR0", "members": ["Ann", "Bob"]}, {"name": "FR1", "members": ["Dee", "Cy"]}])
        for actor, cell in zip(spec["actors"], ([-3, 1], None, None, [-2, -3])):
            if cell:
                actor["at"] = cell
        self.assert_no_stranger_inside_a_frame(spec)

    def test_a_frame_move_too_small_to_show_does_not_spend_the_rounds_clearing_a_stranger(self):
        spec = framed_story(["Ann", "Bob", "Cy", "Dee"],
                            [{"name": "FR0", "members": ["Ann", "Dee"]}, {"name": "FR1", "members": ["Cy", "Bob"]}])
        for actor, cell in zip(spec["actors"], (None, [1, 2], None, [-3, 3])):
            if cell:
                actor["at"] = cell
        self.assert_no_stranger_inside_a_frame(spec)

    def test_two_frames_that_overlap_part_by_whichever_side_a_frame_can_move(self):
        spec = framed_story(["A", "B", "C", "D", "E"],
                            [{"name": "FR0", "members": ["A", "C"]}, {"name": "FR1", "members": ["B", "D", "E"]}])
        for actor, cell in zip(spec["actors"], ([-2, -3], [-3, 0], None, None, None)):
            if cell:
                actor["at"] = cell
        nodes, edges, notes, groups = model(spec)
        rects = [S.frame_rect(members, [n for n in notes if n.anchor in members], name) for name, members in groups]
        self.assertFalse(S._overlap(rects[0], rects[1], pad=0), f"frames {rects[0]} and {rects[1]} overlap")

    def test_a_stranger_exit_that_ends_inside_a_neighbouring_frame_continues_past_it(self):
        n, blocker = (S.Node(k, "wo", k, "Document") for k in ("n", "blocker"))
        wall = (100, -500, 200, 1000)
        nodes = {"n": n, "blocker": blocker}
        blocker.cx, blocker.cy = 5000, 5000
        x, y, w, h = S._footprint(n)
        self.assertFalse(S._free_at(n, 150, 0, nodes, [wall]))
        dx, dy = S._landing(n, 150, 0, nodes, [wall])
        self.assertTrue(dx > 150 and dy == 0)
        self.assertFalse(S._overlap((x + dx, y, w, h), wall, pad=S.FRAME_GAP))
        self.assertTrue(S._free_at(n, dx, dy, nodes, [wall]))
        blocker.cx, blocker.cy = n.cx + dx, n.cy
        self.assertIsNone(S._landing(n, 150, 0, nodes, [wall]))

    def test_frame_moves_are_kept_only_while_total_frame_trouble_falls(self):
        spec = framed_story(["A", "B", "C", "D", "E", "F"], [{"name": "FR", "members": ["A", "D", "F"]}])
        for actor, cell in zip(spec["actors"], (None, None, [-1, 2], None, [3, 0], [0, 1])):
            if cell:
                actor["at"] = cell
        nodes, edges, notes, groups = model(spec)
        (name, members), = groups
        x, y, w, h = S.frame_rect(members, [n for n in notes if n.anchor in members], name)
        for n in nodes.values():
            if n not in members:
                self.assertFalse(S._overlap(S._footprint(n), (x, y, w, h), pad=0),
                                 f"{n.name} overlaps the frame {name}")

    def test_a_frame_shove_stops_before_it_lays_a_member_on_a_pinned_neighbour(self):
        spec = framed_story(["A", "B", "C"], [{"name": "FR", "members": ["A", "B"]}])
        spec["actors"][1]["at"] = [2, 0]
        nodes, edges, notes, groups = model(spec)
        for a, b in itertools.combinations(nodes.values(), 2):
            self.assertFalse(S._overlap(a.box, b.box, pad=0), f"{a.name} and {b.name} overlap")

    def test_two_frames_pushed_at_each_other_leave_no_two_shapes_overlapping(self):
        spec = framed_story(list("ABCD"), [{"name": "One", "members": ["A", "B"]}, {"name": "Two", "members": ["C", "D"]}])
        spec["actors"][0]["at"] = [0, 0]
        spec["actors"][3]["at"] = [0, -2]
        nodes, edges, notes, groups = model(spec)
        for a, b in itertools.combinations(nodes.values(), 2):
            self.assertFalse(S._overlap(a.box, b.box, pad=0), f"{a.name} and {b.name} overlap")

    def test_frames_cleared_past_an_actor_leave_no_two_shapes_overlapping(self):
        spec = framed_story(list("ABCD"), [{"name": "One", "members": ["B", "C"]}, {"name": "Two", "members": ["A", "D"]}])
        spec["actors"][2]["at"] = [-1, 0]
        spec["actors"][3]["at"] = [0, 0]
        nodes, edges, notes, groups = model(spec)
        for a, b in itertools.combinations(nodes.values(), 2):
            self.assertFalse(S._overlap(a.box, b.box, pad=0), f"{a.name} and {b.name} overlap")

    def test_a_frame_in_a_chain_of_seven_is_cleared_of_every_work_object(self):
        spec = framed_story(list("ABCDEFG"), [{"name": "FR", "members": list("BCDEF")}])
        self.assert_no_stranger_inside_a_frame(spec)

    def test_a_stranger_takes_the_exit_that_ends_nearest_not_the_side_that_starts_nearest(self):
        mia = S.Node("mia", "actor", "Mia", "Person", pinned=True)
        gus = S.Node("gus", "actor", "Gus", "Person", pinned=True)
        mia.frame, mia.frame_name = "near", "Near"
        gus.frame, gus.frame_name = "wall", "w" * 400
        form = S.Node("form", "wo", "Form", "Document")
        nodes = {"mia": mia, "gus": gus, "form": form}
        near = S.frame_rect([mia], name=mia.frame_name)
        wall = S.frame_rect([gus], name=gus.frame_name)
        gus.cx += near[0] - 30 - (wall[0] + wall[2])
        form.cx, form.cy = near[0] + 10 + S._footprint(form)[2] / 2, mia.cy
        S._clear_frames(nodes)
        self.assertLess(abs(form.cx - mia.cx) + abs(form.cy - mia.cy), 400)

    def test_a_landing_beside_a_wall_clears_it_when_the_exact_gap_would_round_onto_it(self):
        n = S.Node("n", "wo", "n", "Document")
        n.cx = -39.8
        wall = (10.936, -438.0, 110.166, 1000)
        x, y, w, h = S._footprint(n)
        self.assertTrue(S._overlap((x + (wall[0] + wall[2] + S.FRAME_GAP - x), y, w, h), wall, pad=S.FRAME_GAP))
        move = S._landing(n, 1, 0, {"n": n}, [wall])
        self.assertIsNotNone(move)
        self.assertFalse(S._overlap((x + move[0], y + move[1], w, h), wall, pad=S.FRAME_GAP))

    def test_the_canvas_holds_a_frame_whose_name_is_wider_than_everything_in_it(self):
        spec = framed_story(["Ann"], [{"name": "Subdomain " + "x" * 90, "members": ["Ann"]}],
                            steps=[("Ann", "Form", "Document", None)])
        nodes, edges, notes, groups = model(spec)
        name, members = groups[0]
        x, y, w, h = S.frame_rect(members, [n for n in notes if n.anchor in members], name)
        svg = S.render_svg(spec, nodes, edges, notes, groups, ICONS)
        vx, vy, vw, vh = (float(v) for v in re.search(r'<svg[^>]*viewBox="([^"]+)"', svg).group(1).split())
        self.assertTrue(vx <= x and vy <= y and x + w <= vx + vw and y + h <= vy + vh,
                        f"frame {(x, y, w, h)} is outside the viewBox {(vx, vy, vw, vh)}")

    def test_the_icon_set_travels_with_the_file(self):
        nodes, edges, notes, groups = model(STORY)
        domain = S.build_egn(STORY, nodes, edges, notes, groups, ICONS)["domain"]
        self.assertIn("Dining", domain["workObjects"])
        self.assertIn("Person", domain["actors"])
        for name in ICONS["defaultWorkObjects"]:
            self.assertIn(name, domain["workObjects"])


# A CLI flag such as --share puts a double hyphen in a story, and an XML comment may not
# hold one. The note also names the markers Egon cuts the embedded story at.
DASHES = json.loads(json.dumps(STORY))
DASHES["description"] = "Run with --share, end with --quit-"
DASHES["sentences"][0]["object"]["name"] = "Coffee--decaf"
DASHES["sentences"][1]["note"] = "Pass --quit to stop; ---- or </DST> --> <!-- x"


def egon_import(svg):
    """A port of Egon's extractJsonFromSvgComment followed by its JSON.parse."""
    text = svg.replace("––", "--").replace("%3C", "<").replace("%3E", ">")
    body = text[:text.index("</DST>")][text.index("<DST>"):].replace("<DST>", "", 1)
    while "<!--" in body or "-->" in body:
        body = body.replace("<!--", "", 1).replace("-->", "", 1)
    return json.loads(body)


def texts_of(payload):
    return {e.get("text") or e.get("name") or e.get("info") for e in payload["dst"]}


class SurvivesDoubleHyphens(unittest.TestCase):
    def svg(self):
        return render(DASHES)["Order coffee.egn.svg"]

    def test_the_egn_svg_is_well_formed_xml(self):
        xml.dom.minidom.parseString(self.svg())

    def test_the_comment_holds_no_double_hyphen(self):
        svg = self.svg()
        body = svg[svg.index("<!--") + 4:svg.rindex("-->")]
        self.assertEqual([], re.findall(r".{0,15}--.{0,15}", body))
        # A comment may not end in "-" either, which the closing "</DST> " rules out.
        self.assertFalse(body.endswith("-"))

    def test_egon_reads_the_text_back_unchanged(self):
        texts = texts_of(egon_import(self.svg()))
        self.assertIn("Coffee--decaf", texts)
        self.assertIn(DASHES["sentences"][1]["note"], texts)

    def test_egn2spec_reads_the_text_back_unchanged(self):
        import egn2spec
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Order coffee.egn.svg"
            path.write_text(self.svg(), encoding="utf-8")
            spec, _ = egn2spec.convert(path)
        self.assertEqual(DASHES["description"], spec["description"])
        self.assertEqual("Coffee--decaf", spec["sentences"][0]["object"]["name"])
        self.assertEqual(DASHES["sentences"][1]["note"], spec["sentences"][1]["note"])


class MarksWhatChanged(unittest.TestCase):
    def marked(self):
        spec = json.loads(json.dumps(STORY))
        spec["sentences"][1]["changed"] = True
        return spec

    def test_the_egn_colours_only_the_marked_sentence(self):
        spec = self.marked()
        nodes, edges, notes, groups = model(spec)
        payload = S.build_egn(spec, nodes, edges, notes, groups, ICONS)
        coloured = [e for e in payload["dst"]
                    if isinstance(e, dict) and e.get("pickedColor") == S.ACCENT_EGN]
        # The work object of sentence 2, plus both of its arrows.
        self.assertEqual(sorted(e.get("name") for e in coloured), ["Cup", "serves", "to"])

    def test_egon_wants_eight_hex_digits(self):
        # Verified against WPS/egon.io-examples metropolis-1b-cinema-coarsegrained-colored.egn
        self.assertRegex(S.ACCENT_EGN, r"^#[0-9a-f]{8}$")

    def test_an_unmarked_story_carries_no_colour(self):
        nodes, edges, notes, groups = model(STORY)
        payload = S.build_egn(STORY, nodes, edges, notes, groups, ICONS)
        self.assertEqual([e for e in payload["dst"]
                          if isinstance(e, dict) and e.get("pickedColor") == S.ACCENT_EGN], [])

    def test_the_legend_appears_only_when_something_is_marked(self):
        self.assertIn("Highlighted:", render(self.marked())["Order coffee.egn.svg"])
        self.assertNotIn("Highlighted:", render(STORY)["Order coffee.egn.svg"])

    def test_an_unmarked_story_defines_no_accent_arrowhead(self):
        # Adding the marker unconditionally rewrote every committed example for nothing.
        self.assertNotIn("tip-accent", render(STORY)["Order coffee.egn.svg"])
        self.assertIn("tip-accent", render(self.marked())["Order coffee.egn.svg"])


class IsReproducible(unittest.TestCase):
    def test_rendering_twice_gives_the_same_bytes(self):
        self.assertEqual(render(STORY), render(STORY))

    def test_ids_are_positional_not_random(self):
        nodes, edges, notes, groups = model(STORY)
        payload = S.build_egn(STORY, nodes, edges, notes, groups, ICONS)
        self.assertEqual([e["id"] for e in payload["dst"] if "id" in e][:2],
                         ["shape_0001", "shape_0002"])


class RefusesBadSpecs(unittest.TestCase):
    def assert_rejected(self, spec, needle):
        with self.assertRaises(S.SpecError) as caught:
            S.validate(spec, ICONS["icons"])
        self.assertIn(needle, str(caught.exception))

    def test_undeclared_actor(self):
        spec = broken()
        spec["sentences"][0]["to"] = "Manager"
        self.assert_rejected(spec, "Manager")

    def test_unknown_icon(self):
        spec = broken()
        spec["sentences"][0]["object"]["icon"] = "Unicorn"
        self.assert_rejected(spec, "Unicorn")

    def test_a_work_object_drawn_with_an_actors_icon(self):
        spec = broken()
        spec["sentences"][0]["object"]["icon"] = "Person"
        self.assert_rejected(spec, "Person")

    def test_the_message_names_the_actor_already_wearing_the_icon(self):
        spec = broken()
        spec["sentences"][0]["object"]["icon"] = "Person"
        self.assert_rejected(spec, "Customer")

    def test_two_actors_may_share_one_icon(self):
        # The check must not leak into the actor loop, where one icon says nothing.
        spec = broken(actors=[{"name": "Customer", "icon": "Person"},
                              {"name": "Barista", "icon": "Person"}])
        S.validate(spec, ICONS["icons"])

    def test_two_work_objects_may_share_one_icon(self):
        # Two activities on one kind of thing, which is what the notation draws all the time.
        # The actors take distinct icons of their own, so only the work object rule is under test.
        spec = broken(actors=[{"name": "Customer", "icon": "Person"},
                              {"name": "Barista", "icon": "Group"}])
        for sentence in spec["sentences"]:
            sentence["object"]["icon"] = "Receipt"
        S.validate(spec, ICONS["icons"])

    def test_a_work_object_may_use_an_actor_icon_no_actor_holds(self):
        # The rule is per story. Tightening it to a global actor set would refuse four examples.
        spec = broken(actors=[{"name": "Till", "icon": "System"}], relations=[], groups=[])
        spec["sentences"] = [{"n": 1, "from": "Till", "verb": "seats",
                              "object": {"name": "Guest", "icon": "Person"}}]
        S.validate(spec, ICONS["icons"])

    def test_a_chain_on_a_sentence_without_an_object(self):
        spec = broken()
        del spec["sentences"][0]["object"]
        spec["sentences"][0]["chain"] = [{"prep": "based on", "object": {"name": "Rate card", "icon": "Folder"}}]
        self.assert_rejected(spec, "chain")

    def test_a_chain_hop_without_an_object(self):
        spec = broken()
        spec["sentences"][0]["chain"] = [{"prep": "based on"}]
        self.assert_rejected(spec, "hop")

    def test_a_misspelled_chain_hop_field(self):
        spec = broken()
        spec["sentences"][0]["chain"] = [{"verb": "based on", "object": {"name": "Rate card", "icon": "Folder"}}]
        self.assert_rejected(spec, "'verb'")

    def test_a_chain_hop_drawn_with_an_actors_icon(self):
        spec = broken()
        spec["sentences"][0]["chain"] = [{"prep": "based on", "object": {"name": "Rate card", "icon": "Person"}}]
        self.assert_rejected(spec, "Person")

    def test_a_chain_hop_id_already_used_by_another_work_object(self):
        spec = broken()
        spec["sentences"][0]["chain"] = [{"prep": "based on",
                                         "object": {"name": "Rate card", "icon": "Folder", "id": "coffee"}}]
        self.assert_rejected(spec, "coffee")

    def test_dangling_group_member(self):
        self.assert_rejected(broken(groups=[{"name": "X", "members": ["Nobody"]}]), "Nobody")

    def test_relation_to_an_unaddressable_work_object(self):
        # Work objects are per-sentence shapes, so only an explicit id can be referenced.
        self.assert_rejected(broken(relations=[{"from": "Cup", "to": "Customer"}]), "Cup")

    def test_actor_declared_twice(self):
        spec = broken()
        spec["actors"].append({"name": "Customer", "icon": "Person"})
        self.assert_rejected(spec, "declared twice")

    def test_actor_never_used(self):
        spec = broken()
        spec["actors"].append({"name": "Manager", "icon": "Person"})
        self.assert_rejected(spec, "never used")

    def test_a_top_level_field_the_generator_never_reads(self):
        # A notes list at the top reads like a real field and draws nothing.
        self.assert_rejected(broken(notes=[{"on": "Cup", "text": "Refilled once."}]), "'notes'")

    def test_a_misspelled_sentence_field(self):
        spec = broken()
        spec["sentences"][0]["annotation"] = "Only on weekdays."
        self.assert_rejected(spec, "'annotation'")

    def test_a_misspelled_work_object_field(self):
        spec = broken()
        spec["sentences"][0]["object"]["label"] = "Coffee"
        self.assert_rejected(spec, "'label'")

    def test_a_misspelled_actor_field(self):
        spec = broken()
        spec["actors"][0]["comment"] = "Regular."
        self.assert_rejected(spec, "'comment'")

    def test_a_misspelled_scope_field(self):
        spec = broken()
        spec["scope"]["detail"] = "coarse"
        self.assert_rejected(spec, "'detail'")

    def test_the_message_names_what_would_have_been_accepted(self):
        self.assert_rejected(broken(notes=[]), "sentences")


class OpensOnTheLeft(unittest.TestCase):
    """Sequence is carried by the numbers, but the eye still starts on the left."""

    def test_the_actor_who_speaks_first_sits_left_of_the_protagonist(self):
        nodes, _, _, _ = model(REPEATED_EXCHANGE)
        self.assertLess(nodes["Driver"].cx, nodes["Platform"].cx)

    def test_the_opening_sentence_runs_towards_the_middle(self):
        nodes, edges, _, _ = model(REPEATED_EXCHANGE)
        first = next(e for e in edges if e.number == 1)
        self.assertLess(first.src.cx, first.dst.cx)

    def test_later_actors_do_not_take_the_opening_position(self):
        # Platform touches every work object, so it is the protagonist and holds the middle.
        spec = json.loads(json.dumps(REPEATED_EXCHANGE))
        spec["actors"].append({"name": "Parking spot owner", "icon": "Person"})
        spec["sentences"].append(
            {"n": 5, "from": "Parking spot owner", "verb": "closes",
             "object": {"name": "Parking zone", "icon": "Place"}, "prep": "in", "to": "Platform"})
        nodes, _, _, _ = model(spec)
        self.assertLess(nodes["Driver"].cx, nodes["Parking spot owner"].cx)


class KeepsTheTitleBlockInside(unittest.TestCase):
    """The title block is drawn, not laid out, so it has to be measured on purpose."""

    LONG = ("The settled two-step alternative when an administrator needs to remove a "
            "parking spot with an outstanding offer. This story is derived from the "
            "approved removal decision and the reviewed plan, not from a domain workshop.")

    def head(self, spec):
        svg = next(iter(render(spec, formats=("svg",)).values()))
        box = re.search(r'viewBox="(-?\d+) (-?\d+) (\d+) (\d+)"', svg)
        left, width = int(box.group(1)), int(box.group(3))
        rows = re.findall(r'<text x="(-?\d+)" y="-?\d+" font-size="13" '
                          r'fill="#6b6b6b">([^<]*)</text>', svg)
        return left + width, rows

    def test_a_long_description_stays_inside_the_canvas(self):
        right, rows = self.head(broken(description=self.LONG))
        self.assertTrue(rows)
        for x, line in rows:
            # The band keeps 13px while the drawing's type grew, so it is measured
            # with its own advance rather than the drawing's.
            self.assertLessEqual(int(x) + len(line) * S.BAND_CHAR_W, right, line)

    def test_a_long_description_keeps_every_word(self):
        _, rows = self.head(broken(description=self.LONG))
        self.assertEqual(" ".join(line for _, line in rows), self.LONG)

    def test_the_band_grows_instead_of_the_canvas(self):
        plain = next(iter(render(broken(description="Short.")).values()))
        long = next(iter(render(broken(description=self.LONG)).values()))
        widths = [int(re.search(r'viewBox="-?\d+ -?\d+ (\d+) (\d+)"', s).group(1))
                  for s in (plain, long)]
        heights = [int(re.search(r'viewBox="-?\d+ -?\d+ (\d+) (\d+)"', s).group(2))
                   for s in (plain, long)]
        self.assertEqual(widths[0], widths[1])
        self.assertGreater(heights[1], heights[0])


LOST_ORDER = json.loads((Path(__file__).resolve().parent / "fixtures" / "lost-order.story.json").read_text())


def by_name(nodes, name):
    return next(n for n in nodes.values() if n.name == name)


class KeepsEdgesShortAndOffTheNames(unittest.TestCase):
    """A hub with a fan of listeners once seated one listener across the board from the
    work object it sends to, and let arrows run through the names under the icons."""

    def lengths(self, nodes, edges):
        out = {}
        for e in edges:
            pts = S.sample(e.path)
            run = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
            out[(e.src.name, e.dst.name)] = (run, math.hypot(e.src.cx - e.dst.cx, e.src.cy - e.dst.cy))
        return out

    def test_the_fixture_has_no_detour_and_no_edge_through_a_name_or_shape(self):
        nodes, edges, notes, _ = model(LOST_ORDER)
        found = S.check_geometry(nodes, edges, notes, "t", quiet=True)
        self.assertEqual([w for w in found if "detour" in w or " crosses " in w], [])

    def test_no_edge_is_much_longer_than_the_distance_it_connects(self):
        nodes, edges, _, _ = model(LOST_ORDER)
        for pair, (run, straight) in self.lengths(nodes, edges).items():
            self.assertLessEqual(run, 1.15 * straight + 60, pair)

    def test_a_connected_actor_is_not_seated_across_the_board(self):
        nodes, _, _, _ = model(LOST_ORDER)
        board = max(math.hypot(a.cx - b.cx, a.cy - b.cy) for a in nodes.values() for b in nodes.values())
        relay, notice = by_name(nodes, "Mail relay"), by_name(nodes, "Notice")
        self.assertLess(math.hypot(relay.cx - notice.cx, relay.cy - notice.cy), 0.6 * board)

    def test_check_geometry_flags_a_detour(self):
        nodes, edges, notes, _ = model(LOST_ORDER)
        e = next(e for e in edges if (e.src.name, e.dst.name) == ("Mail relay", "Notice"))
        e.path = S._bow(e, 1, 2.3)
        found = S.check_geometry(nodes, edges, notes, "t", quiet=True)
        self.assertTrue(any("detour" in w and "Mail relay" in w for w in found), found)

    def test_check_geometry_flags_an_edge_through_a_name(self):
        nodes, edges, notes, _ = model(LOST_ORDER)
        e = next(e for e in edges if e.src.name == "Hub" and e.dst.name == "Standing order")
        below = by_name(nodes, "Standing order")
        e.path = ("line", (below.cx, below.cy + 90), (below.cx, below.cy))
        found = S.check_geometry(nodes, edges, notes, "t", quiet=True)
        self.assertTrue(any("crosses label 'Standing order'" in w for w in found), found)

    def test_an_edge_leaving_a_work_object_starts_below_its_name(self):
        nodes, edges, _, _ = model(LOST_ORDER)
        for e in edges:
            for n, at in ((e.src, S.sample(e.path)[0]), (e.dst, S.sample(e.path)[-1])):
                bx, by, bw, bh = n.text_box
                self.assertFalse(bx < at[0] < bx + bw and by < at[1] < by + bh, (e.src.name, n.name))


class KeepsTheDrawingLegible(unittest.TestCase):
    # The one example placement cannot rescue is the oversized one, whose ring is crowded
    # enough that an object stays nearer a stranger wherever it is put. That is the story
    # being too big rather than the placement being wrong, and "Grant a building permit" is
    # 20 sentences where the skill says split at fifteen. Counted rather than skipped, so
    # either fixing it or making it worse shows up here. Seating the cast in reading order
    # took it from two to one.
    MISATTRIBUTED = {"oversized.story.json": 1}

    def test_nothing_overlaps_in_the_examples(self):
        here = Path(__file__).resolve().parent.parent / "examples"
        for spec_file in sorted(here.glob("*.story.json")):
            with self.subTest(story=spec_file.name):
                spec = S.load_spec(spec_file)
                nodes, edges, notes, groups = model(spec)
                found = S.check_geometry(nodes, edges, notes, spec["title"])
                known = [w for w in found if "which is not in its sentence" in w]
                self.assertEqual([w for w in found if w not in known], [])
                self.assertEqual(len(known), self.MISATTRIBUTED.get(spec_file.name, 0))

    def test_a_label_never_lands_on_a_foreign_shape(self):
        nodes, edges, notes, _ = model(STORY)
        for e in edges:
            if not e.label:
                continue
            box = S._verb_box(e)
            for n in nodes.values():
                if n is e.src or n is e.dst:
                    continue
                self.assertFalse(S._overlap(box, n.box, pad=0),
                                 f"{e.label!r} sits on {n.name!r}")

    def test_a_long_verb_sits_beside_its_arrow_rather_than_across_a_sibling(self):
        nodes, edges, notes, _ = model(FANNING_OUT)
        long_verb = next(e for e in edges if e.label.startswith("ends the occupation"))

        crossing = [o.label for o in edges
                    if o is not long_verb and S._crosses_box(S._verb_box(long_verb), S.sample(o.path))]

        self.assertEqual(crossing, [])
        self.assertFalse(any("is crossed by the arrow" in w
                             for w in S.check_geometry(nodes, edges, notes, FANNING_OUT["title"])))

    def test_a_verb_is_measured_from_a_point_its_text_covers(self):
        nodes, edges, _, _ = model(FANNING_OUT)
        long_verb = next(e for e in edges if e.label.startswith("ends the occupation"))
        (x, y), (bx, by, bw, bh) = long_verb.label_at, long_verb.label_box
        own = S._near_path(x, y, S.sample(long_verb.path))
        nearest_other = min(S._near_path(x, y, S.sample(o.path)) for o in edges if o is not long_verb)

        self.assertTrue(bx <= x <= bx + bw and by <= y <= by + bh + 4, (x, y, long_verb.label_box))
        self.assertGreater(nearest_other - own, S.OWN_ARROW_MARGIN)

    def test_a_verb_crossed_by_another_arrow_is_reported(self):
        nodes, edges, notes, _ = model(FANNING_OUT)
        ends, announces = (next(e for e in edges if e.label.startswith(v))
                           for v in ("ends the occupation", "announces"))
        (x1, y1), (x2, y2) = S.sample(announces.path)[0], S.sample(announces.path)[-1]
        _, _, w, h = ends.label_box
        ends.label_box = ((x1 + x2) / 2 - w / 2, (y1 + y2) / 2 - h / 2, w, h)

        with redirect_stderr(StringIO()):
            warnings = S.check_geometry(nodes, edges, notes, FANNING_OUT["title"])

        self.assertTrue(any(w.startswith("verb 'ends the occupation") and "is crossed by the arrow" in w
                            for w in warnings), warnings)

    def test_repeated_exchanges_between_two_actors_do_not_cross(self):
        nodes, edges, notes, _ = model(REPEATED_EXCHANGE)

        crossings = [(one, two) for i, one in enumerate(edges)
                     for two in edges[i + 1:] if S._paths_cross(one, two)]

        self.assertEqual(crossings, [])
        self.assertEqual(S.check_geometry(nodes, edges, notes, REPEATED_EXCHANGE["title"]), [])

    def test_a_pin_that_introduces_an_arrow_crossing_is_reported(self):
        spec = json.loads(json.dumps(REPEATED_EXCHANGE))
        for sentence, at in zip(spec["sentences"], ((-1, -2), (1, -1), (-1, 1), (1, 2))):
            sentence["object"]["at"] = at
        nodes, edges, notes, _ = model(spec)

        with redirect_stderr(StringIO()):
            warnings = S.check_geometry(nodes, edges, notes, spec["title"])

        self.assertTrue(any("pinned layout" in warning for warning in warnings))

    def test_a_note_never_covers_the_name_of_the_object_it_is_tied_to(self):
        spec = {
            "title": "Count parking spots",
            "actors": [
                {"name": "Parking (platform)", "icon": "System"},
                {"name": "Metrics collector", "icon": "System"},
                {"name": "Graphite", "icon": "System"},
            ],
            "sentences": [
                {"n": 1, "from": "Parking (platform)", "verb": "publishes",
                 "object": {"name": "Parking spot event", "icon": "Email"},
                 "prep": "to", "to": "Metrics collector",
                 "note": "Created, Deleted, Occupied, Vacated or OccupationCanceled, on the "
                         "tracing exchange. The binding is unchanged."},
                {"n": 2, "from": "Metrics collector", "verb": "reports each minute's",
                 "object": {"name": "Spot change counts", "icon": "Assessment"},
                 "prep": "to", "to": "Graphite",
                 "note": "Added, removed, taken into use and freed, in total and per parking "
                         "zone (metrics.kpi.parking_spots.*). Created counts as added, Deleted "
                         "as removed, Occupied as taken into use, and Vacated or "
                         "OccupationCanceled as freed."},
            ],
        }
        nodes, edges, notes, _ = model(spec)

        for note in notes:
            for n in nodes.values():
                self.assertFalse(S._overlap(note.box, n.label_box, pad=0),
                                 f"{note.name} covers the name {n.name!r}")


class SaysWhenANameIsCut(unittest.TestCase):
    LONG = "Subscription and the parking it follows"

    def named(self, name):
        return first_object_named(name)

    def test_a_work_object_the_picture_cannot_show_in_full_is_reported(self):
        self.assertTrue(any(self.LONG in warning for warning in self.named(self.LONG)))

    def test_the_warning_shows_what_the_reader_will_actually_see(self):
        self.assertIn("Subscription and the parking it…", self.named(self.LONG)[0])

    def test_the_warning_says_which_kind_of_shape_it_is(self):
        self.assertIn("work object", self.named(self.LONG)[0])

    def test_an_actor_is_reported_as_an_actor(self):
        long_actor = "Customer standing at the counter downstairs"
        spec = json.loads(json.dumps(STORY))
        spec["actors"][0]["name"] = long_actor
        spec["sentences"][0]["from"] = long_actor
        spec["sentences"][1]["to"] = long_actor
        spec["relations"][0]["to"] = long_actor
        nodes, _, _, _ = model(spec)

        with redirect_stderr(StringIO()):
            warnings = S.check_names(nodes, spec["title"])

        self.assertTrue(any(warning.startswith("actor ") for warning in warnings))

    def test_a_name_that_fits_is_not_reported(self):
        self.assertEqual([], self.named("Coffee"))

    def test_an_ellipsis_the_author_wrote_is_not_mistaken_for_a_cut(self):
        # Compared against the unlimited wrap rather than a trailing ellipsis, so a
        # name carrying one of its own still reads as complete.
        self.assertEqual([], self.named("Waiting…"))

    def test_renaming_the_work_object_clears_the_warning(self):
        self.assertEqual([], self.named("Subscription"))


class SaysWhenAShapeSharesAName(unittest.TestCase):
    """A domain may call a role and a thing by one noun, so this is worth saying and
    not worth refusing. The glyph and the position still tell the two shapes apart."""

    def named(self, name):
        return first_object_named(name)

    def test_a_work_object_with_an_actors_name_is_reported(self):
        self.assertTrue(any("Customer" in warning for warning in self.named("Customer")))

    def test_it_is_a_warning_and_not_a_refusal(self):
        spec = json.loads(json.dumps(STORY))
        spec["sentences"][0]["object"]["name"] = "Customer"
        S.validate(spec, ICONS["icons"])

    def test_a_distinct_name_is_not_reported(self):
        self.assertEqual([], self.named("Coffee"))

    def test_the_same_name_in_two_sentences_is_reported_once(self):
        # A work object is redrawn per activity, so the repeat is the normal case.
        spec = json.loads(json.dumps(STORY))
        for sentence in spec["sentences"]:
            sentence["object"]["name"] = "Customer"

        self.assertEqual(1, len(dict.fromkeys(names_reported(spec))))


class CountsArrowsThatCrossAwayFromTheirSharedShape(unittest.TestCase):
    """Two arrows out of one hub meet at its shape, which is no crossing, but a bowed one
    can swing over its neighbour further out."""

    def arrows(self, second):
        hub, one, two = (S.Node(k, "actor", k, "Person") for k in ("hub", "one", "two"))
        one.cx, one.cy, two.cx, two.cy = 0, 400, 100, 500
        first = S.Edge(hub, one)
        first.path = ("line", (0, 0), (0, 400))
        other = S.Edge(hub, two)
        other.path = second
        return first, other

    def test_a_bowed_arrow_swinging_over_its_neighbour_far_from_the_hub_crosses_it(self):
        bowed = ("cubic", (0, 0), (300, 100), (-300, 300), (100, 500))

        self.assertTrue(S._paths_cross(*self.arrows(bowed)))

    def test_two_arrows_crossing_in_open_space_beside_the_hub_cross(self):
        # Right of the icon and clear of the name, so it is a crossing however close to the hub.
        hub, one, two = (S.Node(k, "actor", k, "Person") for k in ("hub", "one", "two"))
        first, other = S.Edge(hub, one), S.Edge(hub, two)
        first.path = ("line", (45, 0), (300, 0))
        other.path = ("cubic", (45, -20), (60, -10), (60, 10), (45, 20))

        self.assertTrue(S._paths_cross(first, other))

    def test_two_straight_arrows_fanning_out_of_one_hub_do_not_cross(self):
        self.assertFalse(S._paths_cross(*self.arrows(("line", (0, 0), (100, 500)))))

    def test_a_crossing_on_a_segment_that_starts_on_the_name_still_counts(self):
        # The long line's first sampled segment starts under the name, but the crossing is
        # below it, clear of both the icon and the name.
        hub, one, two = (S.Node(k, "actor", k, "Person") for k in ("hub", "one", "two"))
        first, other = S.Edge(hub, one), S.Edge(hub, two)
        first.path = ("line", (-5, 45), (-1200, 95))
        other.path = ("line", (-22, 60), (-22, 30))

        self.assertTrue(S._paths_cross(first, other))

    def test_two_arrows_that_only_touch_where_they_attach_to_the_hub_do_not_cross(self):
        hub, one, two = (S.Node(k, "actor", k, "Person") for k in ("hub", "one", "two"))
        attach = (0.0, 60.0)
        incoming, outgoing = S.Edge(one, hub), S.Edge(hub, two)
        incoming.path = ("line", (300, 60), attach)
        for degrees in (195, 225, 270):
            with self.subTest(degrees=degrees):
                angle = math.radians(degrees)
                end = (attach[0] + 300 * math.cos(angle), attach[1] + 300 * math.sin(angle))
                outgoing.path = ("line", attach, end)

                self.assertFalse(S._paths_cross(incoming, outgoing))

    def test_a_crossing_beside_one_arrows_attachment_counts_when_the_other_attaches_elsewhere(self):
        # The crossing is 3.5 px from the first arrow's attach point but 20 px from the second's.
        hub, one, two = (S.Node(k, "actor", k, "Person") for k in ("hub", "one", "two"))
        first, other = S.Edge(hub, one), S.Edge(hub, two)
        first.path = ("line", (0, 60), (0, 360))
        other.path = ("line", (20, 60), (-200, 98.5))

        self.assertTrue(S._paths_cross(first, other))


class SeatsTheCastInReadingOrder(unittest.TestCase):
    """Sequence is carried by the numbers, but the eye still has to travel between them,
    and first-appearance order can put sentence five on the right and six on the left."""

    def seating(self, spec):
        nodes, _, _, _ = model(spec)
        actors = [n for n in nodes.values() if n.kind == "actor"]
        return [a.name for a in sorted(actors, key=lambda a: math.atan2(a.cy, a.cx))]

    def travel(self, spec):
        nodes, edges, _, _ = model(spec)
        return S._eye_travel(S._steps(edges), {n.key: (n.cx, n.cy) for n in nodes.values()})

    def candidates(self, story):
        """The seatings considered for a story, and the seat indexes its ring offers the opener,
        read the way _seatings reads them: the first seat, and the leftmost of the outer actors."""
        spec = json.loads((EXAMPLES / story).read_text())
        nodes, edges, _, _ = model(spec)
        _, others, _ = S._cast(nodes, edges)
        today = [a.key for a in others]
        S.layout(nodes, edges, today)
        places = [(a.cx, a.cy) for a in others]
        leftmost = min(range(len(places)), key=lambda i: places[i])
        opener = min((e for e in edges if e.number is not None), key=lambda e: e.number).src
        _, ranked = S._seatings(nodes, edges)
        return opener, leftmost, [seating.index(opener.key) for _, seating in ranked]

    def test_every_seating_considered_seats_the_opener_first_or_leftmost(self):
        # The opener opens the story on the left, which is either the ring's first seat or, on
        # a tilted ring, a seat further round. Every candidate has to respect it, not just the winner.
        opener, leftmost, seats = self.candidates("oversized.story.json")

        self.assertTrue(seats)
        self.assertNotEqual(0, leftmost)
        self.assertEqual({0, leftmost}, set(seats))

    def test_a_ring_whose_first_seat_is_leftmost_keeps_the_opener_in_it(self):
        # One group of candidates, as before the leftmost seat was tried.
        opener, leftmost, seats = self.candidates("hub-system.story.json")

        self.assertEqual(0, leftmost)
        self.assertTrue(seats)
        self.assertEqual({0}, set(seats))

    def test_the_opener_is_the_leftmost_actor_when_another_actor_holds_the_middle(self):
        # A busy system actor takes the hub, so the opener sits on the ring, and a reader finds
        # sentence one on the left only if no other actor sits further left than it.
        spec = json.loads((HUB_NOT_OPENER).read_text())
        nodes, edges, _, _ = model(spec)
        opener = min((e for e in edges if e.number is not None), key=lambda e: e.number).src
        hero, _, _ = S._cast(nodes, edges)
        actors = [n for n in nodes.values() if n.kind == "actor"]

        self.assertIsNot(opener, hero)
        self.assertEqual([], [a.name for a in actors if a is not opener and a.cx <= opener.cx])
        self.assertEqual(0, S._crossings(edges))

    def test_a_better_seating_is_taken_when_one_exists(self):
        # Asserted as a comparison, so it survives the layout being retuned.
        spec = json.loads((EXAMPLES / "oversized.story.json").read_text())
        nodes, edges, notes, _ = model(spec)
        steps = S._steps(edges)
        chosen = S._eye_travel(steps, {n.key: (n.cx, n.cy) for n in nodes.values()})

        today, _ = S._seatings(nodes, edges)
        with redirect_stderr(StringIO()):
            S.place(nodes, edges, notes, seating=today)
        first_appearance = S._eye_travel(steps, {n.key: (n.cx, n.cy) for n in nodes.values()})

        self.assertLess(chosen, first_appearance)

    def test_a_story_with_one_outer_actor_is_left_alone(self):
        # Nothing to permute, so the search must not touch the drawing.
        nodes, _, _, _ = model(REPEATED_EXCHANGE)
        outer = [n for n in nodes.values() if n.kind == "actor" and (n.cx or n.cy)]

        self.assertEqual(1, len(outer))

    def test_the_seating_never_costs_the_drawing(self):
        # Compared against the seating the ring gave, not against a ceiling, so a search
        # that took a clean story to two faults would fail here.
        for spec_file in sorted(EXAMPLES.glob("*.story.json")):
            with self.subTest(story=spec_file.name):
                spec = json.loads(spec_file.read_text())
                nodes, edges, notes, _ = model(spec)
                with redirect_stderr(StringIO()):
                    chosen = S.check_geometry(nodes, edges, notes, "", quiet=True)
                    today, _ = S._seatings(nodes, edges)
                    S.place(nodes, edges, notes, seating=today)
                    before = S.check_geometry(nodes, edges, notes, "", quiet=True)

                self.assertLessEqual(len(chosen), len(before))

    def test_a_story_with_relations_seats_every_actor(self):
        # The layout and the search once counted a protagonist two different ways, because a
        # relation joins a work object to an actor without appearing in any sentence. They
        # then disagreed about who sits in the middle and one actor kept a stale seat.
        spec = json.loads(json.dumps(STORY))
        spec["relations"] = [{"from": "coffee", "verb": "is paid by", "to": "Customer"},
                             {"from": "coffee", "verb": "is made by", "to": "Barista"}]
        nodes, edges, _, _ = model(spec)

        hero, others, _ = S._cast(nodes, edges)
        seats = [(n.cx, n.cy) for n in nodes.values() if n.kind == "actor"]

        self.assertEqual(len(seats), len(set(seats)))
        self.assertEqual({hero.key} | {a.key for a in others},
                         {n.key for n in nodes.values() if n.kind == "actor"})

    def test_a_seating_that_names_the_wrong_cast_is_refused(self):
        nodes, edges, notes, _ = model(STORY)

        with self.assertRaises(S.SpecError):
            S.place(nodes, edges, notes, seating=["Nobody"])

    def test_a_cast_too_big_to_rank_is_left_alone(self):
        # Ranking is factorial, so past the cap the story keeps the seating the ring gave it
        # rather than the generator hanging on a story the skill says to split anyway.
        actors = [{"name": "Hub", "icon": "System"}]
        sentences = []
        for i in range(S.SEATING_LIMIT + 2):
            actors.append({"name": f"A{i}", "icon": "Person"})
            sentences.append({"n": i + 1, "from": f"A{i}", "verb": "asks",
                              "object": {"name": f"W{i}", "icon": "Document"},
                              "prep": "of", "to": "Hub"})
        spec = {"title": "A crowd", "actors": actors, "sentences": sentences}
        nodes, edges, _, _ = model(spec)

        today, ranked = S._seatings(nodes, edges)

        self.assertEqual([], ranked)
        self.assertEqual(S.SEATING_LIMIT + 2, len(today))

    def test_a_crossing_free_seating_is_taken_when_one_exists(self):
        # Long reach keeps two crossings under first-appearance order and none under the
        # seating the search settles on, which is the whole reason it judges faults first.
        nodes, edges, _, _ = model(json.loads((EXAMPLES / "long-reach.story.json").read_text()))

        self.assertEqual(0, S._crossings(edges))

    def test_the_seating_never_adds_a_crossing(self):
        # check_geometry only reports a crossing when a shape is pinned, so the guard has to
        # count them itself. Without that it once took a clean story to one crossing unseen.
        for spec_file in sorted(EXAMPLES.glob("*.story.json")):
            with self.subTest(story=spec_file.name):
                spec = json.loads(spec_file.read_text())
                nodes, edges, notes, _ = model(spec)
                chosen = S._crossings(edges)
                today, _ = S._seatings(nodes, edges)
                with redirect_stderr(StringIO()):
                    S.place(nodes, edges, notes, seating=today)

                self.assertLessEqual(chosen, S._crossings(edges))

    def test_a_pinned_work_object_stays_where_it_was_pinned(self):
        # A pin is the last resort after a warning, so the relaxation must not shove it.
        spec = json.loads(json.dumps(STORY))
        spec["sentences"][0]["object"]["at"] = [0, 0]
        nodes, _, _, _ = model(spec)
        pinned = nodes["coffee"]

        self.assertEqual((0.0, 0.0), (pinned.cx, pinned.cy))

    def test_the_same_story_seats_the_same_way_twice(self):
        spec = json.loads((EXAMPLES / "oversized.story.json").read_text())

        self.assertEqual(self.seating(spec), self.seating(spec))


class SaysWhenAPictureIsTooWideToRead(unittest.TestCase):
    """A markdown image is force-fit to its column, so width decides whether the names
    survive. Nothing else in the generator measures that."""

    def reading(self, spec):
        nodes, _, notes, _ = model(spec)
        with redirect_stderr(StringIO()):
            return S.check_reading(nodes, notes, spec["title"])

    def test_a_story_too_wide_to_read_is_reported(self):
        warnings = self.reading(json.loads((EXAMPLES / "oversized.story.json").read_text()))

        self.assertTrue(any("wide" in w for w in warnings), warnings)

    def wide(self, with_notes):
        # Built by hand rather than rendered, because the stories that reach this width
        # carry enough annotations that drawing one takes the best part of a minute.
        left = S.Node("Left", "actor", "Left", "Person", None)
        right = S.Node("Right", "actor", "Right", "Person", None)
        left.cx, left.cy, right.cx, right.cy = -900.0, 0.0, 900.0, 0.0
        notes = []
        if with_notes:
            note = S.Note("__n0", "x" * 200, left)
            note.cx, note.cy = -1400.0, 0.0
            notes.append(note)
        with redirect_stderr(StringIO()):
            return S.check_reading({"Left": left, "Right": right}, notes, "Wide")

    def test_it_names_the_annotations_when_they_are_what_widened_it(self):
        # A split does nothing to a wall of notes, so the advice depends on which it is.
        self.assertTrue(any("annotation adds" in w for w in self.wide(with_notes=True)))

    def test_it_blames_the_cast_when_the_notes_are_not_the_problem(self):
        self.assertTrue(any("work objects set that" in w for w in self.wide(with_notes=False)))

    def test_the_warning_says_what_the_reader_will_get(self):
        warnings = self.reading(json.loads((EXAMPLES / "oversized.story.json").read_text()))

        self.assertRegex(warnings[0], r"\d+px wide")
        self.assertRegex(warnings[0], r"render at \d+\.\dpx")

    def test_an_ordinary_story_is_not_reported(self):
        self.assertEqual([], self.reading(STORY))
        self.assertEqual([], self.reading(REPEATED_EXCHANGE))

    def test_every_other_example_reads_in_a_column(self):
        for spec_file in sorted(EXAMPLES.glob("*.story.json")):
            if spec_file.name == "oversized.story.json":
                continue
            with self.subTest(story=spec_file.name):
                self.assertEqual([], self.reading(json.loads(spec_file.read_text())))

    def test_a_frame_title_wider_than_the_readable_width_is_reported(self):
        spec = framed_story(["Ann"], [{"name": "Subdomain " + "x" * 400, "members": ["Ann"]}],
                            steps=[("Ann", "Form", "Document", None)])

        warnings = self.reading(spec)

        self.assertTrue(any("wide" in w for w in warnings), warnings)

    def test_it_reaches_stderr_under_a_reading_prefix(self):
        spec = json.loads((EXAMPLES / "oversized.story.json").read_text())
        nodes, _, notes, _ = model(spec)
        buffer = StringIO()
        with redirect_stderr(buffer):
            S.check_reading(nodes, notes, spec["title"])

        self.assertIn("reading:", buffer.getvalue())

    def test_the_width_it_reports_is_the_width_it_renders(self):
        spec = json.loads((EXAMPLES / "oversized.story.json").read_text())
        nodes, _, notes, _ = model(spec)
        min_x, _, max_x, _ = S.canvas_box(nodes, notes)
        svg = next(iter(render(spec, formats=("svg",)).values()))

        self.assertIn(f'width="{max_x - min_x:.0f}"', svg)


class SaysWhenAStoryBranches(unittest.TestCase):
    """The notation has no conditional, so two branches numbered into one sequence
    draw a process that contradicts itself and no caption can undo it."""

    def warnings(self, spec):
        with redirect_stderr(StringIO()):
            return S.check_branching(spec, spec.get("title", "probe"))

    def linear(self, **sentence):
        spec = json.loads(json.dumps(STORY))
        spec["sentences"][0].update(sentence)
        return spec

    def test_the_story_that_shipped_wrong_is_reported(self):
        self.assertEqual(len(self.warnings(BRANCHED)), 1)

    def test_the_warning_names_both_sentences(self):
        self.assertIn("sentences 4 and 6", self.warnings(BRANCHED)[0])

    def test_the_warning_names_the_fix_and_not_only_the_smell(self):
        self.assertIn("one story per branch", self.warnings(BRANCHED)[0])

    def test_the_warning_shows_the_evidence_it_found(self):
        warning = self.warnings(BRANCHED)[0]
        self.assertIn("'Parking system' acting on 'Allocation'", warning)
        self.assertIn("depends on which", warning)

    def test_it_reaches_stderr_under_a_branch_prefix(self):
        stderr = StringIO()
        with redirect_stderr(stderr):
            S.check_branching(BRANCHED, BRANCHED["title"])
        self.assertIn("Cancel a parking spot allocation: branch: sentences 4 and 6",
                      stderr.getvalue())

    def test_a_note_carrying_the_branch_is_enough(self):
        spec = json.loads(json.dumps(BRANCHED))
        del spec["description"]
        self.assertIn("any other", self.warnings(spec)[0])

    def test_branch_wording_alone_is_reported_when_no_two_sentences_rival(self):
        spec = json.loads(json.dumps(STORY))
        spec["description"] = "Card or cash, depending on what the customer has."
        self.assertIn("the description says 'depending on'", self.warnings(spec)[0])

    def test_one_warning_per_pair_rather_than_one_per_word(self):
        # The description and both notes all read as a branch, and the reader needs the
        # pair once, not three times over.
        self.assertEqual(len(self.warnings(BRANCHED)), 1)

    def test_an_ordinary_story_is_not_reported(self):
        self.assertEqual([], self.warnings(STORY))

    def test_the_examples_are_not_reported(self):
        here = Path(__file__).resolve().parent.parent / "examples"
        specs = sorted(here.glob("*.story.json"))
        self.assertTrue(specs, "no example specs found, so this control checked nothing")
        for spec_file in specs:
            with self.subTest(story=spec_file.name):
                spec = S.load_spec(spec_file)
                self.assertEqual([], self.warnings(spec))

    def test_when_in_a_note_does_not_warn_on_a_linear_story(self):
        spec = self.linear(note="Only when the customer is drinking in.")
        self.assertEqual([], self.warnings(spec))

    def test_unchanged_in_a_note_does_not_warn_on_a_linear_story(self):
        self.assertEqual([], self.warnings(self.linear(note="The price is unchanged.")))

    def test_neither_is_not_read_as_either(self):
        spec = json.loads(json.dumps(STORY))
        spec["description"] = "Neither step waits for the other."
        self.assertEqual([], self.warnings(spec))

    def test_one_actor_twice_on_one_object_is_a_sequence_not_a_branch(self):
        # Sales opens a case and closes it nine steps later. Three of the six examples
        # do this, so the structure alone must stay silent.
        spec = json.loads(json.dumps(STORY))
        spec["sentences"].append(
            {"n": 3, "from": "Customer", "verb": "returns",
             "object": {"name": "Coffee", "icon": "Dining"}})
        self.assertEqual([], self.warnings(spec))

    def test_a_condition_word_turns_that_pair_into_a_warning(self):
        spec = json.loads(json.dumps(STORY))
        spec["sentences"].append(
            {"n": 3, "from": "Customer", "verb": "returns",
             "object": {"name": "Coffee", "icon": "Dining"},
             "note": "Unless the cup was already empty."})
        self.assertIn("sentences 1 and 3", self.warnings(spec)[0])

    def rivals_numbered(self, n_two):
        """A rival pair whose only branch signal is a condition word on a note.

        A condition word never warns on its own, so the pair is the only thing that
        can, which is what makes the two tests below discriminate.
        """
        spec = json.loads(json.dumps(STORY))
        spec["sentences"].append(
            {"n": n_two, "from": "Customer", "verb": "returns",
             "object": {"name": "Coffee", "icon": "Dining"},
             "note": "Unless the cup was already empty."})
        return spec

    def test_a_repeated_number_is_parallel_and_never_reported_for_it(self):
        # `n` repeated across two sentences is how the spec says they happen at once,
        # so the author has already ruled out one or the other.
        self.assertEqual([], self.warnings(self.rivals_numbered(1)))

    def test_the_same_pair_under_two_numbers_is_reported(self):
        # The other half of the test above, so a pass cannot come from the pair never
        # having been a rival in the first place.
        self.assertIn("sentences 1 and 3", self.warnings(self.rivals_numbered(3))[0])

    def test_both_arms_of_a_fork_named_in_one_breath_are_reported(self):
        spec = json.loads(json.dumps(STORY))
        spec["description"] = "Either approval is recorded or rejection is sent."
        self.assertIn("either ... or", self.warnings(spec)[0])

    def test_whether_or_not_means_it_happens_regardless(self):
        spec = json.loads(json.dumps(STORY))
        spec["sentences"][0]["note"] = "Sent whether or not the customer opted in."
        self.assertEqual([], self.warnings(spec))

    def test_a_note_that_is_not_text_renders_rather_than_raising(self):
        # A numeric note drew a picture before this check existed and still has to.
        self.assertEqual([], self.warnings(self.linear(note=500)))

    def test_a_description_naming_an_alternative_is_usually_the_split_already_done(self):
        # This is the description on KeepsTheTitleBlockInside.LONG, written for a real
        # story, and it warned until "alternative" stopped counting on its own.
        spec = json.loads(json.dumps(STORY))
        spec["description"] = ("The settled two-step alternative when an administrator "
                               "needs to remove a parking spot with an outstanding offer.")
        self.assertEqual([], self.warnings(spec))

    def test_rendering_a_branched_story_still_succeeds(self):
        with redirect_stderr(StringIO()):
            written = render(BRANCHED)
        self.assertTrue(written)


# Rendered without any warning during a PR review, although it held two processes in one
# sequence, a compound verb, a notification to nobody and a work object drawn as a person.
INACTIVE_DRIVER = {
    "title": "Inactive driver with queue place kept",
    "scope": {"granularity": "fine-grained", "time": "TO-BE", "purity": "digitalized"},
    "actors": [{"name": "Notify job", "icon": "Time"}, {"name": "Offer service", "icon": "Store"},
               {"name": "Queueing", "icon": "System"}, {"name": "Expiry deleter", "icon": "Security"}],
    "sentences": [
        {"n": 1, "from": "Notify job", "verb": "reads every",
         "object": {"name": "Subscription queue", "icon": "Folder"}, "prep": "from",
         "to": "Offer service", "note": "Once per non-empty batch", "changed": True},
        {"n": 2, "from": "Notify job", "verb": "asks per driver for",
         "object": {"name": "Parking spot queue positions", "icon": "Place"}, "prep": "from",
         "to": "Queueing", "changed": True},
        {"n": 3, "from": "Notify job", "verb": "skips queue holders, notifies the rest",
         "object": {"name": "Expiration attempt", "icon": "Document"}, "changed": True},
        {"n": 4, "from": "Expiry deleter", "verb": "locks for update",
         "object": {"name": "Driver account", "icon": "Person"}, "changed": True},
        {"n": 5, "from": "Expiry deleter", "verb": "asks for rankings",
         "object": {"name": "Queue places", "icon": "Place"}, "prep": "from",
         "to": "Offer service", "note": "Holder: refused, notification removed", "changed": True},
    ],
}


def quietly(check, spec, *args):
    with redirect_stderr(StringIO()):
        return check(spec, *args, spec.get("title", "probe"))


@functools.lru_cache(maxsize=None)
def example_specs():
    specs = sorted(EXAMPLES.glob("*.story.json"))
    assert specs, "no example specs found, so a control over them checks nothing"
    return tuple((f.name, S.load_spec(f)) for f in specs)


class SaysWhenAStoryHoldsTwoProcesses(unittest.TestCase):

    def gaps(self, spec):
        return quietly(S.check_gaps, spec)

    def test_the_story_that_shipped_wrong_is_reported(self):
        self.assertEqual(
            ["'Expiry deleter' first acts in sentence 4 and no earlier sentence hands it "
             "anything, so the story is missing the sentence that hands it the work, "
             "or it is two stories"],
            self.gaps(INACTIVE_DRIVER))

    def test_a_system_handed_work_earlier_is_not_reported(self):
        # Platform first acts in sentence 2, after the driver's request reaches it in sentence 1.
        self.assertEqual([], self.gaps(REPEATED_EXCHANGE))

    def test_the_same_system_with_nothing_handed_to_it_is_reported(self):
        # The other half of the test above, so its silence comes from the hand-over.
        spec = json.loads(json.dumps(REPEATED_EXCHANGE))
        for s in spec["sentences"]:
            if s.get("to") == "Platform":
                del s["to"], s["prep"]
        self.assertIn("'Platform' first acts in sentence 2", self.gaps(spec)[0])

    def test_actors_sharing_the_opening_number_are_not_reported(self):
        spec = json.loads(json.dumps(INACTIVE_DRIVER))
        spec["sentences"][3]["n"] = 1
        spec["sentences"][4]["n"] = 1
        self.assertEqual([], self.gaps(spec))

    def test_a_person_stepping_in_on_their_own_is_not_reported(self):
        spec = json.loads(json.dumps(INACTIVE_DRIVER))
        spec["actors"][3]["icon"] = "Person"
        spec["sentences"][3]["object"]["icon"] = "Document"
        self.assertEqual([], self.gaps(spec))


class SaysWhenAVerbIsWrong(unittest.TestCase):

    def verbs(self, spec):
        return quietly(S.check_verbs, spec)

    def with_verb(self, verb, to=True):
        spec = json.loads(json.dumps(STORY))
        spec["sentences"][0]["verb"] = verb
        if not to:
            del spec["sentences"][0]["to"], spec["sentences"][0]["prep"]
        return spec

    def test_the_story_that_shipped_wrong_is_reported_twice_for_sentence_three(self):
        self.assertEqual(
            ["sentence 3 has the verb 'skips queue holders, notifies the rest', which reads "
             "as two activities, so write two sentences, sharing a number only when neither "
             "waits for the other",
             "sentence 3 has the verb 'skips queue holders, notifies the rest' and no 'to', "
             "so the actor it reaches is missing from the story"],
            self.verbs(INACTIVE_DRIVER))

    def test_a_standalone_and_is_two_activities(self):
        self.assertIn("two activities", self.verbs(self.with_verb("checks and approves"))[0])

    def test_and_inside_a_word_is_one_activity(self):
        self.assertEqual([], self.verbs(self.with_verb("hands over")))
        self.assertEqual([], self.verbs(self.with_verb("understands")))

    def test_a_null_to_is_no_recipient(self):
        spec = self.with_verb("notifies", to=False)
        spec["sentences"][0]["to"] = None
        self.assertIn("no 'to'", self.verbs(spec)[0])

    def test_a_communication_verb_with_a_recipient_is_not_reported(self):
        self.assertEqual([], self.verbs(self.with_verb("notifies")))

    def test_a_communication_stem_is_matched_whatever_its_ending(self):
        for verb in ("Sends", "reminded", "e-mails", "invites"):
            with self.subTest(verb=verb):
                self.assertIn("no 'to'", self.verbs(self.with_verb(verb, to=False))[0])

    def test_a_stem_inside_another_word_is_not_communication(self):
        self.assertEqual([], self.verbs(self.with_verb("represents", to=False)))


class SaysWhenAWorkObjectLooksLikeAnActor(unittest.TestCase):

    def icons(self, spec):
        return quietly(S.check_icons, spec, ICONS["defaultActors"])

    def test_the_story_that_shipped_wrong_is_reported(self):
        self.assertEqual(
            ["work object 'Driver account' in sentence 4 is drawn as 'Person', an actor "
             "icon, so it reads as an actor, pick a work-object icon"],
            self.icons(INACTIVE_DRIVER))

    def test_an_icon_only_usually_an_actor_is_not_reported(self):
        # `Business` is the actor Bank in one example and the work object Account in another.
        spec = json.loads(json.dumps(INACTIVE_DRIVER))
        spec["sentences"][3]["object"]["icon"] = "Business"
        self.assertEqual([], self.icons(spec))

    def test_a_chain_hop_drawn_as_an_actor_is_reported_like_the_first_object(self):
        spec = {"sentences": [{"n": 2, "object": {"name": "Ticket", "icon": "Document"},
                               "chain": [{"prep": "with", "object": {"name": "Pass holder", "icon": "Person"}}]}]}
        self.assertEqual(
            ["work object 'Pass holder' in sentence 2 is drawn as 'Person', an actor "
             "icon, so it reads as an actor, pick a work-object icon"],
            self.icons(spec))

    def test_rendering_the_story_still_succeeds(self):
        with redirect_stderr(StringIO()):
            written = render(INACTIVE_DRIVER)
        self.assertTrue(written)


class ReportsModellingFaultsUnderTheirOwnPrefix(unittest.TestCase):

    CHECKS = (("gap", S.check_gaps, ()), ("verb", S.check_verbs, ()),
              ("icon", S.check_icons, (ICONS["defaultActors"],)))

    def test_each_check_reaches_stderr_under_its_prefix(self):
        for prefix, check, args in self.CHECKS:
            with self.subTest(prefix=prefix):
                stderr = StringIO()
                with redirect_stderr(stderr):
                    check(INACTIVE_DRIVER, *args, INACTIVE_DRIVER["title"])
                self.assertIn(f"Inactive driver with queue place kept: {prefix}: ", stderr.getvalue())

    def test_the_examples_are_not_reported(self):
        for prefix, check, args in self.CHECKS:
            for name, spec in example_specs():
                with self.subTest(prefix=prefix, story=name):
                    self.assertEqual([], quietly(check, spec, *args))


class SeatsWorkObjectsWithTheirOwnActors(unittest.TestCase):
    """Two actors facing each other across the ring used to drop their object on the hub."""

    STORY = {
        "title": "Across the ring",
        "actors": [{"name": "Hub", "icon": "System"}, {"name": "Left", "icon": "Person"},
                   {"name": "Right", "icon": "Person"}],
        "sentences": [
            {"n": 1, "from": "Left", "verb": "sends", "object": {"name": "One", "icon": "Document"}, "prep": "to", "to": "Hub"},
            {"n": 2, "from": "Hub", "verb": "sends", "object": {"name": "Two", "icon": "Document"}, "prep": "to", "to": "Right"},
            {"n": 3, "from": "Right", "verb": "hands", "object": {"name": "Parcel", "icon": "Document"}, "prep": "to", "to": "Left"},
        ],
    }

    def _distances(self):
        nodes, edges, notes, _ = model(self.STORY)
        parcel = next(n for n in nodes.values() if n.name == "Parcel")
        actors = {n.name: n for n in nodes.values() if n.kind == "actor"}
        return {name: math.hypot(parcel.cx - a.cx, parcel.cy - a.cy) for name, a in actors.items()}

    def test_the_object_sits_nearer_its_own_actors_than_a_stranger(self):
        d = self._distances()
        self.assertLessEqual(max(d["Right"], d["Left"]), d["Hub"])

    def test_the_check_names_the_stranger_when_placement_cannot_reach(self):
        nodes, edges, notes, _ = model(self.STORY)
        parcel = next(n for n in nodes.values() if n.name == "Parcel")
        stranger = next(n for n in nodes.values() if n.kind == "actor" and n.name == "Hub")
        parcel.cx, parcel.cy = stranger.cx, stranger.cy + 40   # where the midpoint used to land
        found = S.check_geometry(nodes, edges, notes, "Across the ring")
        self.assertIn("work object 'Parcel' sits nearer 'Hub', which is not in its sentence", found)


class ReadsTheSentencePrepositionBackFromADrawnStory(unittest.TestCase):

    REFUND = EXAMPLES / "Refund a disputed parking.egn"

    def convert(self, relabel=None):
        import egn2spec
        data = egn2spec.egn2text.extract(self.REFUND)
        for relation in data["relations"]:
            relation["verb"] = (relabel or {}).get(relation["verb"], relation["verb"])
        with mock.patch.object(egn2spec.egn2text, "extract", return_value=data):
            return egn2spec.convert(self.REFUND)

    def test_the_one_word_arrow_is_the_preposition_beside_a_drawn_relation(self):
        # Dispute and Refund each also carry an arrow back to an actor, "is raised by" and
        # "is approved by", which a reader draws and no sentence says
        spec, _ = self.convert()
        found = {s["n"]: (s.get("prep"), s.get("to")) for s in spec["sentences"]}
        self.assertEqual(("in", "Case tool"), found[2])
        self.assertEqual(("in", "Case tool"), found[4])

    def test_the_converted_story_has_no_gap(self):
        spec, _ = self.convert()
        self.assertEqual([], quietly(S.check_gaps, spec))

    def test_a_one_word_relation_is_not_taken_for_a_preposition(self):
        spec, warnings = self.convert({"in": "together with", "is raised by": "notifies"})
        self.assertNotIn("to", spec["sentences"][1])
        self.assertIn("sentence 2 leaves 'Dispute' by 2 arrows, so it kept no preposition", warnings)

    def test_two_one_word_arrows_stay_ambiguous(self):
        spec, warnings = self.convert({"is raised by": "from"})
        self.assertNotIn("to", spec["sentences"][1])
        self.assertIn("sentence 2 leaves 'Dispute' by 2 arrows, so it kept no preposition", warnings)


class PreviewsAwayFromTheFilesThatShip(unittest.TestCase):
    def generate(self, formats):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            spec = root / "story.json"
            spec.write_text(json.dumps(STORY), encoding="utf-8")

            def fake_png(svg_path, png_path):
                Path(png_path).write_bytes(b"png")
                return True

            with mock.patch.object(S, "to_png", side_effect=fake_png) as to_png:
                written = S.generate(spec, formats, root / "out", False, preview_dir=root / "look" / "here")
            return (root, written, sorted(p.name for p in (root / "out").iterdir()),
                    sorted(p.name for p in (root / "look" / "here").iterdir()), to_png)

    def test_one_png_lands_in_the_preview_directory_without_png_among_the_formats(self):
        root, written, _, previewed, to_png = self.generate(["egn.svg"])
        self.assertEqual(["Order coffee.png"], previewed)
        self.assertEqual(1, to_png.call_count)
        self.assertIn(root / "look" / "here" / "Order coffee.png", written)

    def test_no_png_lands_in_the_out_directory_without_png_among_the_formats(self):
        _, written, shipped, _, _ = self.generate(["egn.svg"])
        self.assertEqual(["Order coffee.egn.svg"], shipped)
        self.assertEqual(1, sum(p.suffix == ".png" for p in written))

    def test_a_png_format_still_ships_its_own_png_next_to_the_preview(self):
        root, written, shipped, previewed, to_png = self.generate(["egn.svg", "png"])
        self.assertIn("Order coffee.png", shipped)
        self.assertEqual(["Order coffee.png"], previewed)
        self.assertEqual(2, to_png.call_count)
        self.assertEqual(2, sum(p.suffix == ".png" for p in written))

    def test_the_command_line_prints_the_preview_path(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            spec = root / "story.json"
            spec.write_text(json.dumps(STORY), encoding="utf-8")
            out = StringIO()
            with mock.patch.object(S, "to_png", side_effect=lambda s, p: Path(p).write_bytes(b"png") or True), \
                    mock.patch("sys.stdout", out):
                code = S.main([str(spec), "--format", "egn.svg", "--out-dir", str(root / "out"),
                               "--preview", str(root / "look")])
            self.assertEqual(0, code or 0)
            printed = out.getvalue().splitlines()
            self.assertIn(str(root / "look" / "Order coffee.png"), printed)
            self.assertFalse((root / "out" / "Order coffee.png").exists())


def viewbox_of(svg):
    root = re.search(r"<svg\b[^>]*>", svg).group(0)
    width, height = (float(v) for v in re.search(r'width="([\d.]+)" height="([\d.]+)"', root).groups())
    x, y, w, h = (float(v) for v in re.search(r'viewBox="([^"]+)"', root).group(1).split())
    return width, height, (x, y, w, h)


class ScalesQuickLookToASquare(unittest.TestCase):
    def thumbnail(self, svg):
        """Run _quick_look_png against a stand-in qlmanage, and say what it was handed."""
        seen = {}

        def qlmanage(cmd, **kwargs):
            seen["cmd"] = cmd
            seen["svg"] = Path(cmd[-1]).read_text(encoding="utf-8")
            (Path(cmd[cmd.index("-o") + 1]) / "picture.svg.png").write_bytes(b"thumbnail")

        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / "in.svg", Path(d) / "out.png"
            src.write_text(svg, encoding="utf-8")
            with mock.patch.object(S.subprocess, "run", side_effect=qlmanage):
                self.assertTrue(S._quick_look_png(src, dst))
            seen["png"] = dst.read_bytes()
        return seen

    def wide(self):
        return render(STORY, ("svg",))["Order coffee.svg"]

    def test_the_picture_handed_over_is_square(self):
        width, height, (_, _, w, h) = viewbox_of(self.thumbnail(self.wide())["svg"])
        self.assertEqual(width, height)
        self.assertEqual(w, h)

    def test_the_square_keeps_the_whole_wide_picture_centred(self):
        _, _, (x, y, w, h) = viewbox_of(self.wide())
        self.assertGreater(w, h)
        _, _, (sx, sy, sw, sh) = viewbox_of(self.thumbnail(self.wide())["svg"])
        self.assertEqual(max(w, h), sw)
        self.assertLessEqual(sx, x)
        self.assertLessEqual(sy, y)
        self.assertGreaterEqual(sx + sw, x + w)
        self.assertGreaterEqual(sy + sh, y + h)
        self.assertAlmostEqual(sx + sw / 2, x + w / 2)
        self.assertAlmostEqual(sy + sh / 2, y + h / 2)

    def test_a_tall_picture_is_squared_sideways(self):
        tall = ('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="600" '
                'viewBox="-10 30 200 600" version="1.2"><rect/></svg>')
        _, _, (sx, sy, sw, sh) = viewbox_of(self.thumbnail(tall)["svg"])
        self.assertEqual((600, 600), (sw, sh))
        self.assertEqual((-210, 30), (sx, sy))

    def test_the_thumbnail_size_is_the_side_of_the_square(self):
        seen = self.thumbnail(self.wide())
        width, _, _ = viewbox_of(seen["svg"])
        self.assertEqual("qlmanage", seen["cmd"][0])
        self.assertEqual(str(math.ceil(width)), seen["cmd"][seen["cmd"].index("-s") + 1])

    def test_the_size_rounds_up_to_whole_pixels(self):
        odd = ('<svg xmlns="http://www.w3.org/2000/svg" width="300.4" height="100" '
               'viewBox="0 0 300.4 100"></svg>')
        seen = self.thumbnail(odd)
        self.assertEqual("301", seen["cmd"][seen["cmd"].index("-s") + 1])

    def test_the_thumbnail_ends_up_at_the_png_path(self):
        self.assertEqual(b"thumbnail", self.thumbnail(self.wide())["png"])

    def test_a_missing_thumbnail_is_reported_and_leaves_no_png(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / "in.svg", Path(d) / "out.png"
            src.write_text(self.wide(), encoding="utf-8")
            err = StringIO()
            with mock.patch.object(S.subprocess, "run"), redirect_stderr(err):
                self.assertFalse(S._quick_look_png(src, dst))
            self.assertFalse(dst.exists())
            self.assertIn("qlmanage wrote no thumbnail", err.getvalue())


class FallsBackToQuickLookLast(unittest.TestCase):
    def to_png(self, present):
        def which(tool):
            return f"/usr/bin/{tool}" if tool in present else None

        with mock.patch.object(S.shutil, "which", side_effect=which), \
                mock.patch.object(S.subprocess, "run") as run, \
                mock.patch.object(S, "_quick_look_png", return_value=True) as quick_look, \
                redirect_stderr(StringIO()) as err:
            result = S.to_png("in.svg", "out.png")
        return result, run, quick_look, err.getvalue()

    def test_quick_look_serves_when_only_qlmanage_is_present(self):
        result, run, quick_look, _ = self.to_png({"qlmanage"})
        self.assertTrue(result)
        quick_look.assert_called_once_with("in.svg", "out.png")
        run.assert_not_called()

    def test_each_other_converter_wins_over_quick_look(self):
        for tool in ("rsvg-convert", "cairosvg", "inkscape"):
            with self.subTest(tool=tool):
                result, run, quick_look, _ = self.to_png({tool, "qlmanage"})
                self.assertTrue(result)
                quick_look.assert_not_called()
                self.assertEqual(tool, run.call_args.args[0][0])

    def test_nothing_present_says_which_converters_to_install(self):
        result, run, quick_look, err = self.to_png(set())
        self.assertFalse(result)
        quick_look.assert_not_called()
        run.assert_not_called()
        self.assertIn("no converter found", err)


class ListsEveryIconInTheSpec(unittest.TestCase):
    def listed(self):
        spec = (Path(__file__).resolve().parent.parent / "references" / "spec.md").read_text(encoding="utf-8")
        section = spec.split("\n## Icons\n", 1)[1].split("\n## ", 1)[0]
        line = next(l for l in section.splitlines() if l.startswith("`") and l.endswith("."))
        return line[:-1].split(", ")

    def test_the_list_holds_exactly_the_icons_the_generator_draws(self):
        listed = [n.strip("`") for n in self.listed()]
        self.assertEqual(sorted(ICONS["icons"]), sorted(listed))


class DrawsASentenceThroughSeveralWorkObjects(unittest.TestCase):

    BASED_ON = {
        "title": "Buy a ticket",
        "actors": [{"name": "Buyer", "icon": "Person"}, {"name": "Seller", "icon": "Person"}],
        "sentences": [
            {"n": 1, "from": "Buyer", "verb": "buys",
             "object": {"name": "Ticket", "icon": "Document"},
             "chain": [{"prep": "based on", "object": {"name": "Property data", "icon": "Folder"}},
                       {"prep": "with", "object": {"name": "Voucher", "icon": "Receipt"}}],
             "prep": "from", "to": "Seller"},
        ],
    }

    def arrows(self, spec=None):
        _, edges, _, _ = model(spec or self.BASED_ON)
        return [(e.src.name, e.dst.name, e.label, e.number) for e in edges]

    def test_every_hop_is_a_work_object_shape_of_its_own(self):
        nodes, _, _, _ = model(self.BASED_ON)
        self.assertEqual(["Ticket", "Property data", "Voucher"],
                         [n.name for n in nodes.values() if n.kind == "wo"])

    def test_the_arrows_run_from_the_actor_through_each_object_to_the_other_actor(self):
        self.assertEqual([("Buyer", "Ticket"), ("Ticket", "Property data"),
                          ("Property data", "Voucher"), ("Voucher", "Seller")],
                         [(src, dst) for src, dst, _, _ in self.arrows()])

    def test_only_the_first_arrow_carries_the_sequence_number(self):
        self.assertEqual([1, None, None, None], [number for _, _, _, number in self.arrows()])

    def test_the_arrow_into_a_hop_carries_that_hops_preposition(self):
        self.assertEqual(["buys", "based on", "with"], [label for _, _, label, _ in self.arrows()][:3])

    def test_the_arrow_to_the_other_actor_carries_the_sentence_preposition(self):
        self.assertEqual(("Voucher", "Seller", "from", None), self.arrows()[-1])

    def test_a_sentence_without_a_chain_still_draws_two_arrows(self):
        spec = json.loads(json.dumps(self.BASED_ON))
        del spec["sentences"][0]["chain"]
        self.assertEqual([("Buyer", "Ticket", "buys", 1), ("Ticket", "Seller", "from", None)],
                         self.arrows(spec))

    def test_a_hop_takes_an_id_a_relation_can_point_at(self):
        spec = json.loads(json.dumps(self.BASED_ON))
        spec["sentences"][0]["chain"][0]["object"]["id"] = "data"
        spec["relations"] = [{"from": "data", "verb": "belongs to", "to": "Seller"}]
        S.validate(spec, ICONS["icons"])

    def test_the_written_story_exports_the_hops_as_unnumbered_activities(self):
        payload = json.loads(render(self.BASED_ON, ("egn",))["Buy a ticket.egn"])
        elements = payload["dst"]
        names = {e["id"]: e["name"] for e in elements if e.get("type", "").startswith("domainStory:workObject")}
        between_objects = [(names[e["source"]], names[e["target"]], e["name"], e.get("number"))
                           for e in elements if e.get("type") == "domainStory:activity"
                           and e["source"] in names and e["target"] in names]
        self.assertEqual([("Ticket", "Property data", "based on", None),
                          ("Property data", "Voucher", "with", None)], between_objects)


class ReadsAChainBackFromADrawnStory(unittest.TestCase):

    def drawn(self, *activities):
        shapes = [("actor", "actorPerson", "Buyer"), ("ticket", "workObjectDocument", "Ticket"),
                  ("data", "workObjectFolder", "Property data"), ("seller", "actorPerson", "Seller")]
        elements = [{"type": f"domainStory:{kind}", "id": key, "name": name} for key, kind, name in shapes]
        elements += [{"type": "domainStory:activity", "id": f"a{i}", "name": verb, "number": number,
                      "source": source, "target": target}
                     for i, (source, verb, target, number) in enumerate(activities)]
        return elements

    def convert(self, *activities):
        import egn2spec
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": self.drawn(*activities)}), encoding="utf-8")
            return egn2spec.convert(path)

    def convert_elements(self, elements):
        import egn2spec
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": elements}), encoding="utf-8")
            return egn2spec.convert(path)

    def chained(self):
        return self.convert(("actor", "buys", "ticket", "1"),
                            ("ticket", "based on data from", "data", None),
                            ("data", "from", "seller", None))

    def test_an_unnumbered_arrow_to_another_work_object_is_a_hop(self):
        spec, _ = self.chained()
        self.assertEqual([{"prep": "based on data from", "object": {"name": "Property data", "icon": "Folder"}}],
                         spec["sentences"][0]["chain"])

    def test_the_sentence_reaches_the_actor_the_last_hop_leaves_for(self):
        spec, _ = self.chained()
        self.assertEqual(("from", "Seller"), (spec["sentences"][0]["prep"], spec["sentences"][0]["to"]))

    def test_the_hop_is_one_sentence_and_not_a_relation(self):
        spec, warnings = self.chained()
        self.assertEqual((1, [], False), (len(spec["sentences"]), warnings, "relations" in spec))

    def test_an_object_a_numbered_arrow_points_at_is_not_a_hop(self):
        spec, _ = self.convert(("actor", "buys", "ticket", "1"),
                               ("seller", "sends", "data", "2"),
                               ("ticket", "based on data from", "data", None))
        self.assertNotIn("chain", spec["sentences"][0])

    def test_a_relation_to_a_hop_is_kept_and_points_at_it(self):
        spec, warnings = self.convert(("actor", "buys", "ticket", "1"),
                                      ("ticket", "based on", "data", None),
                                      ("data", "from", "seller", None),
                                      ("seller", "owns", "data", None))
        hop = spec["sentences"][0]["chain"][0]["object"]
        self.assertEqual(([], [{"from": "Seller", "to": hop["id"], "verb": "owns"}]),
                         (warnings, spec["relations"]))

    def test_a_relation_out_of_the_first_object_keeps_the_whole_chain(self):
        spec, _ = self.convert(("actor", "buys", "ticket", "1"),
                               ("ticket", "based on", "data", None),
                               ("data", "from", "seller", None),
                               ("ticket", "is checked by", "seller", None))
        sentence = spec["sentences"][0]
        self.assertEqual((["Property data"], "Seller"),
                         ([h["object"]["name"] for h in sentence["chain"]], sentence["to"]))
        self.assertEqual([{"from": sentence["object"]["id"], "to": "Seller", "verb": "is checked by"}],
                         spec["relations"])

    def test_a_relation_out_of_a_hop_keeps_the_chain_and_its_last_arrow(self):
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "based on", "data", None),
                              ("data", "with", "voucher", None),
                              ("voucher", "from", "seller", None),
                              ("data", "is checked by", "actor", None))
        elements.append({"type": "domainStory:workObjectDocument", "id": "voucher", "name": "Voucher"})
        spec = self.convert_elements(elements)[0]
        sentence = spec["sentences"][0]
        self.assertEqual((["Property data", "Voucher"], ("from", "Seller")),
                         ([h["object"]["name"] for h in sentence["chain"]],
                          (sentence["prep"], sentence["to"])))
        self.assertEqual([{"from": sentence["chain"][0]["object"]["id"], "to": "Buyer", "verb": "is checked by"}],
                         spec["relations"])

    def test_an_arrow_to_an_actor_still_ends_a_chain_that_leads_nowhere_else(self):
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "for", "seller", None),
                              ("ticket", "with", "voucher", None))
        elements.append({"type": "domainStory:workObjectDocument", "id": "voucher", "name": "Voucher"})
        spec, _ = self.convert_elements(elements)
        self.assertEqual(("for", "Seller", False), (spec["sentences"][0]["prep"], spec["sentences"][0]["to"],
                                                    "chain" in spec["sentences"][0]))

    def test_sentences_sharing_one_drawn_shape_give_a_relation_one_id_between_them(self):
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "based on", "data", None),
                              ("data", "from", "seller", None),
                              ("seller", "sends", "offer", "2"),
                              ("actor", "reads", "offer", "3"),
                              ("data", "updates", "offer", None))
        elements.append({"type": "domainStory:workObjectDocument", "id": "offer", "name": "Offer"})
        spec, _ = self.convert_elements(elements)
        ids = [s["object"].get("id") for s in spec["sentences"] if s["object"]["name"] == "Offer"]
        self.assertEqual(([ids[0], None], 1), (ids, len(spec["relations"])))
        self.assertEqual(spec["relations"][0]["to"], ids[0])
        S.validate(spec, ICONS["icons"])

    def test_a_chain_through_an_unnamed_shape_is_not_a_chain(self):
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "with", "blank", None))
        elements.append({"type": "domainStory:workObjectDocument", "id": "blank", "name": ""})
        spec, _ = self.convert_elements(elements)
        self.assertNotIn("chain", spec["sentences"][0])

    def test_an_arrow_back_to_an_earlier_hop_is_a_relation_and_not_another_hop(self):
        import egn2spec
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "based on", "data", None),
                              ("data", "with", "voucher", None),
                              ("voucher", "refers to", "data", None))
        elements.append({"type": "domainStory:workObjectDocument", "id": "voucher", "name": "Voucher"})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": elements}), encoding="utf-8")
            spec, warnings = egn2spec.convert(path)
        chain = [h["object"]["name"] for h in spec["sentences"][0]["chain"]]
        ids = {h["object"]["name"]: h["object"].get("id") for h in spec["sentences"][0]["chain"]}
        self.assertEqual((["Property data", "Voucher"], ["dropped the actor 'Seller', which no sentence names"],
                          [{"from": ids["Voucher"], "to": ids["Property data"],
                                                               "verb": "refers to"}]),
                         (chain, warnings, spec["relations"]))

    def test_a_relation_from_an_actor_no_sentence_names_is_dropped_even_when_it_points_at_a_hop(self):
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "with", "voucher", None),
                              ("voucher", "for", "seller", None),
                              ("checker", "owns", "voucher", None))
        elements += [{"type": "domainStory:workObjectDocument", "id": "voucher", "name": "Voucher"},
                     {"type": "domainStory:actorPerson", "id": "checker", "name": "Checker"}]
        spec, warnings = self.convert_elements(elements)
        self.assertEqual((None, ["dropped the actor 'Checker', which no sentence names",
                                 "dropped the relation 'Checker' to 'Voucher', which no sentence draws"]),
                         (spec.get("relations"), warnings))
        S.validate(spec, ICONS["icons"])

    def test_a_hop_another_sentence_imported_is_not_copied(self):
        import egn2spec
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "based on", "data", None),
                              ("data", "from", "seller", None),
                              ("seller", "sends", "invoice", "2"),
                              ("invoice", "with", "voucher", None),
                              ("voucher", "refers to", "data", None))
        elements += [{"type": "domainStory:workObjectDocument", "id": "voucher", "name": "Voucher"},
                     {"type": "domainStory:workObjectDocument", "id": "invoice", "name": "Invoice"}]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": elements}), encoding="utf-8")
            spec, warnings = egn2spec.convert(path)
        names = [s["object"]["name"] for s in spec["sentences"]] + \
                [h["object"]["name"] for s in spec["sentences"] for h in s.get("chain") or []]
        hops = {h["object"]["name"]: h["object"].get("id") for s in spec["sentences"] for h in s.get("chain") or []}
        self.assertEqual((1, ["sentence 1 took 'Property data' as a hop, but another work object outside "
                              "the sentence points at it, so check which sentence it belongs to"],
                          [{"from": hops["Voucher"], "to": hops["Property data"], "verb": "refers to"}]),
                         (names.count("Property data"), warnings, spec["relations"]))

    def test_a_hop_several_work_objects_point_at_is_reported(self):
        import egn2spec
        elements = self.drawn(("seller", "sends", "invoice", "1"),
                              ("invoice", "with", "voucher", None),
                              ("voucher", "refers to", "data", None),
                              ("data", "from", "seller", None),
                              ("actor", "buys", "ticket", "2"),
                              ("ticket", "based on", "data", None))
        elements += [{"type": "domainStory:workObjectDocument", "id": "voucher", "name": "Voucher"},
                     {"type": "domainStory:workObjectDocument", "id": "invoice", "name": "Invoice"}]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": elements}), encoding="utf-8")
            _, warnings = egn2spec.convert(path)
        self.assertEqual(["sentence 1 took 'Property data' as a hop, but another work object outside the "
                          "sentence points at it, so check which sentence it belongs to"], warnings)

    def test_a_generated_hop_id_does_not_take_an_actors_name(self):
        import egn2spec
        elements = [{"type": "domainStory:actorPerson", "id": "a", "name": "voucher"},
                    {"type": "domainStory:actorPerson", "id": "s", "name": "Seller"},
                    {"type": "domainStory:workObjectDocument", "id": "t", "name": "Ticket"},
                    {"type": "domainStory:workObjectDocument", "id": "v", "name": "Voucher"},
                    {"type": "domainStory:activity", "id": "x1", "name": "buys", "number": "1", "source": "a", "target": "t"},
                    {"type": "domainStory:activity", "id": "x2", "name": "with", "source": "t", "target": "v"},
                    {"type": "domainStory:activity", "id": "x3", "name": "from", "source": "v", "target": "s"},
                    {"type": "domainStory:activity", "id": "x4", "name": "for", "source": "s", "target": "v"}]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": elements}), encoding="utf-8")
            spec, _ = egn2spec.convert(path)
        S.validate(spec, ICONS["icons"])
        self.assertEqual("voucher-2", spec["sentences"][0]["chain"][0]["object"]["id"])

    def converted(self, elements):
        import egn2spec
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": elements}), encoding="utf-8")
            return egn2spec.convert(path)

    def test_an_arrow_back_to_an_earlier_hop_does_not_end_the_chain(self):
        elements = [{"type": "domainStory:actorPerson", "id": "a", "name": "Buyer"},
                    {"type": "domainStory:actorPerson", "id": "s", "name": "Seller"},
                    {"type": "domainStory:workObjectDocument", "id": "t", "name": "Ticket"},
                    {"type": "domainStory:workObjectDocument", "id": "d", "name": "Property data"},
                    {"type": "domainStory:workObjectDocument", "id": "v", "name": "Voucher"},
                    {"type": "domainStory:workObjectDocument", "id": "r", "name": "Receipt"},
                    {"type": "domainStory:activity", "id": "x1", "name": "buys", "number": "1", "source": "a", "target": "t"},
                    {"type": "domainStory:activity", "id": "x2", "name": "based on", "source": "t", "target": "d"},
                    {"type": "domainStory:activity", "id": "x3", "name": "with", "source": "d", "target": "v"},
                    {"type": "domainStory:activity", "id": "x4", "name": "and", "source": "v", "target": "r"},
                    {"type": "domainStory:activity", "id": "x5", "name": "from", "source": "r", "target": "s"},
                    {"type": "domainStory:activity", "id": "x6", "name": "mirrors", "source": "v", "target": "d"}]
        spec, _ = self.converted(elements)
        sentence = spec["sentences"][0]
        self.assertEqual((["Property data", "Voucher", "Receipt"], "Seller", [("voucher", "mirrors", "property-data")]),
                         ([h["object"]["name"] for h in sentence["chain"]], sentence["to"],
                          [(r["from"], r["verb"], r["to"]) for r in spec.get("relations", [])]))

    def test_a_hop_drawn_without_a_label_has_no_preposition(self):
        elements = [{"type": "domainStory:actorPerson", "id": "a", "name": "Buyer"},
                    {"type": "domainStory:actorPerson", "id": "s", "name": "Seller"},
                    {"type": "domainStory:workObjectDocument", "id": "t", "name": "Ticket"},
                    {"type": "domainStory:workObjectDocument", "id": "d", "name": "Property data"},
                    {"type": "domainStory:activity", "id": "x1", "name": "buys", "number": "1", "source": "a", "target": "t"},
                    {"type": "domainStory:activity", "id": "x2", "name": "", "source": "t", "target": "d"},
                    {"type": "domainStory:activity", "id": "x3", "name": "from", "source": "d", "target": "s"}]
        spec, _ = self.converted(elements)
        self.assertEqual({"object": {"name": "Property data", "icon": "Document"}}, spec["sentences"][0]["chain"][0])

    def test_a_later_sentence_sharing_the_first_object_warns_that_it_lost_the_continuation(self):
        elements = [{"type": "domainStory:actorPerson", "id": "a", "name": "Buyer"},
                    {"type": "domainStory:actorPerson", "id": "s", "name": "Seller"},
                    {"type": "domainStory:workObjectDocument", "id": "q", "name": "Quote"},
                    {"type": "domainStory:workObjectDocument", "id": "d", "name": "Property data"},
                    {"type": "domainStory:activity", "id": "x1", "name": "requests", "number": "1", "source": "a", "target": "q"},
                    {"type": "domainStory:activity", "id": "x2", "name": "accepts", "number": "2", "source": "a", "target": "q"},
                    {"type": "domainStory:activity", "id": "x3", "name": "based on", "source": "q", "target": "d"},
                    {"type": "domainStory:activity", "id": "x4", "name": "from", "source": "d", "target": "s"}]
        spec, warnings = self.converted(elements)
        self.assertEqual((["Property data"], ["sentence 2 starts at 'Quote', which an earlier sentence already "
                                              "continued from, so it kept no chain or destination"]),
                         ([h["object"]["name"] for h in spec["sentences"][0]["chain"]], warnings))

    def test_a_note_on_a_hop_is_dropped_with_a_warning(self):
        import egn2spec
        elements = self.drawn(("actor", "buys", "ticket", "1"),
                              ("ticket", "based on", "data", None),
                              ("data", "from", "seller", None))
        elements += [{"type": "domainStory:textAnnotation", "id": "n1", "text": "Fetched nightly."},
                     {"type": "domainStory:connection", "id": "c1", "source": "data", "target": "n1"}]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(json.dumps({"dst": elements}), encoding="utf-8")
            _, warnings = egn2spec.convert(path)
        self.assertEqual(["dropped the note on 'Property data' in sentence 1, since a note belongs "
                          "to the sentence's first work object"], warnings)

    def test_a_chain_survives_a_round_trip(self):
        import egn2spec
        chain = [{"prep": "based on", "object": {"name": "Property data", "icon": "Folder"}},
                 {"prep": "with", "object": {"name": "Voucher", "icon": "Receipt"}}]
        spec = json.loads(json.dumps(DrawsASentenceThroughSeveralWorkObjects.BASED_ON))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Buy a ticket.egn"
            path.write_text(render(spec, ("egn",))["Buy a ticket.egn"], encoding="utf-8")
            back, warnings = egn2spec.convert(path)
        self.assertEqual((chain, "from", "Seller", []),
                         (back["sentences"][0]["chain"], back["sentences"][0]["prep"],
                          back["sentences"][0]["to"], warnings))


class MakesRoomForNotesInACrowdedPicture(unittest.TestCase):
    """A note the search pushed to the far side reads as a note on whichever shape is nearest."""

    NOTE = "A fairly long note text that wraps over several lines in the picture."

    CROWDED = {
        "title": "R1",
        "actors": [{"name": "A0", "icon": "System"}, {"name": "A1", "icon": "Person"},
                   {"name": "A2", "icon": "System"}],
        "sentences": [
            {"n": 1, "from": "A1", "verb": "does", "object": {"name": "Thing 0", "icon": "Document"},
             "note": NOTE, "to": "A0", "prep": "to"},
            {"n": 2, "from": "A1", "verb": "does", "object": {"name": "Thing 1", "icon": "Dining"},
             "note": NOTE},
            {"n": 3, "from": "A1", "verb": "does", "object": {"name": "Thing 2", "icon": "Place"},
             "note": NOTE, "to": "A2", "prep": "to"},
            {"n": 4, "from": "A1", "verb": "does", "object": {"name": "Thing 3", "icon": "Folder"},
             "to": "A0", "prep": "to"},
            {"n": 5, "from": "A0", "verb": "does", "object": {"name": "Thing 4", "icon": "Key"},
             "note": NOTE, "to": "A1", "prep": "to"},
        ],
    }

    def placed(self, spec, room=True):
        spec = json.loads(json.dumps(spec))
        S.validate(spec, ICONS["icons"])
        nodes, edges, notes, _ = S.build(spec)
        if room:
            S.place(nodes, edges, notes)
        else:
            with mock.patch.object(S, "_make_room_for_notes"):
                S.place(nodes, edges, notes)
        return nodes, notes

    @staticmethod
    def gap_between(note, shape):
        """Empty space from the note's rectangle to a shape's icon and the name under it, measured here."""
        icon, name = shape.box, shape.text_box
        left = min(icon[0], name[0])
        top = min(icon[1], name[1])
        right = max(icon[0] + icon[2], name[0] + name[2])
        bottom = max(icon[1] + icon[3], name[1] + name[3])
        nx, ny, nw, nh = note.box
        dx = max(left - (nx + nw), nx - right, 0)
        dy = max(top - (ny + nh), ny - bottom, 0)
        return math.hypot(dx, dy)

    def positions(self, nodes):
        return {key: (n.cx, n.cy) for key, n in nodes.items()}

    def test_the_story_crowds_a_note_away_when_nothing_makes_room(self):
        nodes, notes = self.placed(self.CROWDED, room=False)
        self.assertNotEqual([], S._far_notes(nodes, notes))

    def test_every_note_is_nearest_to_its_own_shape(self):
        nodes, notes = self.placed(self.CROWDED)
        nearest = {n.name: min(nodes.values(), key=lambda s: self.gap_between(n, s)).name for n in notes}
        self.assertEqual({n.name: n.anchor.name for n in notes}, nearest)

    def test_every_note_keeps_within_the_gap_of_its_own_shape(self):
        nodes, notes = self.placed(self.CROWDED)
        self.assertEqual([], [n.name for n in notes if self.gap_between(n, n.anchor) > S.NOTE_GAP])

    def test_a_note_nearer_another_shape_is_far_however_close_its_own_is(self):
        nodes, notes = self.placed(self.CROWDED, room=False)
        note = notes[0]
        other = next(s for s in nodes.values() if s is not note.anchor)
        note.cx, note.cy = other.cx + 120, other.cy
        self.assertIn(note, S._far_notes(nodes, [note]))

    def test_a_note_beside_its_shape_is_not_far(self):
        nodes, notes = self.placed(self.CROWDED)
        note = notes[0]
        self.assertEqual([], S._far_notes({note.anchor.key: note.anchor}, [note]))

    def test_the_shapes_move_apart_to_make_the_room(self):
        spread, _ = self.placed(self.CROWDED)
        crowded, _ = self.placed(self.CROWDED, room=False)
        self.assertNotEqual(self.positions(crowded), self.positions(spread))

    def test_the_spread_stops_where_the_names_would_stop_being_readable(self):
        # Clearing the fourth note takes a scale that leaves the picture wider than a column reads.
        spec = json.loads(json.dumps(self.CROWDED))
        spec["sentences"][3]["note"] = self.NOTE
        nodes, notes = self.placed(spec)
        min_x, _, max_x, _ = S.canvas_box(nodes, notes)
        self.assertEqual((True, True), (max_x - min_x <= S.COLUMN * S.NAME_PT / S.LEGIBLE,
                                        S._far_notes(nodes, notes) != []))

    def test_a_note_the_spread_could_not_bring_home_is_warned_about(self):
        spec = json.loads(json.dumps(self.CROWDED))
        spec["sentences"][3]["note"] = self.NOTE
        S.validate(spec, ICONS["icons"])
        nodes, edges, notes, _ = S.build(spec)
        S.place(nodes, edges, notes)
        far = {n.name for n in S._far_notes(nodes, notes)}
        warned = {w.split(" sits ")[0] for w in S.check_geometry(nodes, edges, notes, "t", quiet=True)
                  if w.startswith("note on ") and (" sits nearer " in w or " to read as its note" in w)}
        self.assertEqual((True, far), (far != set(), warned))

    def test_a_note_beside_its_shape_is_not_warned_about(self):
        nodes, edges, notes = self.drawn(self.CROWDED)
        S._make_room_for_notes(nodes, edges, notes)
        self.assertEqual([], [w for w in S.check_geometry(nodes, edges, notes, "t", quiet=True)
                              if w.startswith("note on ")])

    def test_a_pinned_shape_keeps_its_position_when_the_picture_spreads(self):
        spec = json.loads(json.dumps(self.CROWDED))
        spec["sentences"][4]["object"]["at"] = [-1, -1]
        # With a shape pinned the notes all find a spot of their own, so a stranded note is
        # made up here to get a spread at all. Only the unspread picture has it.
        looks = []

        def stranded(*_):
            looks.append(None)
            return (0, 1 if len(looks) == 1 else 0)

        with mock.patch.object(S, "_stranded", stranded):
            spread, notes = self.placed(spec)
        crowded, _ = self.placed(spec, room=False)
        pinned = next(key for key, n in spread.items() if n.pinned)
        self.assertEqual(
            (self.positions(crowded)[pinned], True),
            ((spread[pinned].cx, spread[pinned].cy), self.positions(crowded) != self.positions(spread)))

    def test_a_scale_that_drops_a_shape_on_a_pinned_one_is_skipped(self):
        spec = json.loads(json.dumps(self.CROWDED))
        spec["sentences"][2]["object"]["at"] = [-1, -1]
        spec = json.loads(json.dumps(spec))
        S.validate(spec, ICONS["icons"])
        nodes, edges, notes, _ = S.build(spec)
        S.place(nodes, edges, notes)
        pinned = next(n for n in nodes.values() if n.pinned)
        mover = next(n for n in nodes.values() if n.kind == "wo" and not n.pinned)
        seen = {}

        def redraw(nodes_, edges_, notes_, home, f):
            seen["f"] = f
            mover.cx, mover.cy = (pinned.cx, pinned.cy) if f < 1.3 else (pinned.cx + 900, pinned.cy)

        far_before = [notes[0]]
        with mock.patch.object(S, "_redraw_at", redraw), \
                mock.patch.object(S, "_far_notes", lambda nodes_, ns: [] if "f" in seen and seen["f"] > 1 else far_before):
            S._make_room_for_notes(nodes, edges, notes)
        self.assertGreaterEqual(seen["f"], 1.3)

    def test_a_scale_that_drops_a_shape_on_a_pinned_ones_name_is_skipped(self):
        spec = json.loads(json.dumps(self.CROWDED))
        spec["sentences"][2]["object"]["at"] = [-1, -1]
        S.validate(spec, ICONS["icons"])
        nodes, edges, notes, _ = S.build(spec)
        S.place(nodes, edges, notes)
        pinned = next(n for n in nodes.values() if n.pinned)
        mover = next(n for n in nodes.values() if n.kind == "wo" and not n.pinned)
        name = pinned.text_box
        seen = {}

        def redraw(nodes_, edges_, notes_, home, f):
            seen["f"] = f
            # Clear of the pinned icon, but with its own icon on the pinned name.
            mover.cx = pinned.cx
            mover.cy = name[1] + name[3] / 2 + S.HALF + 10 if f < 1.3 else pinned.cy + 900

        with mock.patch.object(S, "_redraw_at", redraw), \
                mock.patch.object(S, "_far_notes", lambda nodes_, ns: [] if "f" in seen and seen["f"] > 1 else [notes[0]]):
            S._make_room_for_notes(nodes, edges, notes)
        self.assertGreaterEqual(seen["f"], 1.3)

    def searched(self, far, on_arrow):
        """Run the note search on the first note alone, with whose-note-is-it and on-an-arrow faked
        by how far out a spot is, so the ranking is all that is tested. The scan walks outwards,
        so the nearest ring is what it finds first and the spot it would keep without the ranking."""
        nodes, edges, notes = self.drawn(self.CROWDED)
        note, a = notes[0], notes[0].anchor

        def out(x, y):
            return math.hypot(x - a.cx, y - a.cy)

        with mock.patch.object(S, "_far_notes", lambda nodes_, ns: list(ns) if far(out(ns[0].cx, ns[0].cy)) else []), \
                mock.patch.object(S, "_note_on_edge",
                                  lambda box, edges_: on_arrow(out(box[0] + box[2] / 2, box[1] + box[3] / 2))), \
                mock.patch.object(S, "_clear_leader", lambda *args, **kw: True):
            clear, fallback, _, _ = S._search(note, {a.key: a}, [], [], edges)
        return [None if spot is None else round(out(*spot)) for spot in (clear, fallback)]

    def test_a_spot_of_the_notes_own_beats_a_nearer_one_beside_another_shape(self):
        first_ring = S.SOLO_REACH + 25
        clear, _ = self.searched(far=lambda out: out < first_ring, on_arrow=lambda out: False)
        self.assertEqual(S.SOLO_REACH + 50, clear)

    def test_a_note_astray_but_off_the_arrows_beats_one_on_an_arrow(self):
        first_ring = S.SOLO_REACH + 25
        clear, fallback = self.searched(far=lambda out: True, on_arrow=lambda out: out < first_ring)
        self.assertEqual((None, S.SOLO_REACH + 50), (clear, fallback))

    def drawn(self, spec):
        spec = json.loads(json.dumps(spec))
        S.validate(spec, ICONS["icons"])
        nodes, edges, notes, _ = S.build(spec)
        with mock.patch.object(S, "_make_room_for_notes"):
            S.place(nodes, edges, notes)
        return nodes, edges, notes

    def geometry(self, nodes, edges, notes):
        return ({k: (n.cx, n.cy) for k, n in nodes.items()}, [e.path for e in edges],
                [e.label_at for e in edges], [(n.cx, n.cy) for n in notes])

    def spread_when(self, far_at_step):
        """Spread with the far-note count dictated per scale step, and say which scales were tried.

        The count stands in for how badly the notes sit and not for _far_notes itself, because the
        note search asks _far_notes too, and a faked answer there would move the notes being drawn."""
        nodes, edges, notes = self.drawn(self.CROWDED)
        real, tried = S._redraw_at, []

        def redraw(nodes_, edges_, notes_, home, f):
            tried.append(f)
            real(nodes_, edges_, notes_, home, f)

        def stranded(*_):
            return (0, far_at_step(round(math.log(tried[-1], S.ROOM_STEP)) if tried else 0))

        with mock.patch.object(S, "_redraw_at", redraw), mock.patch.object(S, "_stranded", stranded), \
                mock.patch.object(S, "_shape_collisions", lambda _: 0):
            S._make_room_for_notes(nodes, edges, notes)
        return self.geometry(nodes, edges, notes), tried

    def at_scale(self, step):
        nodes, edges, notes = self.drawn(self.CROWDED)
        home = {n.key: (n.cx, n.cy) for n in nodes.values()}
        S._redraw_at(nodes, edges, notes, home, S.ROOM_STEP ** step)
        return self.geometry(nodes, edges, notes)

    def test_when_no_scale_clears_every_note_the_smallest_best_one_is_drawn_in_full(self):
        # Steps 3 and 6 both leave two far notes, so the smaller is kept, and every arrow,
        # label and note is the one that scale draws and not what the last scale tried left behind.
        geometry, tried = self.spread_when(lambda step: 2 if step in (3, 6) else 4)
        self.assertEqual((S.ROOM_STEP ** 3, self.at_scale(3)), (tried[-1], geometry))

    def test_when_no_scale_helps_the_picture_goes_back_to_where_it_was(self):
        geometry, tried = self.spread_when(lambda step: 4)
        self.assertEqual((1.0, self.at_scale(0)), (tried[-1], geometry))

    def test_every_arrow_still_meets_its_shapes_after_a_spread(self):
        nodes, edges, notes = self.drawn(self.CROWDED)
        S._make_room_for_notes(nodes, edges, notes)
        far = []
        for e in edges:
            points = S.sample(e.path)
            for point, shape in ((points[0], e.src), (points[-1], e.dst)):
                x, y, w, h = shape.box
                gap = math.hypot(max(x - point[0], 0, point[0] - x - w), max(y - point[1], 0, point[1] - y - h))
                # An arrowhead stops a little short of the shape it points at
                if gap > 20:
                    far.append((e.src.name, e.dst.name, round(gap)))
        self.assertEqual([], far)

    def test_every_verb_still_sits_beside_its_arrow_after_a_spread(self):
        nodes, edges, notes = self.drawn(self.CROWDED)
        S._make_room_for_notes(nodes, edges, notes)
        away = [(e.src.name, e.dst.name) for e in edges if e.label_at and min(
            math.hypot(e.label_at[0] - x, e.label_at[1] - y) for x, y in S.sample(e.path)) > 70]
        self.assertEqual([], away)

    def test_every_work_object_in_a_chain_shares_its_sentence_with_both_actors(self):
        spec = json.loads(json.dumps(DrawsASentenceThroughSeveralWorkObjects.BASED_ON))
        S.validate(spec, ICONS["icons"])
        nodes, edges, _, _ = S.build(spec)
        owners = S._owners(edges)
        self.assertEqual({("Buyer", "Seller")},
                         {tuple(sorted(a.name for a in owners[id(n)])) for n in nodes.values() if n.kind == "wo"})

    def test_a_generated_key_does_not_take_a_declared_id(self):
        spec = json.loads(json.dumps(DrawsASentenceThroughSeveralWorkObjects.BASED_ON))
        spec["sentences"][0]["object"]["id"] = "__wo0_0"
        S.validate(spec, ICONS["icons"])
        nodes, _, _, _ = S.build(spec)
        self.assertEqual((["Ticket", "Property data", "Voucher"], "Ticket"),
                         ([n.name for n in nodes.values() if n.kind == "wo"], nodes["__wo0_0"].name))

    def test_a_story_whose_notes_already_fit_is_not_spread(self):
        fitting, _ = self.placed(STORY)
        untouched, _ = self.placed(STORY, room=False)
        self.assertEqual(self.positions(untouched), self.positions(fitting))


class StopsANotesLineAtItsShapes(unittest.TestCase):
    """Egon draws a note without a fill, so a line run to the centres shows through its text."""

    SLACK = 1

    @staticmethod
    def inside(box, x, y, slack=0):
        bx, by, bw, bh = box
        return bx + slack < x < bx + bw - slack and by + slack < y < by + bh - slack

    @staticmethod
    def on_border(box, x, y, slack=1):
        bx, by, bw, bh = box
        within = bx - slack <= x <= bx + bw + slack and by - slack <= y <= by + bh + slack
        edge = (min(abs(x - bx), abs(x - bx - bw)) <= slack
                or min(abs(y - by), abs(y - by - bh)) <= slack)
        return within and edge

    def noted(self, dx, dy, text="Staffed on weekdays only.", leader=None):
        anchor = S.Node("A", "actor", "Anchor", "Person", None)
        anchor.cx, anchor.cy = 400.0, 400.0
        note = S.Note("__n0", text, anchor)
        note.cx, note.cy = anchor.cx + dx, anchor.cy + dy
        note.leader = leader
        return anchor, note

    def test_a_note_to_the_left_or_right_is_met_on_the_side_facing_the_anchor(self):
        for dx in (-300, 300):
            with self.subTest(dx=dx):
                anchor, note = self.noted(dx, 0)
                note.leader = S._leader_shapes(anchor, note.cx, note.cy)[0]
                (sx, sy), *_, (ex, ey) = S.note_line(note)
                self.assertTrue(self.on_border(anchor.box, sx, sy))
                self.assertTrue(self.on_border(note.box, ex, ey))
                bx, _, bw, _ = note.box
                self.assertAlmostEqual(bx + bw if dx < 0 else bx, ex, delta=self.SLACK)

    def test_a_note_above_the_anchor_is_met_on_its_bottom_edge(self):
        anchor, note = self.noted(0, -200)
        (sx, sy), *_, (ex, ey) = S.note_line(note)
        self.assertTrue(self.on_border(anchor.box, sx, sy))
        _, by, _, bh = note.box
        self.assertAlmostEqual(by + bh, ey, delta=self.SLACK)

    def test_a_note_below_the_anchor_starts_past_the_name_and_ends_on_its_top_edge(self):
        anchor, note = self.noted(0, 200)
        (sx, sy), *_, (ex, ey) = S.note_line(note)
        _, ty, _, th = anchor.text_box
        self.assertGreaterEqual(sy, ty + th - self.SLACK)
        self.assertLess(sy, note.box[1])
        _, by, _, _ = note.box
        self.assertAlmostEqual(by, ey, delta=self.SLACK)

    def test_the_line_does_not_start_at_either_centre(self):
        for dx, dy in ((-300, 0), (300, 0), (0, -200), (0, 200)):
            with self.subTest(dx=dx, dy=dy):
                anchor, note = self.noted(dx, dy)
                (sx, sy), *_, (ex, ey) = S.note_line(note)
                self.assertNotEqual((anchor.cx, anchor.cy), (sx, sy))
                self.assertNotEqual((note.cx, note.cy), (ex, ey))

    def test_a_tall_note_is_met_on_its_real_edge_and_no_waypoint_lies_inside_it(self):
        text = " ".join(f"word{i}" for i in range(120))
        for dx, dy in ((-300, 0), (300, 0), (0, -400), (0, 400)):
            with self.subTest(dx=dx, dy=dy):
                anchor, note = self.noted(dx, dy, text=text)
                self.assertGreater(note.height, 3 * S.NOTE_MIN_H)
                points = S.note_line(note)
                self.assertTrue(self.on_border(note.box, *points[-1]))
                for x, y in points:
                    self.assertFalse(self.inside(note.box, x, y, slack=self.SLACK))
                    self.assertFalse(self.inside(anchor.box, x, y, slack=self.SLACK))
        anchor, note = self.noted(300, 0, text=text)
        self.assertAlmostEqual(note.cx - S.NOTE_W / 2, S.note_line(note)[-1][0], delta=self.SLACK)
        anchor, note = self.noted(0, 400, text=text)
        self.assertAlmostEqual(note.cy - note.height / 2, S.note_line(note)[-1][1], delta=self.SLACK)

    def test_no_waypoint_of_a_real_stories_note_lines_lies_inside_a_note_or_an_icon(self):
        spec = json.loads((Path(__file__).resolve().parent / "fixtures" / "review-a-claim.story.json").read_text())
        nodes, edges, notes, groups = model(spec)
        els = S.build_egn(spec, nodes, edges, notes, groups, ICONS)
        elements = els["dst"]
        by_id = {n.eid: n for n in notes}
        lines = [e for e in elements if e.get("type") == "domainStory:connection"]
        self.assertEqual(len(notes), len(lines))
        for line in lines:
            note = by_id[line["target"]]
            anchor = note.anchor
            for w in line["waypoints"]:
                self.assertFalse(self.inside(note.box, w["x"], w["y"], slack=self.SLACK), line)
                self.assertFalse(self.inside(anchor.box, w["x"], w["y"], slack=self.SLACK), line)
            first, last = line["waypoints"][0], line["waypoints"][-1]
            self.assertEqual({"x": int(anchor.cx), "y": int(anchor.cy)}, first["original"])
            self.assertEqual({"x": int(note.cx), "y": int(note.cy)}, last["original"])
            self.assertNotEqual(first["original"], {"x": first["x"], "y": first["y"]})

    def test_an_elbow_in_a_leader_stays_in_the_waypoints(self):
        nodes, edges, notes, groups = model(STORY)
        note = notes[0]
        elbow = (note.anchor.cx + 500.0, note.anchor.cy + 321.0)
        note.leader = [(note.anchor.cx, note.anchor.cy), elbow, (note.cx, note.cy)]
        els = S.build_egn(STORY, nodes, edges, notes, groups, ICONS)
        elements = els["dst"]
        line = next(e for e in elements if e.get("type") == "domainStory:connection"
                    and e["target"] == note.eid)
        self.assertEqual(3, len(line["waypoints"]))
        mid = line["waypoints"][1]
        self.assertEqual((int(elbow[0]), int(elbow[1])), (mid["x"], mid["y"]))
        last = line["waypoints"][-1]
        self.assertTrue(self.on_border(note.box, last["x"], last["y"]))
        for w in line["waypoints"]:
            self.assertFalse(self.inside(note.box, w["x"], w["y"], slack=self.SLACK))

    def test_an_elbow_already_inside_the_note_ends_the_line_where_it_enters_the_note(self):
        anchor, note = self.noted(50, 200, leader=[(409.5, 438.0), (409.5, 600.0), (450.0, 600.0)])
        points = S.note_line(note)
        self.assertEqual(2, len(points))
        (sx, sy), (ex, ey) = points
        self.assertAlmostEqual(409.5, sx, delta=self.SLACK)
        self.assertAlmostEqual(452.0, sy, delta=self.SLACK)
        self.assertAlmostEqual(409.5, ex, delta=self.SLACK)
        self.assertAlmostEqual(note.box[1], ey, delta=self.SLACK)
        for x, y in points:
            self.assertFalse(self.inside(note.box, x, y, slack=self.SLACK))

    def test_skipping_the_name_does_not_carry_the_line_into_a_note_close_below(self):
        text = " ".join(f"word{i}" for i in range(80))
        anchor, note = self.noted(0, 0, text=text)
        note.cy = 451 + note.height / 2
        (sx, sy), (ex, ey) = S.note_line(note)
        self.assertAlmostEqual(438.0, sy, delta=self.SLACK)
        self.assertAlmostEqual(451.0, ey, delta=self.SLACK)
        self.assertLess(sy, ey)


# A garage rental in eight sentences, five of them with a note. The generator before the spread step
# left the first note about 1250 away from its work object and nearer the Barrier.
GARAGE_RENTAL = json.loads("""
{
  "title": "Renter hires a fee-free space in their own building's garage",
  "scope": {"granularity": "coarse-grained", "time": "TO-BE", "purity": "digitalized"},
  "description": "Redrawn from an image, check it. The typical case: a citizen rents a space in the garage that belongs to their own building.",
  "actors": [
    {"name": "Renter", "icon": "Person"},
    {"name": "Lotshare", "icon": "System"},
    {"name": "Citizen directory", "icon": "System"},
    {"name": "Keymaker", "icon": "System"},
    {"name": "Building owner", "icon": "Business"}
  ],
  "sentences": [
    {"n": 1, "from": "Renter", "verb": "searches on", "object": {"name": "Street address", "icon": "Info"}, "prep": "in", "to": "Lotshare",
     "note": "Garages are named after the block today, so the search hits the wrong one."},
    {"n": 2, "from": "Lotshare", "verb": "checks", "object": {"name": "Citizen status", "icon": "Thumb-up"}, "prep": "in", "to": "Citizen directory",
     "note": "Assumption: the register decides the fee."},
    {"n": 3, "from": "Lotshare", "verb": "shows", "object": {"name": "Garage", "icon": "View-List"}, "prep": "to", "to": "Renter",
     "note": "Only garages where the renter counts as a citizen, so fee-free ones."},
    {"n": 4, "from": "Renter", "verb": "buys", "object": {"name": "Citizen permit", "icon": "Document"}, "prep": "in", "to": "Lotshare",
     "note": "Fee-free today. May carry fee from around April."},
    {"n": 5, "from": "Lotshare", "verb": "orders", "object": {"name": "Key", "icon": "Document"}, "prep": "from", "to": "Keymaker"},
    {"n": 6, "from": "Keymaker", "verb": "sends", "object": {"name": "Key", "icon": "Document"}, "prep": "to", "to": "Renter"},
    {"n": 7, "from": "Renter", "verb": "opens", "object": {"name": "Barrier", "icon": "Info"}},
    {"n": 8, "from": "Lotshare", "verb": "sends", "object": {"name": "Self-invoice", "icon": "Euro"}, "prep": "to", "to": "Building owner",
     "note": "One per garage cost centre."}
  ]
}
""")


class KeepsEveryNoteBesideItsOwnShapeInAGarageRental(unittest.TestCase):
    NEXT_TO = 120

    def test_every_note_sits_next_to_its_own_shape_and_no_other_shape_is_nearer(self):
        nodes, _, notes, _ = model(GARAGE_RENTAL)
        gap = MakesRoomForNotesInACrowdedPicture.gap_between
        own = {n.name: gap(n, n.anchor) for n in notes}
        nearest = {n.name: min(nodes.values(), key=lambda s: gap(n, s)).name for n in notes}
        self.assertEqual(
            ({n.name: n.anchor.name for n in notes}, []),
            (nearest, [name for name, g in own.items() if g > self.NEXT_TO]),
        )

SETTLE = json.loads((Path(__file__).resolve().parent / "fixtures" / "settle-a-stalled-shipment.story.json").read_text())


class WrapsALongNoteWordAtItsCamelCase(unittest.TestCase):
    def test_a_word_wider_than_the_line_breaks_at_a_camel_case_boundary(self):
        lines = S.wrap_note("ShipmentStalledParcelSettledEvent", 20)

        self.assertGreater(len(lines), 1)
        self.assertTrue(all(len(line) <= 20 for line in lines), lines)
        self.assertEqual("".join(lines), "ShipmentStalledParcelSettledEvent")
        self.assertEqual(lines, ["ShipmentStalled", "ParcelSettledEvent"])

    def test_a_word_with_no_camel_boundary_is_cut_at_the_width(self):
        self.assertEqual(S.wrap_note("abcdefghij", 4), ["abcd", "efgh", "ij"])

    def test_ordinary_words_wrap_between_words_and_no_line_exceeds_the_width(self):
        text = "For 5 minutes, so a second dispatch with another key ParcelDeliveredEvent follows"
        lines = S.wrap_note(text, 17)

        self.assertTrue(all(len(line) <= 17 for line in lines), lines)
        self.assertEqual(" ".join(lines).replace("Parcel Delivered", "ParcelDelivered")
                         .replace("Delivered Event", "DeliveredEvent"), text)


class KeepsALongLabelAndANoteInsideTheirBoxes(unittest.TestCase):
    def setUp(self):
        self.nodes, self.edges, self.notes, _ = model(SETTLE)
        self.long = next(e for e in self.edges if e.label.startswith("with outcome Delivered"))

    def test_a_long_label_wraps_and_overlaps_no_icon_name_or_label(self):
        lines = self.long.label_lines
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(len(line) <= S.LABEL_CHARS for line in lines), lines)

        box = self.long.label_box
        for n in self.nodes.values():
            self.assertFalse(S._overlap(box, S._footprint(n), pad=0), f"label sits on {n.name!r}")
            self.assertFalse(S._overlap(box, n.box, pad=0), f"label sits on the icon of {n.name!r}")
            self.assertFalse(S._overlap(box, n.label_box, pad=0), f"label sits on the name of {n.name!r}")
        for o in self.edges:
            if o is not self.long and o.label:
                self.assertFalse(S._overlap(box, o.label_box, pad=0), f"label sits on {o.label!r}")

        with redirect_stderr(StringIO()):
            warnings = S.check_geometry(self.nodes, self.edges, self.notes, SETTLE["title"])
        self.assertEqual([w for w in warnings if "nowhere clear to sit" in w], [])

    def test_every_note_line_fits_the_note_box(self):
        self.assertTrue(self.notes)
        for note in self.notes:
            for line in note.lines:
                self.assertLessEqual(len(line), S.NOTE_CHARS, line)

    def test_the_identifiers_note_keeps_every_word_and_its_full_text_in_the_egon_file(self):
        note = next(n for n in self.notes if "ParcelDeliveredEvent" in n.text)

        joined = "".join(note.lines)
        self.assertIn("ParcelDeliveredEvent", joined)
        self.assertIn("ShipmentStalledParcelSettledEvent", joined)
        payload = S.build_egn(SETTLE, self.nodes, self.edges, self.notes, [], ICONS)
        texts = [el["text"] for el in payload["dst"] if el.get("type") == "domainStory:textAnnotation"]
        self.assertIn(note.text, texts)

    def test_a_fan_of_verbs_sits_nearest_its_own_arrow(self):
        shipping = by_name(self.nodes, "Shipping-service")
        fan = [e for e in self.edges if e.src is shipping and e.label]
        self.assertGreater(len(fan), 2)
        paths = {id(e): S.sample(e.path) for e in self.edges}

        for e in fan:
            x, y = e.label_at
            own = S._near_path(x, y, paths[id(e)])
            for o in self.edges:
                if o is not e:
                    self.assertLess(own, S._near_path(x, y, paths[id(o)]), f"{e.label!r} is nearer {o.label!r}")

        with redirect_stderr(StringIO()):
            warnings = S.check_geometry(self.nodes, self.edges, self.notes, SETTLE["title"])
        self.assertEqual([w for w in warnings if "sits nearer the arrow" in w], [])

    def test_a_verb_moved_beside_a_rival_arrow_is_reported_as_nearer_it(self):
        shipping = by_name(self.nodes, "Shipping-service")
        one, other = [e for e in self.edges if e.src is shipping and e.label][:2]
        pts = S.sample(other.path)
        x, y = pts[len(pts) // 2]
        _, _, w, h = one.label_box
        one.label_at = (x, y)
        one.label_box = (x - w / 2, y - h - 4, w, h)

        with redirect_stderr(StringIO()):
            warnings = S.check_geometry(self.nodes, self.edges, self.notes, SETTLE["title"])

        self.assertTrue(any(w.startswith(f"verb {one.label!r}") and ("sits nearer the arrow" in w
                                                                      or "is crossed by the arrow" in w)
                            for w in warnings), warnings)


# Its cast has one seating, which draws sentence 2 across sentence 6 until two work objects trade places
VISITOR_PAYS = {
    "title": "Visitor pays for a booking",
    "scope": {"granularity": "fine-grained", "time": "TO-BE", "purity": "digitalized"},
    "actors": [
        {"name": "Visitor", "icon": "Person"},
        {"name": "Booking site", "icon": "System"},
        {"name": "Payment system", "icon": "System"},
    ],
    "sentences": [
        {"n": 1, "from": "Visitor", "verb": "opens",
         "object": {"name": "Booking form", "icon": "Document"}, "prep": "on", "to": "Booking site"},
        {"n": 2, "from": "Visitor", "verb": "enters",
         "object": {"name": "Card number", "icon": "Keyboard"}, "prep": "in", "to": "Payment system"},
        {"n": 3, "from": "Payment system", "verb": "sends",
         "object": {"name": "Payment code", "icon": "Document"}, "prep": "to", "to": "Booking site"},
        {"n": 4, "from": "Booking site", "verb": "exchanges",
         "object": {"name": "Payment code", "icon": "Document"}, "prep": "at", "to": "Payment system"},
        {"n": 5, "from": "Payment system", "verb": "issues",
         "object": {"name": "Receipt", "icon": "Document"}, "prep": "to", "to": "Booking site"},
        {"n": 6, "from": "Booking site", "verb": "requests",
         "object": {"name": "Booking status", "icon": "Info"}, "prep": "from", "to": "Payment system"},
        {"n": 7, "from": "Booking site", "verb": "shows",
         "object": {"name": "Booking status", "icon": "Info"}, "prep": "to", "to": "Visitor"},
    ],
}


# No trade of places parts its crossing, only sliding one work object to free ground does
GUEST_IS_REFUSED = {
    "title": "Guest without a booking is refused a room key",
    "scope": {"granularity": "fine-grained", "time": "TO-BE", "purity": "digitalized"},
    "actors": [
        {"name": "Guest without a booking ID", "icon": "Person"},
        {"name": "Self check-in kiosk", "icon": "System"},
        {"name": "PMS", "icon": "System"},
    ],
    "sentences": [
        {"n": 1, "from": "Guest without a booking ID", "verb": "opens",
         "object": {"name": "Arrival", "icon": "Key"}, "prep": "on", "to": "Self check-in kiosk"},
        {"n": 2, "from": "Guest without a booking ID", "verb": "enters",
         "object": {"name": "Name and arrival date", "icon": "Keyboard"}, "prep": "in", "to": "PMS"},
        {"n": 3, "from": "PMS", "verb": "sends",
         "object": {"name": "Booking lookup code", "icon": "Document"},
         "prep": "to", "to": "Self check-in kiosk"},
        {"n": 4, "from": "Self check-in kiosk", "verb": "exchanges",
         "object": {"name": "Booking lookup code", "icon": "Document"}, "prep": "at", "to": "PMS"},
        {"n": 5, "from": "PMS", "verb": "refuses",
         "object": {"name": "Room key pin", "icon": "Security"}, "prep": "to", "to": "Self check-in kiosk",
         "note": "The PMS turns the request down as not_booked. A visitor on a day pass gets no pin either."},
        {"n": 6, "from": "Self check-in kiosk", "verb": "shows",
         "object": {"name": "No booking message", "icon": "Problem"},
         "prep": "to", "to": "Guest without a booking ID"},
    ],
}


def model_without_swaps(spec):
    with mock.patch.object(S, "_part_crossings", S._make_room_for_notes):
        return model(spec)


def drawn(nodes, edges, notes):
    return ([(n.key, n.cx, n.cy) for n in nodes.values()],
            [(e.path, e.label_at) for e in edges],
            [n.box for n in notes])


class MovesWorkObjectsOutOfCrossings(unittest.TestCase):
    def test_a_crossing_no_seating_removes_is_swapped_away(self):
        self.assertEqual(S._crossings(model_without_swaps(VISITOR_PAYS)[1]), 1)

        nodes, edges, notes, _ = model(VISITOR_PAYS)

        self.assertEqual(S._crossings(edges), 0)
        self.assertEqual(S.check_geometry(nodes, edges, notes, VISITOR_PAYS["title"], quiet=True), [])

    def test_a_crossing_no_swap_removes_is_slid_away(self):
        self.assertEqual(S._crossings(model_without_swaps(GUEST_IS_REFUSED)[1]), 1)
        with mock.patch.object(S, "_nudges", lambda nodes, edges: []):
            self.assertEqual(S._crossings(model(GUEST_IS_REFUSED)[1]), 1)

        nodes, edges, notes, _ = model(GUEST_IS_REFUSED)

        self.assertEqual(S._crossings(edges), 0)
        self.assertEqual(S.check_geometry(nodes, edges, notes, GUEST_IS_REFUSED["title"], quiet=True), [])

    def test_a_pinned_work_object_keeps_its_place_though_a_swap_would_part_the_arrows(self):
        # Every object pinned where it lands without the swaps, so only the pins forbid the trade
        places = [(-290, 60), (300, 180), (290, -200), (290, -60), (290, 60), (290, 300), (-290, -90)]
        spec = json.loads(json.dumps(VISITOR_PAYS))
        for sentence, (x, y) in zip(spec["sentences"], places):
            sentence["object"]["at"] = [x / S.PIN_X, y / S.PIN_Y]

        nodes, edges, _, _ = model(spec)

        self.assertEqual([(n.cx, n.cy) for n in nodes.values() if n.kind == "wo"], places)
        self.assertEqual(S._crossings(edges), 1)

    def test_a_story_without_crossings_is_drawn_as_before(self):
        for spec in (STORY, REPEATED_EXCHANGE):
            with self.subTest(spec["title"]):
                nodes, edges, notes, _ = model_without_swaps(spec)
                self.assertEqual(S._crossings(edges), 0)

                self.assertEqual(drawn(*model(spec)[:3]), drawn(nodes, edges, notes))

    def test_a_swapped_story_is_drawn_the_same_way_twice(self):
        self.assertEqual(render(VISITOR_PAYS), render(VISITOR_PAYS))


if __name__ == "__main__":
    unittest.main()
