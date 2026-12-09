#!/usr/bin/env python3
"""Run with: python3 test_relayout.py"""
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

import relayout as R
import story2egn as S

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parent / "examples"
PAGE = HERE / "fixtures" / "lend-a-book.page.egn"
GEOMETRY = {"x", "y", "width", "height", "waypoints"}
UNANCHORED_NOTE = "shape_p18"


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


def stories_without_groups():
    return [p for p in sorted(EXAMPLES.glob("*.story.json"))
            if "groups" not in json.loads(p.read_text(encoding="utf-8"))]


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
    def test_every_ungrouped_example_comes_back_byte_for_byte(self):
        specs = stories_without_groups()
        self.assertTrue(specs)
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

    def test_a_note_joined_to_nothing_is_reported_and_stays_where_it_was(self):
        self.assertIn(UNANCHORED_NOTE, self.untouched)
        self.assertEqual(by_id(self.out, UNANCHORED_NOTE), by_id(self.doc, UNANCHORED_NOTE))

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

    def test_only_the_note_with_a_line_becomes_a_note(self):
        self.assertEqual([n.eid for n in self.notes], ["shape_p17"])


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

    def test_warns_about_the_note_it_cannot_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, err = self.run_main(PAGE, "--out", Path(tmp) / "t.egn")
        warnings = [line for line in err.splitlines() if line.startswith("warning:")]
        self.assertEqual(len(warnings), 1)
        self.assertIn(UNANCHORED_NOTE, warnings[0])

    def test_refuses_a_json_file_that_is_not_an_egon_story(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.egn"
            bad.write_text("[]", encoding="utf-8")
            code, err = self.run_main(bad)
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
