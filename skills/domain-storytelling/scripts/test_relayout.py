#!/usr/bin/env python3
"""Run with: python3 test_relayout.py"""
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from unittest import mock

import layout_score as L
import relayout as R
import story2egn as S

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parent / "examples"
PAGE = HERE / "fixtures" / "lend-a-book.page.egn"
GEOMETRY = {"x", "y", "width", "height", "waypoints"}
FREE_NOTE = "shape_p18"
FRAMED = HERE / "fixtures" / "framed-library.page.egn"
# Drawn by hand at the workshop page, and what relayout.py made of it when it always drew from blank
DIGITAL_KEY = HERE / "fixtures" / "digital-key.hand.egn"
DIGITAL_KEY_FROM_BLANK = HERE / "fixtures" / "digital-key.from-blank.egn"


def page():
    return json.loads(PAGE.read_text(encoding="utf-8"))


def without_geometry(el):
    return {k: v for k, v in el.items() if k not in GEOMETRY}


def ids(doc):
    return [el.get("id") for el in doc["dst"]]


def by_name(doc, name):
    return [el for el in doc["dst"] if el.get("name") == name and "x" in el]


def by_id(doc, eid):
    return next(el for el in doc["dst"] if el.get("id") == eid)


def shape(eid, kind, name):
    return {"type": f"domainStory:{kind}", "name": name, "id": eid, "x": 0, "y": 0}


def arrow(eid, source, target, name, number=None):
    return {"type": R.ACTIVITY, "name": name, "id": eid, "source": source, "target": target,
            "number": number, "waypoints": [{"x": 0, "y": 0}, {"x": 0, "y": 0}]}


def note(eid, text="Due back after three weeks"):
    return {"type": R.NOTE, "name": "", "id": eid, "x": 0, "y": 0, "text": text,
            "width": 180, "height": 60}


def line(eid, source, target):
    return {"type": R.CONNECTION, "name": "", "id": eid, "source": source, "target": target,
            "waypoints": [{"x": 0, "y": 0}, {"x": 0, "y": 0}]}


def centre(el):
    return (el["x"] + el.get("width", S.SHAPE) / 2, el["y"] + el.get("height", S.SHAPE) / 2)


def distance(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def nearest_shape_ids(doc, note_id):
    """The ids of the shapes whose drawn centre is nearest the note's, as it stands in doc."""
    here = centre(by_id(doc, note_id))
    shapes = [el for el in doc["dst"] if el.get("type", "").startswith((R.ACTOR, R.WORK_OBJECT))]
    best = min(distance(here, centre(el)) for el in shapes)
    return [el["id"] for el in shapes if distance(here, centre(el)) == best]


def reaches_box(point, box, slack=2):
    return (box["x"] - slack <= point["x"] <= box["x"] + box["width"] + slack
            and box["y"] - slack <= point["y"] <= box["y"] + box["height"] + slack)


def library_story(*extra):
    return {"domain": {}, "dst": [
        shape("m", "actorPerson", "Member"), shape("l", "actorPerson", "Librarian"),
        shape("form", "workObject", "Form"), shape("folder", "workObject", "Folder"),
        shape("card", "workObject", "Index card"),
        arrow("a1", "m", "form", "fills in", 1),
        arrow("a2", "l", "folder", "files", 2),
        arrow("a3", "folder", "card", "with"),
        arrow("a4", "card", "m", "for"),
        arrow("a5", "form", "card", "references"),
        *extra]}


class LaysOutAGeneratedStoryAsItWasDrawn(unittest.TestCase):
    def test_every_example_comes_back_byte_for_byte(self):
        specs = sorted(EXAMPLES.glob("*.story.json"))
        self.assertIn("grouped-refund.story.json", [p.name for p in specs])
        for path in specs:
            with self.subTest(story=path.name), tempfile.TemporaryDirectory() as tmp:
                with redirect_stderr(StringIO()):
                    written = S.generate(path, ["egn"], tmp, False)
                egn = next(Path(w) for w in written if str(w).endswith(".egn"))
                original = egn.read_text(encoding="utf-8")
                out, _ = R.relayout(json.loads(original))
                self.assertEqual(out, json.loads(original))
                self.assertEqual(R.dump(out), original)


class ChangesGeometryOnly(unittest.TestCase):
    def setUp(self):
        self.doc = page()
        self.out, self.untouched = R.relayout(self.doc)

    def test_the_input_document_is_left_alone(self):
        self.assertEqual(self.doc, page())

    def test_elements_keep_their_count_and_id_order(self):
        self.assertEqual(ids(self.out), ids(self.doc))

    def test_everything_but_geometry_is_equal_and_in_the_same_key_order(self):
        for before, after in zip(self.doc["dst"], self.out["dst"]):
            with self.subTest(element=before.get("id") or list(before)):
                self.assertEqual(without_geometry(after), without_geometry(before))
                self.assertEqual(list(without_geometry(after)), list(without_geometry(before)))

    def test_activities_keep_their_number_name_and_ends(self):
        before = [e for e in self.doc["dst"] if e.get("type") == R.ACTIVITY]
        after = [e for e in self.out["dst"] if e.get("type") == R.ACTIVITY]
        self.assertEqual(len(before), 8)
        for b, a in zip(before, after):
            for key in ("number", "name", "source", "target"):
                self.assertEqual(a[key], b[key], f"{b['id']} {key}")
        self.assertIsNone(after[1]["number"])

    def test_two_actors_with_one_name_stay_two_shapes_in_different_places(self):
        librarians = by_name(self.out, "Librarian")
        self.assertEqual({el["id"] for el in librarians}, {"shape_p1", "shape_p2"})
        self.assertNotEqual((librarians[0]["x"], librarians[0]["y"]),
                            (librarians[1]["x"], librarians[1]["y"]))

    def test_shapes_no_longer_sit_stacked_at_the_origin(self):
        shapes = [el for el in self.out["dst"] if el.get("type", "").startswith(R.ACTOR)
                  or el.get("type", "").startswith(R.WORK_OBJECT)]
        self.assertGreater(len({(el["x"], el["y"]) for el in shapes}), 1)
        self.assertNotEqual({(el["x"], el["y"]) for el in shapes}, {(0, 0)})

    def test_every_activity_gets_two_waypoints(self):
        for el in self.out["dst"]:
            if el.get("type") == R.ACTIVITY:
                self.assertEqual(len(el["waypoints"]), 2, el["id"])

    def test_a_note_joined_to_a_shape_is_placed_with_its_line(self):
        note, line = by_id(self.out, "shape_p17"), by_id(self.out, "connection_p19")
        self.assertNotEqual((note["x"], note["y"]), (0, 0))
        self.assertGreaterEqual(len(line["waypoints"]), 2)
        self.assertNotIn("shape_p17", self.untouched)

    def test_a_note_joined_to_nothing_is_placed_beside_its_nearest_shape_and_gets_no_line(self):
        free = by_id(self.out, FREE_NOTE)
        self.assertNotIn(FREE_NOTE, self.untouched)
        self.assertNotEqual((free["x"], free["y"]), (40, 900))
        self.assertEqual([e["id"] for e in self.out["dst"] if e.get("type") == R.CONNECTION],
                         [e["id"] for e in self.doc["dst"] if e.get("type") == R.CONNECTION])
        nearest = by_id(self.out, nearest_shape_ids(self.doc, FREE_NOTE)[0])
        self.assertLess(distance(centre(free), centre(nearest)), S.NOTE_W + S.SHAPE)

    def test_nothing_is_left_where_it_was(self):
        self.assertEqual(self.untouched, [])

    def test_laying_the_result_out_again_changes_nothing(self):
        again, _ = R.relayout(self.out)
        self.assertEqual(again, self.out)


class ReadsSentencesFromTheArrows(unittest.TestCase):
    def setUp(self):
        self.nodes, self.edges, self.notes, self.groups = R.read_story(page()["dst"])
        self.edge = {e.eid: e for e in self.edges}

    def test_an_arrow_that_says_is_owed_by_is_a_relation(self):
        self.assertTrue(self.edge["connection_p11"].structural)

    def test_the_to_that_closes_a_sentence_is_part_of_it(self):
        self.assertFalse(self.edge["connection_p10"].structural)
        self.assertEqual(self.edge["connection_p10"].step, 1)

    def test_a_based_on_hop_and_its_closing_arrow_belong_to_their_sentence(self):
        for eid in ("connection_p13", "connection_p14"):
            self.assertFalse(self.edge[eid].structural, eid)
            self.assertEqual(self.edge[eid].step, 2, eid)

    def test_a_work_object_spoke_names_the_actors_of_its_sentence(self):
        self.assertEqual(set(self.nodes["shape_p4"].spoke), {"shape_p3", "shape_p1"})
        self.assertEqual(set(self.nodes["shape_p6"].spoke), {"shape_p1", "shape_p3"})

    def test_a_references_arrow_between_work_objects_is_a_relation_not_a_hop(self):
        _, edges, _, _ = R.read_story(library_story()["dst"])
        edge = {e.eid: e for e in edges}
        self.assertTrue(edge["a5"].structural)
        for eid in ("a3", "a4"):
            self.assertFalse(edge[eid].structural, eid)
            self.assertEqual(edge[eid].step, 2, eid)

    def test_an_index_card_reached_through_a_hop_still_names_its_sentences_actors(self):
        nodes, _, _, _ = R.read_story(library_story()["dst"])
        self.assertEqual(set(nodes["card"].spoke), {"l", "m"})

    def test_the_two_librarians_are_read_as_two_nodes(self):
        self.assertEqual([n.name for n in self.nodes.values()].count("Librarian"), 2)

    def test_a_note_with_no_line_is_anchored_to_its_nearest_shape_and_has_no_links(self):
        self.assertEqual([n.eid for n in self.notes], ["shape_p17", FREE_NOTE])
        joined, free = self.notes
        self.assertTrue(joined.links)
        self.assertEqual(free.links, [])
        self.assertIn(free.anchor.key, nearest_shape_ids(page(), FREE_NOTE))


class PlacesNotesJoinedByConnections(unittest.TestCase):
    def test_a_line_that_starts_at_the_note_starts_inside_it_and_ends_outside(self):
        doc = library_story(note("n"), line("c", "n", "folder"))
        out, _ = R.relayout(doc)
        box, waypoints = by_id(out, "n"), by_id(out, "c")["waypoints"]
        self.assertTrue(reaches_box(waypoints[0], box))
        self.assertFalse(reaches_box(waypoints[-1], box))

    def test_both_lines_of_a_note_joined_to_two_shapes_are_drawn_again_to_it(self):
        doc = library_story(note("n"), line("c1", "folder", "n"), line("c2", "n", "form"))
        out, _ = R.relayout(doc)
        box = by_id(out, "n")
        for cid in ("c1", "c2"):
            with self.subTest(connection=cid):
                waypoints = by_id(out, cid)["waypoints"]
                self.assertNotEqual(waypoints, by_id(doc, cid)["waypoints"])
                self.assertTrue(reaches_box(waypoints[0], box) or reaches_box(waypoints[-1], box))

    def test_the_line_to_the_second_shape_goes_round_a_shape_standing_in_its_way(self):
        doc = library_story(note("n"), line("c1", "m", "n"), line("c2", "n", "l"))
        out, _ = R.relayout(doc)
        waypoints = by_id(out, "c2")["waypoints"]
        box = by_id(out, "folder")
        self.assertGreater(len(waypoints), 2)
        for start, end in zip(waypoints, waypoints[1:]):
            for step in range(101):
                point = {"x": start["x"] + (end["x"] - start["x"]) * step / 100,
                         "y": start["y"] + (end["y"] - start["y"]) * step / 100}
                self.assertFalse(reaches_box(point, {**box, "width": 76, "height": 76}, slack=0))


def box(el):
    return (el["x"], el["y"], el.get("width", S.SHAPE), el.get("height", S.SHAPE))


def overlaps(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def contains(outer, inner):
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and inner[0] + inner[2] <= outer[0] + outer[2] and inner[1] + inner[3] <= outer[1] + outer[3])


MEMBERS = {"shape_g1": {"shape_f1", "shape_f3", "shape_f5"},
           "shape_g2": {"shape_f2", "shape_f7"},
           "shape_g3": {"shape_f6"}}
EMPTY_FRAME, UNFRAMED_SHAPE = "shape_g4", "shape_f8"
NOTE_OF_MEMBER, NOTE_OF_UNFRAMED = "shape_n1", "shape_n2"


class KeepsShapesInTheFramesDrawnRoundThem(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(FRAMED.read_text(encoding="utf-8"))
        self.out, self.untouched = R.relayout(self.doc)

    def frame(self, gid):
        return box(by_id(self.out, gid))

    def test_every_member_stays_inside_its_own_frame_with_the_smallest_frame_winning(self):
        for gid, members in MEMBERS.items():
            for sid in members:
                with self.subTest(frame=gid, shape=sid):
                    cx, cy = centre(by_id(self.out, sid))
                    x, y, w, h = self.frame(gid)
                    self.assertTrue(x <= cx <= x + w and y <= cy <= y + h)

    def test_no_shape_overlaps_a_frame_it_does_not_belong_to(self):
        for gid in MEMBERS:
            for el in self.out["dst"]:
                if el.get("type", "").startswith((R.ACTOR, R.WORK_OBJECT)) \
                        and el["id"] not in MEMBERS[gid]:
                    with self.subTest(frame=gid, shape=el["id"]):
                        self.assertFalse(overlaps(box(el), self.frame(gid)))

    def test_no_two_frames_overlap(self):
        gids = list(MEMBERS)
        for i, a in enumerate(gids):
            for b in gids[i + 1:]:
                with self.subTest(frames=(a, b)):
                    self.assertFalse(overlaps(self.frame(a), self.frame(b)))

    def test_the_note_of_a_framed_member_lies_inside_its_frame(self):
        self.assertTrue(contains(self.frame("shape_g1"), box(by_id(self.out, NOTE_OF_MEMBER))))

    def test_the_note_of_an_unframed_shape_stays_out_of_every_frame(self):
        note = box(by_id(self.out, NOTE_OF_UNFRAMED))
        for gid in MEMBERS:
            with self.subTest(frame=gid):
                self.assertFalse(overlaps(note, self.frame(gid)))

    def test_an_empty_frame_keeps_its_size_and_goes_below_everything_else(self):
        empty, before = by_id(self.out, EMPTY_FRAME), by_id(self.doc, EMPTY_FRAME)
        self.assertEqual((empty["width"], empty["height"]), (before["width"], before["height"]))
        for el in self.out["dst"]:
            if "x" in el and el["id"] != EMPTY_FRAME:
                with self.subTest(element=el["id"]):
                    self.assertGreaterEqual(empty["y"], box(el)[1] + box(el)[3])

    def test_a_frame_holding_an_actor_with_no_name_is_laid_out_without_error(self):
        doc = {"domain": {}, "dst": [
            {**shape("a", "actorPerson", ""), "x": 40, "y": 40},
            {**shape("b", "actorPerson", "Librarian"), "x": 500, "y": 40},
            arrow("c1", "a", "b", "calls", 1),
            {"type": R.GROUP, "name": "Desk", "id": "g", "x": 0, "y": 0, "width": 200, "height": 200}]}
        out, untouched = R.relayout(doc)
        x, y, w, h = box(by_id(out, "g"))
        cx, cy = centre(by_id(out, "a"))
        self.assertTrue(x <= cx <= x + w and y <= cy <= y + h)

    def test_a_frame_that_lists_its_members_takes_no_shape_that_merely_sits_inside_it(self):
        doc = {"domain": {}, "dst": [
            {**shape("a", "actorPerson", "Member"), "x": 40, "y": 40},
            {**shape("b", "actorPerson", "Librarian"), "x": 120, "y": 120},
            arrow("c1", "a", "b", "asks", 1),
            {"type": R.GROUP, "name": "Desk", "id": "g", "x": 0, "y": 0, "width": 300, "height": 300,
             "children": ["a"]}]}
        out, untouched = R.relayout(doc)
        self.assertFalse(overlaps(box(by_id(out, "b")), box(by_id(out, "g"))))
        cx, cy = centre(by_id(out, "a"))
        x, y, w, h = box(by_id(out, "g"))
        self.assertTrue(x <= cx <= x + w and y <= cy <= y + h)

    def test_everything_but_geometry_is_unchanged_and_the_layout_is_stable(self):
        self.assertEqual(self.untouched, [])
        for before, after in zip(self.doc["dst"], self.out["dst"]):
            self.assertEqual(without_geometry(after), without_geometry(before))
        again, _ = R.relayout(self.out)
        self.assertEqual(again, self.out)


class CommandLine(unittest.TestCase):
    def run_main(self, *argv):
        err = StringIO()
        with redirect_stderr(err):
            code = R.main([str(a) for a in argv])
        return code, err.getvalue()

    def test_writes_the_laid_out_story_to_the_file_named_by_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tidied.egn"
            code, _ = self.run_main(PAGE, "--out", target)
            self.assertEqual(code, 0)
            self.assertEqual(ids(json.loads(target.read_text(encoding="utf-8"))), ids(page()))

    def test_warns_about_nothing_when_every_note_can_be_placed(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, err = self.run_main(PAGE, "--out", Path(tmp) / "t.egn")
        self.assertEqual([line for line in err.splitlines() if line.startswith("warning:")], [])

    def test_refuses_a_json_file_that_is_not_an_egon_story(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.egn"
            bad.write_text("[]", encoding="utf-8")
            code, err = self.run_main(bad)
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


class PrintsOnlyTheGeometryThatMoved(unittest.TestCase):
    def setUp(self):
        self.doc = page()
        self.out, _ = R.relayout(self.doc)
        self.patch = R.geometry_patch(self.doc, self.out)

    def patch_output(self, *argv):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = R.main([str(a) for a in argv])
        return code, out.getvalue()

    def test_a_generated_story_gives_an_empty_patch(self):
        examples = sorted(EXAMPLES.glob("*.egn"))
        self.assertTrue(examples)
        for path in examples:
            with self.subTest(story=path.name):
                code, text = self.patch_output(path, "--patch")
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(text), {})

    def test_the_patch_is_keyed_by_element_id_with_geometry_fields_only(self):
        self.assertTrue(self.patch)
        for eid, fields in self.patch.items():
            with self.subTest(element=eid):
                self.assertTrue(fields)
                self.assertLessEqual(set(fields), GEOMETRY)

    def test_every_value_equals_the_one_the_laid_out_file_has(self):
        for eid, fields in self.patch.items():
            for key, value in fields.items():
                with self.subTest(element=eid, field=key):
                    self.assertEqual(value, by_id(self.out, eid)[key])

    def test_applying_the_patch_to_the_input_gives_the_laid_out_story(self):
        applied = json.loads(json.dumps(self.doc))
        for eid, fields in self.patch.items():
            by_id(applied, eid).update(fields)
        self.assertEqual(applied, self.out)

    def test_a_story_that_is_already_laid_out_gives_an_empty_patch(self):
        self.assertEqual(R.geometry_patch(self.out, R.relayout(self.out)[0]), {})

    def test_a_shape_moved_by_hand_stays_and_only_its_own_lines_are_drawn_again(self):
        moved = json.loads(json.dumps(self.out))
        target = next(el for el in moved["dst"] if el.get("type", "").startswith(R.ACTOR))
        target["x"] += 37
        patch = R.geometry_patch(moved, R.relayout(moved)[0])
        self.assertNotIn(target["id"], patch)
        self.assertTrue(patch)
        for eid, fields in patch.items():
            with self.subTest(element=eid):
                self.assertIn(target["id"], (by_id(moved, eid).get("source"), by_id(moved, eid).get("target")))
                self.assertEqual(set(fields), {"waypoints"})

    def test_the_command_line_prints_the_patch_as_json_and_succeeds(self):
        code, text = self.patch_output(PAGE, "--patch")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text), self.patch)

    def test_a_patch_written_over_the_story_is_refused_and_the_story_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / PAGE.name
            copy.write_bytes(PAGE.read_bytes())
            before = copy.read_bytes()
            err = StringIO()
            with redirect_stdout(StringIO()), redirect_stderr(err):
                code = R.main([str(copy), "--patch", "--out", str(copy)])
            self.assertEqual(code, 1)
            self.assertIn("error:", err.getvalue())
            self.assertEqual(copy.read_bytes(), before)

    def test_a_patch_written_to_a_hard_link_of_the_story_is_refused_and_the_story_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / PAGE.name
            copy.write_bytes(PAGE.read_bytes())
            link = Path(tmp) / "linked.egn"
            os.link(copy, link)
            before = copy.read_bytes()
            err = StringIO()
            with redirect_stdout(StringIO()), redirect_stderr(err):
                code = R.main([str(copy), "--patch", "--out", str(link)])
            self.assertEqual(code, 1)
            self.assertIn("error:", err.getvalue())
            self.assertEqual(copy.read_bytes(), before)

    def test_a_patch_written_to_a_new_path_is_written_and_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "patch.json"
            code, _ = self.patch_output(PAGE, "--patch", "--out", target)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), self.patch)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def shapes_of(doc):
    return {el["id"]: (el["x"], el["y"]) for el in doc["dst"]
            if el.get("type", "").startswith((R.ACTOR, R.WORK_OBJECT))}


class ScoresALayoutAsDrawn(unittest.TestCase):
    def two_arrows(self, second):
        return {"dst": [
            {**shape("a", "actorPerson", "A"), "x": 0, "y": 0},
            {**shape("b", "actorPerson", "B"), "x": 400, "y": 400},
            {**shape("c", "actorPerson", "C"), "x": 0, "y": 400},
            {**shape("d", "actorPerson", "D"), "x": 400, "y": 0},
            {**arrow("ab", "a", "b", "", 1), "waypoints": [{"x": 76, "y": 76}, {"x": 400, "y": 400}]},
            {**arrow("cd", "c", "d", "", 2), "waypoints": second}]}

    def test_two_arrows_that_cross_count_once(self):
        crossing = self.two_arrows([{"x": 76, "y": 400}, {"x": 400, "y": 76}])
        self.assertEqual(L.score(crossing)["crossings"], 1)

    def test_an_arrow_left_at_the_origin_counts_as_undrawn(self):
        self.assertEqual(L.score(self.two_arrows([{"x": 0, "y": 0}, {"x": 0, "y": 0}]))["undrawn"], 1)

    def test_two_shapes_on_one_spot_overlap(self):
        self.assertEqual(L.score({"dst": [shape("a", "actorPerson", "A"), shape("b", "actorPerson", "B")]})
                         ["overlaps"], 1)

    def test_steps_drawn_against_the_reading_direction_count(self):
        def row(numbers):
            actors = [{**shape(k, "actorPerson", k), "x": 400 * i, "y": 0} for i, k in enumerate("abcd")]
            steps = [{**arrow(f"s{i}", a, b, "", n),
                      "waypoints": [{"x": 400 * i + 76, "y": 38}, {"x": 400 * i + 400, "y": 38}]}
                     for i, (a, b, n) in enumerate(zip("abc", "bcd", numbers))]
            return {"dst": actors + steps}
        self.assertEqual(L.score(row([1, 2, 3]))["against_order"], 0)
        self.assertEqual(L.score(row([3, 2, 1]))["against_order"], 0)
        self.assertEqual(L.score(row([1, 3, 2]))["against_order"], 1)

    def test_a_note_far_from_its_shape_costs_more_than_one_beside_it(self):
        def with_note(x):
            return {"dst": [{**shape("a", "actorPerson", "A"), "x": 0, "y": 0},
                            {**note("n"), "x": x, "y": 0},
                            {**line("l", "a", "n"), "waypoints": [{"x": 76, "y": 30}, {"x": x, "y": 30}]}]}
        self.assertGreater(L.score(with_note(600))["cost"], L.score(with_note(120))["cost"])


    def test_a_line_that_crosses_another_at_one_of_its_bends_counts(self):
        bent = [(0, 0), (5, 5), (10, 10)]
        self.assertTrue(L._polylines_cross(bent, [(0, 10), (10, 0)]))
        self.assertFalse(L._polylines_cross([(0, 0), (5, 5), (-5, 5)], [(0, 10), (10, 0)]))

    def test_two_lines_that_cross_where_both_bend_count(self):
        self.assertTrue(L._polylines_cross([(0, 0), (5, 5), (10, 10)], [(0, 10), (5, 5), (10, 0)]))
        self.assertFalse(L._polylines_cross([(0, 0), (5, 5), (10, 0)], [(0, 10), (5, 5), (10, 10)]))

    def test_steps_numbered_as_text_are_read_in_order_too(self):
        actors = [{**shape(k, "actorPerson", k), "x": 400 * i, "y": 0} for i, k in enumerate("abcd")]
        steps = [{**arrow(f"s{i}", a, b, "", n),
                  "waypoints": [{"x": 400 * i + 76, "y": 38}, {"x": 400 * i + 400, "y": 38}]}
                 for i, (a, b, n) in enumerate(zip("abc", "bcd", ["1", "3", "2"]))]
        self.assertEqual(L.score({"dst": actors + steps})["against_order"], 1)


class TidiesAHandDrawnStoryInPlace(unittest.TestCase):
    def setUp(self):
        self.doc = load(DIGITAL_KEY)
        self.out, self.untouched = R.relayout(self.doc)

    def test_drawing_the_story_from_blank_scores_worse_than_the_hand_layout(self):
        self.assertGreater(L.score(load(DIGITAL_KEY_FROM_BLANK))["cost"], L.score(self.doc)["cost"])

    def test_the_arranged_story_scores_better_than_the_hand_layout(self):
        self.assertLess(L.score(self.out)["cost"], L.score(self.doc)["cost"])

    def test_every_shape_stays_where_it_was_drawn(self):
        self.assertEqual(shapes_of(self.out), shapes_of(self.doc))

    def test_a_note_that_drifted_from_its_shape_comes_back_beside_it(self):
        note_on_service = "shape_2z9h84tc53"
        service = by_id(self.out, "shape_1cdla7eu2n")
        self.assertGreater(L._gap(L._box(by_id(self.doc, note_on_service)), L._extent(service)), S.NOTE_GAP)
        self.assertLessEqual(L._gap(L._box(by_id(self.out, note_on_service)), L._extent(service)), S.NOTE_GAP)

    def test_arranging_it_again_changes_nothing(self):
        self.assertEqual(R.relayout(self.out)[0], self.out)


def drawn(eid, source, target, points):
    return {**(arrow(eid, source, target, "") if eid.startswith("a") else line(eid, source, target)),
            "waypoints": [{"x": x, "y": y} for x, y in points]}


def covers(a, b):
    return L._overlap(L._inset(L._box(a) if a.get("type") == R.NOTE else L._extent(a), 2),
                      L._inset(L._box(b) if b.get("type") == R.NOTE else L._extent(b), 2))


class MendsAHandDrawnStoryWithoutBreakingIt(unittest.TestCase):
    def test_a_note_does_not_land_on_an_arrow_drawn_again(self):
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**shape("q", "actorPerson", "Q"), "x": 800, "y": 0},
                       arrow("a1", "p", "q", "asks"),
                       {**note("n"), "x": 500, "y": 0},
                       drawn("l1", "p", "n", [(76, 30), (500, 30)])]}
        out, _ = R.relayout(doc)
        points = L._points(by_id(out, "a1"))
        self.assertFalse(any(L._segment_hits_box(points[i], points[i + 1], L._box(by_id(out, "n")))
                             for i in range(len(points) - 1)))

    def test_a_note_that_covers_its_own_shape_moves_off_it(self):
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**note("n"), "x": 60, "y": 0},
                       drawn("l1", "p", "n", [(76, 30), (60, 30)])]}
        out, _ = R.relayout(doc)
        self.assertFalse(covers(by_id(out, "n"), by_id(out, "p")))

    def test_a_note_with_no_line_that_covers_a_shape_moves_off_it_and_gets_no_line(self):
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**note("n"), "x": 20, "y": 20}]}
        out, _ = R.relayout(doc)
        self.assertFalse(covers(by_id(out, "n"), by_id(out, "p")))
        self.assertEqual(len(out["dst"]), 2)

    def test_a_shape_pushed_apart_stays_wholly_inside_its_frame(self):
        frame = {"type": R.GROUP, "id": "f", "name": "", "x": -20, "y": -20, "width": 140, "height": 400}
        doc = {"dst": [frame, {**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**shape("q", "actorPerson", "Q"), "x": 60, "y": 0}]}
        out, _ = R.relayout(doc)
        self.assertFalse(covers(by_id(out, "p"), by_id(out, "q")))
        for sid in "pq":
            self.assertTrue(R._within(L._extent(by_id(out, sid)), R._frame_box(frame)), sid)

    def test_a_line_between_two_shapes_is_left_as_drawn(self):
        stray = drawn("c1", "p", "q", [(0, 0), (0, 0)])
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**shape("q", "actorPerson", "Q"), "x": 400, "y": 0},
                       drawn("a1", "p", "q", [(76, 38), (400, 38)]), stray,
                       {**note("n"), "x": 0, "y": 600}, drawn("l1", "p", "n", [(38, 76), (38, 600)])]}
        out, untouched, _ = R.arrange(doc)
        self.assertIn("c1", untouched)
        self.assertEqual(by_id(out, "c1")["waypoints"], stray["waypoints"])

    def test_arrows_that_lead_nowhere_leave_the_drawn_shapes_where_they_are(self):
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**shape("q", "actorPerson", "Q"), "x": 1400, "y": 900},
                       drawn("a1", "p", "q", [(76, 76), (1400, 900)]),
                       arrow("a2", "p", "gone", "asks"), arrow("a3", "gone", "q", "tells")]}
        out, _ = R.relayout(doc)
        self.assertEqual([(by_id(out, k)["x"], by_id(out, k)["y"]) for k in "pq"], [(0, 0), (1400, 900)])

    def test_a_note_brought_back_stands_no_nearer_another_shape_than_its_own(self):
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**shape("q", "actorPerson", "Q"), "x": 290, "y": 0},
                       {**note("n"), "x": 600, "y": 0},
                       drawn("l1", "p", "n", [(76, 30), (600, 30)])]}
        out, _ = R.relayout(doc)
        box = L._box(by_id(out, "n"))
        self.assertLessEqual(L._gap(box, L._extent(by_id(out, "p"))), L._gap(box, L._extent(by_id(out, "q"))))

    def test_a_note_an_arrow_drawn_again_runs_through_moves_out_of_its_way(self):
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**shape("q", "actorPerson", "Q"), "x": 800, "y": 0},
                       arrow("a1", "p", "q", "asks"),
                       {**note("n"), "x": 100, "y": 0},
                       drawn("l1", "p", "n", [(76, 30), (100, 30)])]}
        out, _ = R.relayout(doc)
        points = L._points(by_id(out, "a1"))
        self.assertFalse(any(L._segment_hits_box(points[i], points[i + 1], L._inset(L._box(by_id(out, "n")), 4))
                             for i in range(len(points) - 1)))

    def test_a_frame_grows_round_a_member_that_sticks_out_of_it(self):
        frame = {"type": R.GROUP, "id": "f", "name": "", "x": -10, "y": -10, "width": 75, "height": 75}
        doc = {"dst": [frame, {**shape("p", "actorPerson", "Person"), "x": 0, "y": 0}]}
        out, _ = R.relayout(doc)
        self.assertTrue(R._within(L._extent(by_id(out, "p")), R._frame_box(by_id(out, "f"))))
        self.assertEqual((by_id(out, "p")["x"], by_id(out, "p")["y"]), (0, 0))

    def test_a_note_line_leaving_a_shape_downwards_starts_below_its_name(self):
        doc = {"dst": [{**shape("p", "actorPerson", "Person"), "x": 0, "y": 0},
                       {**note("n"), "x": -52, "y": 600},
                       drawn("l1", "p", "n", [(38, 76), (38, 600)])]}
        out, _ = R.relayout(doc)
        start = L._points(by_id(out, "l1"))[0]
        _, y, _, h = L._extent(by_id(out, "p"))
        self.assertGreaterEqual(start[1], y + h)

    def test_a_note_with_no_line_moved_off_a_shape_keeps_that_shape_as_its_nearest(self):
        doc = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                       {**shape("q", "actorPerson", "Q"), "x": 90, "y": 100},
                       {**note("n"), "x": 0, "y": 30}]}
        out, _ = R.relayout(doc)
        self.assertEqual(R._nearest_shape(by_id(out, "n"), R._shapes(out["dst"]))["id"], "p")

    def test_a_frame_grows_round_a_member_it_names_outside_it(self):
        frame = {"type": R.GROUP, "id": "f", "name": "", "x": 0, "y": 0, "width": 200, "height": 200,
                 "children": ["p"]}
        doc = {"dst": [frame, {**shape("p", "actorPerson", "P"), "x": 240, "y": 50}]}
        out, _ = R.relayout(doc)
        self.assertTrue(R._within(L._extent(by_id(out, "p")), R._frame_box(by_id(out, "f"))))

    def test_a_note_outside_its_shape_s_frame_comes_inside(self):
        frame = {"type": R.GROUP, "id": "f", "name": "", "x": 0, "y": 0, "width": 400, "height": 300}
        doc = {"dst": [frame, {**shape("p", "actorPerson", "P"), "x": 300, "y": 100},
                       {**note("n"), "x": 410, "y": 100},
                       drawn("l1", "p", "n", [(376, 130), (410, 130)])]}
        out, _ = R.relayout(doc)
        self.assertTrue(R._within(L._box(by_id(out, "n")), R._frame_box(by_id(out, "f"))))

    def test_an_element_no_layout_can_place_is_named_whether_or_not_the_layout_changes(self):
        mystery = {"type": "domainStory:mystery", "id": "m"}
        tidy = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0}, mystery]}
        stacked = {"dst": [{**shape("p", "actorPerson", "P"), "x": 0, "y": 0},
                           {**shape("q", "actorPerson", "Q"), "x": 300, "y": 0},
                           {**shape("r", "actorPerson", "R"), "x": 600, "y": 0},
                           {**shape("s", "actorPerson", "S"), "x": 610, "y": 10}, mystery]}
        for doc in (tidy, stacked):
            self.assertEqual(R.arrange(doc)[1], ["m"])


class NeverReturnsAWorseLayout(unittest.TestCase):
    def test_no_fixture_comes_back_scoring_worse(self):
        for path in sorted((HERE / "fixtures").glob("*.egn")):
            with self.subTest(story=path.name), redirect_stderr(StringIO()):
                doc = load(path)
                self.assertLessEqual(L.score(R.relayout(doc)[0])["cost"], L.score(doc)["cost"])

    def test_a_worse_arrangement_is_refused_and_the_story_comes_back_as_it_was(self):
        doc = load(DIGITAL_KEY)
        worse = json.loads(json.dumps(doc))
        for el in worse["dst"]:
            if el.get("type", "").startswith(R.ACTOR):
                el["x"], el["y"] = 0, 0
        with mock.patch.object(R, "tidy", return_value=worse):
            out, untouched, kept = R.arrange(doc)
        self.assertEqual(out, doc)
        self.assertEqual(untouched, [])
        self.assertIn("already tidy", kept)

    def test_the_command_line_prints_an_empty_patch_and_says_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            tidied = Path(tmp) / "tidied.egn"
            tidied.write_text(R.dump(R.relayout(load(DIGITAL_KEY))[0]), encoding="utf-8")
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = R.main([str(tidied), "--patch"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), {})
        self.assertIn("kept: tidied.egn: the drawing is already tidy", err.getvalue())


if __name__ == "__main__":
    unittest.main()
