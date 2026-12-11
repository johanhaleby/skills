"""Tests of checks.py and what the other scripts do with its facts: the lock hits, the cycle edges and the diagrams of a change.
Every part that runs a script runs it against a real git repository built here: two `bc` packages that gain a cycle, a lock on an
interface method, a lens folder and a story. Run: python3 test_checks.py"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build      # noqa: E402
import checks     # noqa: E402
import deps       # noqa: E402
import dispatch   # noqa: E402
import facts as F  # noqa: E402
import validate   # noqa: E402
from source import GitSource  # noqa: E402

PKG = "src/main/java/com/acme/bc"
INVOICE, SERVICE, REPO = f"{PKG}/billing/InvoiceService.java", f"{PKG}/orders/OrderService.java", f"{PKG}/orders/OrderRepository.java"
LENS, STORY = "docs/lens/manifest.json", "docs/stories/place-order.dst"
ORIGIN = "https://github.com/acme/shop.git"

BASE_FILES = {
    INVOICE: "package com.acme.bc.billing;\nimport com.acme.bc.orders.OrderService;\npublic class InvoiceService {\n"
             "    private final OrderService orders = new OrderService();\n    public void invoice() { orders.place(); }\n}\n",
    REPO: "package com.acme.bc.orders;\npublic interface OrderRepository {\n    @Lock(LockModeType.PESSIMISTIC_WRITE)\n"
          "    Order findForUpdate(long id);\n}\n",
    SERVICE: "package com.acme.bc.orders;\npublic class OrderService {\n    public void place() { }\n}\n",
    LENS: '{"kind":"render-manifest","graph":{"headSha":"abc1234def"},"assets":[]}\n',
    "docs/lens/drawn.graph.json": '{"kind":"graph","nodes":[{"id":"n1","label":"OrderService"}],"edges":[],"lanes":[],"flows":[]}\n',
    STORY: "Alice places an order. The OrderService asks the OrderRepository for the row.\n",
}
HEAD_FILES = {
    INVOICE: BASE_FILES[INVOICE].replace("orders.place(); }", "orders.place(); orders.place(); }"),
    SERVICE: "package com.acme.bc.orders;\nimport com.acme.bc.billing.InvoiceService;\npublic class OrderService {\n"
             "    private final OrderRepository repo = null;\n"
             "    public void place() { new InvoiceService().invoice(); repo.findForUpdate(1); }\n}\n",
    REPO: "package com.acme.bc.orders;\npublic interface OrderRepository {\n    @Lock(LockModeType.PESSIMISTIC_WRITE)\n"
          "    Order findForUpdate(long id);\n\n    @Lock(LockModeType.PESSIMISTIC_READ)\n    Order findShared(long id);\n}\n",
}
SERVICE_CALL_LINE, SHARED_LINE = 5, 6


class GitRepo:
    """A repository with a base commit and a head commit that adds the cycle, a lock and a call of an existing locking method."""

    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", ORIGIN)
        self.base = self.commit(BASE_FILES)
        self.head = self.commit(HEAD_FILES)

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                              cwd=self.dir, check=True, capture_output=True, text=True, env=env).stdout.strip()

    def commit(self, files):
        for name, text in files.items():
            path = os.path.join(self.dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def source(self):
        return GitSource(self.head, self.base, cwd=self.dir)


REPO_FIXTURE = None
FACTS = None
FILLED = None


def setUpModule():
    global REPO_FIXTURE, FACTS
    REPO_FIXTURE = GitRepo()
    src = REPO_FIXTURE.source()
    FACTS = F.compute(src)
    FACTS["source"] = dict(kind="git", repo=REPO_FIXTURE.dir, remote_url=None)
    FACTS.update(checks.compute(src, FACTS["files"], FACTS["edges"]))


def tearDownModule():
    shutil.rmtree(REPO_FIXTURE.dir, ignore_errors=True)


def fill(node, key=None):
    """A skeleton with every TODO written over, in the shape the field takes."""
    if isinstance(node, dict):
        return {k: fill(v, k) for k, v in node.items()}
    if isinstance(node, list):
        return [fill(v) for v in node]
    if node != "TODO":
        return node
    if key == "why":
        return {"no_choice": "The text only describes the code."}
    return {"unwritten": True} if key == "source" else "Places an order and locks the row so two requests cannot claim it twice."


class Locks(unittest.TestCase):
    def test_an_added_lock_and_a_new_call_of_a_locking_method_are_hits_with_their_kind(self):
        hits = {(h["kind"], h["path"], h["line"]) for h in FACTS["locks"]["hits"]}
        self.assertEqual(hits, {("added", REPO, SHARED_LINE), ("caller", SERVICE, SERVICE_CALL_LINE)})
        caller = next(h for h in FACTS["locks"]["hits"] if h["kind"] == "caller")
        self.assertEqual((caller["method"], caller["locked_at"]["path"]), ("findForUpdate", REPO))
        self.assertEqual(FACTS["locks"]["unplaced"], 0)

    def test_a_hit_in_a_file_with_no_box_is_counted_and_not_listed(self):
        out = checks.locks(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.head, {SERVICE})
        self.assertEqual([h["path"] for h in out["hits"]], [SERVICE])
        self.assertEqual(out["unplaced"], 1)

    def test_a_revision_the_clone_lacks_is_an_error_and_no_hits(self):
        out = checks.locks(REPO_FIXTURE.dir, "0" * 40, REPO_FIXTURE.head, {SERVICE, REPO})
        self.assertEqual((out["hits"], out["unplaced"]), ([], 0))
        self.assertIn("is not a commit", out["error"])

    def test_a_change_without_a_lock_has_no_hits_and_no_error(self):
        out = checks.locks(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.base, {SERVICE})
        self.assertEqual(out, dict(hits=[], unplaced=0))


class Cycles(unittest.TestCase):
    def test_the_edge_that_closes_a_cycle_is_kept_with_its_cycle_and_both_changed_ends(self):
        self.assertNotIn("error", FACTS["cycles"])
        [edge] = FACTS["cycles"]["edges"]
        self.assertEqual((edge["from"], edge["to"], edge["cls"]), ("com/acme/bc/orders", "com/acme/bc/billing", "new_cycle"))
        self.assertEqual(edge["cycle"], ["com/acme/bc/orders", "com/acme/bc/billing", "com/acme/bc/orders"])
        self.assertEqual(edge["imports"], [dict(file=SERVICE, line=2)])
        self.assertEqual((edge["a"], edge["b"]), (SERVICE, INVOICE))

    def test_a_run_the_change_does_not_touch_is_skipped(self):
        out = checks.cycles(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.head, {"src/main/java/com/acme/other/X.java"}, {})
        self.assertEqual((out["runs"], out["edges"]), ([], []))
        self.assertTrue(out["skipped"])

    def test_the_far_end_stays_unresolved_when_no_changed_file_uses_it(self):
        out = checks.cycles(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.head, {SERVICE}, {})
        [edge] = out["edges"]
        self.assertEqual((edge["a"], edge["b"]), (SERVICE, None))

    def test_a_script_failure_is_reported_and_not_raised(self):
        out = checks.cycles(REPO_FIXTURE.dir, "0" * 40, REPO_FIXTURE.head, {SERVICE}, {})
        self.assertTrue(out["edges"] == [] and out["error"])


class Diagrams(unittest.TestCase):
    def test_a_lens_naming_a_changed_class_is_listed_with_how_it_matched(self):
        lens = next(d for d in FACTS["diagrams"]["items"] if d["kind"] == "lens")
        self.assertEqual((lens["path"], lens["commit"], lens["covers"]), (LENS, "abc1234def", {SERVICE: "name"}))

    def test_a_story_naming_a_changed_class_is_listed_when_the_stories_script_exists(self):
        if not any(p and os.path.exists(p) for p in checks.STORIES):
            self.skipTest("find_stories.py is not installed")
        story = next(d for d in FACTS["diagrams"]["items"] if d["kind"] == "story")
        self.assertEqual((story["path"], story["covers"]), (STORY, {SERVICE: "name", REPO: "name"}))
        self.assertEqual(story["commit"], REPO_FIXTURE.base[:len(story["commit"])])

    def test_stories_are_not_searched_and_the_page_is_told_when_the_script_is_missing(self):
        with mock.patch.object(checks, "STORIES", []):
            out = checks.diagrams(REPO_FIXTURE.dir, REPO_FIXTURE.head, {SERVICE})
        self.assertEqual([d["kind"] for d in out["items"]], ["lens"])
        self.assertEqual(out["notes"], ["find_stories.py was not found, so stories are not searched"])

    def test_the_files_are_read_at_head_and_not_in_the_working_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            clone = os.path.join(tmp, "clone")
            subprocess.run(["git", "clone", "-q", REPO_FIXTURE.dir, clone], check=True, capture_output=True)
            shutil.rmtree(os.path.join(clone, "docs"))
            out = checks.diagrams(clone, REPO_FIXTURE.head, {SERVICE})
        self.assertIn(LENS, [d["path"] for d in out["items"]])

    def test_a_file_the_diagram_does_not_name_is_not_covered(self):
        out = checks.diagrams(REPO_FIXTURE.dir, REPO_FIXTURE.head, {INVOICE})
        self.assertEqual([d for d in out["items"] if d["kind"] == "lens"], [])

    def test_a_short_or_plain_name_matches_nothing_and_a_path_always_does(self):
        self.assertIsNone(checks.covers("the Order and the service", "a/Order.java", "Order"))
        self.assertIsNone(checks.covers("the orders service", "a/orders.java", "orders"))
        self.assertEqual(checks.covers("see a/b/Order.java", "a/b/Order.java", "Order"), "path")
        self.assertEqual(checks.covers("the OrderService does it", "a/OrderService.java", "OrderService"), "name")
        self.assertIsNone(checks.covers("the SubOrderServiceImpl does it", "a/OrderService.java", "OrderService"))

    def test_a_missing_head_is_an_error(self):
        out = checks.diagrams(REPO_FIXTURE.dir, "0" * 40, {SERVICE})
        self.assertEqual(out["items"], [])
        self.assertTrue(out["error"])


class Timings(unittest.TestCase):
    def test_each_check_records_its_wall_time(self):
        self.assertEqual(set(FACTS["timings"]), {"locks", "cycles", "diagrams"})
        self.assertTrue(all(isinstance(v, float) and v >= 0 for v in FACTS["timings"].values()))


class SkeletonLocks(unittest.TestCase):
    def looks(self, path):
        node = next(n for n in F.skeleton(FACTS)["nodes"] if n["path"] == path)
        return [l["code"] for l in node["looks"]]

    def test_each_lock_hit_gets_a_one_line_look_after_the_whole_file_look(self):
        self.assertEqual(self.looks(REPO), [{"whole": True}, {"lines": [SHARED_LINE, SHARED_LINE]}])
        self.assertEqual(self.looks(SERVICE), [{"whole": True}, {"lines": [SERVICE_CALL_LINE, SERVICE_CALL_LINE]}])

    def test_a_file_without_a_hit_keeps_one_look(self):
        self.assertEqual(self.looks(INVOICE), [{"whole": True}])

    def test_a_skeleton_of_facts_without_locks_has_no_extra_look(self):
        f = {k: v for k, v in FACTS.items() if k != "locks"}
        node = next(n for n in F.skeleton(f)["nodes"] if n["path"] == REPO)
        self.assertEqual(len(node["looks"]), 1)


class LockCoverage(unittest.TestCase):
    def setUp(self):
        self.src = REPO_FIXTURE.source()
        self.content = fill(F.skeleton(FACTS))

    def coverage_errors(self, content):
        errors, _ = validate.check(content, FACTS, self.src, REPO_FIXTURE.dir)
        return [e for e in errors if "has no look over line" in e]

    def node(self, path):
        return next(n for n in self.content["nodes"] if n["path"] == path)

    def test_a_look_over_every_hit_gives_no_error(self):
        self.assertEqual(self.coverage_errors(self.content), [])

    def test_a_look_that_stops_short_of_the_hit_is_an_error_naming_the_line(self):
        self.node(REPO)["looks"] = [dict(self.node(REPO)["looks"][0], code={"lines": [1, 4]})]
        errors = self.coverage_errors(self.content)
        self.assertEqual(len(errors), 1)
        self.assertIn(f"line {SHARED_LINE}", errors[0])
        self.assertIn("PESSIMISTIC_READ", errors[0])

    def test_a_whole_file_look_covers_the_hits_of_its_file(self):
        self.node(REPO)["looks"] = [dict(self.node(REPO)["looks"][0], code={"whole": True})]
        self.assertEqual(self.coverage_errors(self.content), [])

    def test_a_caller_hit_needs_its_own_look_too(self):
        self.node(SERVICE)["looks"] = [dict(self.node(SERVICE)["looks"][0], code={"lines": [1, 3]})]
        errors = self.coverage_errors(self.content)
        self.assertEqual(len(errors), 1)
        self.assertIn(f"line {SERVICE_CALL_LINE}", errors[0])

    def test_facts_without_locks_ask_for_no_coverage(self):
        f = {k: v for k, v in FACTS.items() if k != "locks"}
        self.node(REPO)["looks"] = [dict(self.node(REPO)["looks"][0], code={"lines": [1, 2]})]
        errors, _ = validate.check(self.content, f, self.src, REPO_FIXTURE.dir)
        self.assertEqual([e for e in errors if "has no look over line" in e], [])


class DispatchLocks(unittest.TestCase):
    def plan(self, f=None):
        sources = dict(files=[dict(path=x["path"], mentions=[]) for x in FACTS["files"]])
        return dispatch.compute(f or FACTS, sources)

    def test_a_reader_gets_the_hits_of_its_own_files_only(self):
        readers = [e for e in self.plan()["entries"] if e["role"] == "reader"]
        for e in readers:
            self.assertTrue(all(h["path"] in e["files"] for h in e["locks"]), e)
        self.assertEqual(sorted((h["kind"], h["line"]) for e in readers for h in e["locks"]),
                         [("added", SHARED_LINE), ("caller", SERVICE_CALL_LINE)])

    def test_a_reader_of_files_without_a_hit_has_none(self):
        readers = [e for e in self.plan()["entries"] if e["role"] == "reader" and INVOICE in e["files"]]
        self.assertTrue(readers)
        for e in readers:
            self.assertFalse([h for h in e["locks"] if h["path"] == INVOICE])

    def test_facts_without_locks_give_every_entry_an_empty_list(self):
        f = {k: v for k, v in FACTS.items() if k != "locks"}
        self.assertTrue(all(e["locks"] == [] for e in self.plan(f)["entries"]))


class BuiltPage(unittest.TestCase):
    def setUp(self):
        self.src = REPO_FIXTURE.source()
        self.content = fill(F.skeleton(FACTS))
        self.dir = REPO_FIXTURE.dir

    def page(self, f=None):
        return build.Page(self.content, f or FACTS, self.src, self.dir)

    def without(self, key):
        return {k: v for k, v in FACTS.items() if k != key}

    def test_the_cycle_edge_is_in_the_payload_with_its_text(self):
        payload = self.page().payload()
        marked = [e for e in payload["edges"] if e.get("cycle")]
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0]["cycle"], dict(text="new cycle, bc/orders to bc/billing"))
        self.assertEqual({marked[0]["a"], marked[0]["b"]}, {n["id"] for n in self.content["nodes"] if n["path"] in (SERVICE, INVOICE)})

    def pair(self, f):
        page = self.page(f)
        ids = (page.path_id[SERVICE], page.path_id[INVOICE])
        return [e for e in page.payload()["edges"] if (e["a"], e["b"]) == ids]

    def test_a_use_edge_between_the_two_files_carries_the_mark_and_is_not_drawn_twice(self):
        used = next(e for e in FACTS["edges"] if (e["a"], e["b"]) == (SERVICE, INVOICE))
        [edge] = self.pair(FACTS)
        self.assertEqual(edge["cycle"], dict(text="new cycle, bc/orders to bc/billing"))
        self.assertEqual(edge["via"], used["via"])

    def test_a_cycle_edge_with_no_use_edge_between_its_files_is_drawn_on_its_own(self):
        f = copy.deepcopy(FACTS)
        f["edges"] = [e for e in f["edges"] if (e["a"], e["b"]) != (SERVICE, INVOICE)]
        [edge] = self.pair(f)
        self.assertEqual((edge["via"], edge["through"]), (None, None))
        self.assertIn("cycle", edge)

    def test_facts_without_cycles_draw_no_cycle_edge_and_no_section(self):
        page = self.page(self.without("cycles"))
        self.assertFalse([e for e in page.payload()["edges"] if e.get("cycle")])
        self.assertNotIn("Dependency cycles between boundaries", page.render())

    def test_the_cycles_section_names_the_edge_the_cycle_and_the_first_import(self):
        html = self.page().render()
        section = html[html.index("Dependency cycles between boundaries"):]
        section = section[:section.index("</section>")]
        self.assertIn("new cycle", section)
        self.assertIn("<code>com/acme/bc/orders</code> now depends on <code>com/acme/bc/billing</code> through 1 import.", section)
        self.assertIn("com/acme/bc/orders to com/acme/bc/billing to com/acme/bc/orders", section)
        self.assertIn(f'{FACTS["repo_url"]}{SERVICE}#L2', section)
        self.assertIn("Drawn on the map.", section)

    def test_an_edge_whose_ends_are_not_both_changed_is_listed_and_said_not_drawn(self):
        f = copy.deepcopy(FACTS)
        f["cycles"]["edges"][0]["b"] = None
        page = self.page(f)
        self.assertFalse([e for e in page.payload()["edges"] if e.get("cycle")])
        self.assertIn("Not drawn on the map", page.cycles_section())

    def test_the_read_first_row_links_the_diagram_with_the_commit_it_was_drawn_against(self):
        refs = self.page().diagram_refs()
        lens = next(r for r in refs if "docs/lens" in r)
        self.assertIn(f'href="{FACTS["repo_url"]}{LENS}"', lens)
        self.assertIn("Lens, drawn against abc1234de.", lens)
        self.assertIn("Names OrderService.java.", lens)
        html = self.page().render()
        self.assertIn("doc and diagrams", html)
        self.assertIn(lens, html)

    def test_facts_without_diagrams_leave_the_read_first_row_as_it_was(self):
        page = self.page(self.without("diagrams"))
        self.assertEqual(page.diagram_refs(), [])
        self.assertNotIn("doc and diagrams", page.render())


class CommandLine(unittest.TestCase):
    def test_facts_prints_what_each_check_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, os.path.join(HERE, "pr_focus.py"), "facts", "--out", tmp, "--head", REPO_FIXTURE.head,
                                "--base", REPO_FIXTURE.base, "--repo", REPO_FIXTURE.dir], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("locks: 1 added, 1 new callers of locking methods", r.stdout)
            self.assertIn("cycles: 1 edges added to a cycle (1 drawn), 1 boundary runs checked, 0 untouched", r.stdout)
            self.assertIn("tests: 2 candidates (0 test files, 2 transactional, 0 untested)", r.stdout)
            self.assertIn("checks took locks ", r.stdout)
            with open(os.path.join(tmp, "facts.json")) as fh:
                stored = json.load(fh)
            self.assertEqual(set(stored["timings"]), {"locks", "cycles", "diagrams", "tests"})
            self.assertEqual(len(stored["locks"]["hits"]), 2)

    def test_a_failing_check_is_printed_and_does_not_stop_facts(self):
        with mock.patch.object(deps, "find", return_value=None):
            out = checks.locks(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.head, {SERVICE})
        self.assertEqual(out["hits"], [])
        self.assertIn("error", out)


class MissingScripts(unittest.TestCase):
    """A script that no install of the other skills provides is a note on the page and never a crash."""

    def missing(self, name):
        real = deps.find
        return mock.patch.object(deps, "find", side_effect=lambda rel, *a, **k: None if rel.endswith(name) else real(rel, *a, **k))

    def test_locks_report_that_lock_hits_was_not_found(self):
        with self.missing("lock-hits.py"):
            out = checks.locks(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.head, {SERVICE})
        self.assertIn("was not found", out["error"])
        self.assertEqual((out["hits"], out["unplaced"]), ([], 0))

    def test_cycles_report_that_boundary_cycles_was_not_found(self):
        with self.missing("boundary-cycles.py"):
            out = checks.cycles(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.head, {SERVICE}, {})
        self.assertIn("was not found", out["error"])
        self.assertEqual((out["runs"], out["edges"]), ([], []))

    def test_diagrams_note_that_find_lenses_was_not_found_and_list_no_lens(self):
        with self.missing("find_lenses.py"):
            out = checks.diagrams(REPO_FIXTURE.dir, REPO_FIXTURE.head, {SERVICE})
        self.assertIn("find_lenses.py was not found, so lenses are not searched", out["notes"])
        self.assertNotIn("error", out)
        self.assertEqual([d for d in out["items"] if d["kind"] == "lens"], [])

    def test_the_other_checks_still_run_when_one_script_is_missing(self):
        with self.missing("lock-hits.py"):
            out = checks.cycles(REPO_FIXTURE.dir, REPO_FIXTURE.base, REPO_FIXTURE.head, {SERVICE}, {})
        self.assertNotIn("error", out)
        self.assertTrue(out["edges"])


class SymlinkedInstall(unittest.TestCase):
    def test_the_three_checks_find_their_scripts_through_a_symlinked_skill_folder(self):
        skills = os.path.dirname(deps.PR_FOCUS)
        with tempfile.TemporaryDirectory() as tmp:
            real, links = os.path.join(os.path.realpath(tmp), "real"), os.path.join(os.path.realpath(tmp), "skills")
            shutil.copytree(os.path.join(skills, "pr-focus", "scripts"), os.path.join(real, "pr-focus", "scripts"),
                            ignore=shutil.ignore_patterns("__pycache__", "test_*"))
            # The original of each script, or its vendored copy where the original does not exist, as in a public checkout
            for rel in ("oversight/scripts/lock-hits.py", "oversight/scripts/boundary-cycles.py", "oversight/scripts/unpiped.py",
                        "visual-recap/scripts/find_lenses.py"):
                os.makedirs(os.path.join(real, os.path.dirname(rel)), exist_ok=True)
                shutil.copy(deps.find(rel), os.path.join(real, rel))
            os.makedirs(links)
            os.symlink(os.path.join(real, "pr-focus"), os.path.join(links, "pr-focus"))
            out = os.path.join(tmp, "out")
            r = subprocess.run([sys.executable, os.path.join(links, "pr-focus", "scripts", "pr_focus.py"), "facts", "--out", out, "--head",
                                REPO_FIXTURE.head, "--base", REPO_FIXTURE.base, "--repo", REPO_FIXTURE.dir], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(os.path.join(out, "facts.json")) as fh:
                stored = json.load(fh)
        self.assertNotIn("error", stored["locks"])
        self.assertEqual(len(stored["locks"]["hits"]), 2)
        self.assertNotIn("error", stored["cycles"])
        self.assertEqual(len(stored["cycles"]["edges"]), 1)
        self.assertNotIn("was not found", " ".join(stored["diagrams"]["notes"]).replace("find_stories.py was not found", ""))
        self.assertIn("lens", [d["kind"] for d in stored["diagrams"]["items"]])


if __name__ == "__main__":
    unittest.main()
