"""Tests of tests.py, the test candidates of a change, and what dispatch, merge, validate and build do with them. The analysis runs
against a real git repository built here, since it reads git objects at head. Run: python3 test_tests.py"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build      # noqa: E402
import dispatch   # noqa: E402
import facts      # noqa: E402
import merge      # noqa: E402
import tests as T  # noqa: E402
import validate   # noqa: E402
from source import DirSource, GitSource  # noqa: E402
from test_pr_focus import facts_of, no_mentions  # noqa: E402

FIXTURES = os.path.join(HERE, "..", "fixtures")
SERVICE = "src/main/java/com/acme/shop/service/OrderService.java"
SVC = "src/main/java/com/acme/Svc.java"
SVC_TEST = "src/test/java/com/acme/SvcTest.java"


def report(**over):
    return dict(dict(path="src/test/java/XTest.java", level="unit", mocks=0, transactional_test=False, boundary_control=False, subjects=[]), **over)


class LevelOfATest(unittest.TestCase):
    def level(self, text, path="src/test/java/FooTest.java"):
        return T.level_of(path, text)

    def test_a_restassured_import_makes_an_api_test(self):
        self.assertEqual(self.level("import io.restassured.RestAssured;\nclass FooTest {}"), "api")

    def test_a_class_extending_a_rest_test_base_is_an_api_test(self):
        self.assertEqual(self.level("class FooTest extends OrderRestTest {}"), "api")

    def test_a_class_extending_a_web_test_base_is_an_api_test(self):
        self.assertEqual(self.level("class FooTest extends ShopWebTest {}"), "api")

    def test_spring_boot_test_makes_an_integration_test(self):
        self.assertEqual(self.level("@SpringBootTest\nclass FooTest {}"), "integration")

    def test_a_name_ending_in_itest_makes_an_integration_test(self):
        self.assertEqual(self.level("class FooITest {}", "src/test/java/FooITest.java"), "integration")

    def test_a_class_extending_the_service_itest_support_is_an_integration_test(self):
        self.assertEqual(self.level("class FooTest extends ServiceITestSupport {}"), "integration")

    def test_a_plain_test_is_a_unit_test(self):
        self.assertEqual(self.level("class FooTest { void a() {} }"), "unit")

    def test_api_wins_over_integration(self):
        self.assertEqual(self.level("@SpringBootTest\nimport io.restassured.RestAssured;\nclass FooTest {}"), "api")


class MocksInATest(unittest.TestCase):
    def test_each_kind_of_mock_declaration_is_counted(self):
        text = "@Mock A a;\nB b = mock(B.class);\nval c = mockk<C>()\n@MockitoBean D d;\n"
        self.assertEqual(T.mocks_in("FooTest.java", text), 4)

    def test_python_patch_counts_in_a_python_file(self):
        self.assertEqual(T.mocks_in("test_a.py", "with patch('x.y'):\n    pass\n"), 1)

    def test_python_patch_is_not_counted_in_a_java_file(self):
        self.assertEqual(T.mocks_in("FooTest.java", "given().patch(\"/x\");\n"), 0)


    def test_a_statically_imported_patch_call_is_not_counted_in_a_java_file(self):
        self.assertEqual(T.mocks_in("FooTest.java", 'import static io.restassured.RestAssured.patch;\nvoid a() { patch("/x"); }\n'), 0)


class CandidateTests(unittest.TestCase):
    def test_a_unit_test_with_four_mocks_is_a_candidate(self):
        self.assertTrue(T.is_candidate(report(mocks=4), []))

    def test_a_unit_test_with_three_mocks_is_not(self):
        self.assertFalse(T.is_candidate(report(mocks=3), []))

    def test_a_transactional_test_is_a_candidate(self):
        self.assertTrue(T.is_candidate(report(transactional_test=True), []))

    def test_an_integration_test_of_an_endpoint_is_a_candidate(self):
        self.assertTrue(T.is_candidate(report(level="integration", subjects=["Ctl.java"]), ["Ctl.java"]))

    def test_an_api_test_of_an_endpoint_is_not(self):
        self.assertFalse(T.is_candidate(report(level="api", subjects=["Ctl.java"]), ["Ctl.java"]))


class GitRepo:
    def __init__(self, files):
        self.dir = tempfile.mkdtemp()
        self.git("init", "-q", "-b", "main")
        for name, text in files.items():
            path = os.path.join(self.dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        self.head = self.git("rev-parse", "HEAD")

    def source(self):
        return GitSource(self.head, self.head, remote_url="https://github.com/acme/shop", cwd=self.dir)

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                              cwd=self.dir, check=True, capture_output=True, text=True, env=env).stdout.strip()


def change(path, kind="code", added=None, new=False, lines=0):
    return dict(path=path, kind=kind, status="A" if new else "M", lines=lines, marks=dict(new=new, added=added or [], removed=[]))


class Analysis(unittest.TestCase):
    def repo(self, files):
        r = GitRepo(files)
        self.addCleanup(shutil.rmtree, r.dir, True)
        return r

    SVC_TEXT = "package com.acme;\nclass Svc {\n    @Transactional\n    void go() {}\n}\n"

    def test_transactional_code_with_a_marker_on_an_added_line_and_only_a_transactional_test_is_a_candidate(self):
        r = self.repo({SVC: self.SVC_TEXT, SVC_TEST: "@Transactional\nclass SvcTest { Svc s; }\n"})
        out = T.compute(r.source(), [change(SVC, added=[[3, 4]]), change(SVC_TEST, "test", new=True, lines=2)], {})
        self.assertEqual([(x["path"], x["lines"], x["tests"]) for x in out["transactional"]], [(SVC, [3], [SVC_TEST])])
        self.assertTrue(T.is_candidate(out["files"][0], out["endpoints"]))
        self.assertEqual(out["candidates"], 2)

    def test_the_same_code_with_a_test_that_uses_a_transaction_template_is_not_a_candidate(self):
        r = self.repo({SVC: self.SVC_TEXT, SVC_TEST: "class SvcTest { Svc s; TransactionTemplate tx; }\n"})
        out = T.compute(r.source(), [change(SVC, added=[[3, 4]]), change(SVC_TEST, "test", new=True, lines=1)], {})
        self.assertEqual([x["path"] for x in out["transactional"]], [SVC])
        self.assertFalse(T.is_candidate(out["files"][0], out["endpoints"]))
        self.assertEqual(out["candidates"], 0)

    def test_a_marker_on_a_line_the_change_does_not_touch_is_not_transactional(self):
        r = self.repo({SVC: self.SVC_TEXT, SVC_TEST: "class SvcTest { Svc s; }\n"})
        out = T.compute(r.source(), [change(SVC, added=[[4, 4]])], {})
        self.assertEqual(out["transactional"], [])

    def test_changed_code_no_test_names_with_five_changed_lines_is_untested(self):
        r = self.repo({"src/main/java/Big.java": "class Big {\n}\n"})
        out = T.compute(r.source(), [change("src/main/java/Big.java", new=True, lines=5)], {})
        self.assertEqual((out["untested"], out["candidates"]), (["src/main/java/Big.java"], 1))

    def test_changed_code_no_test_names_with_four_changed_lines_is_not(self):
        r = self.repo({"src/main/java/Big.java": "class Big {\n}\n"})
        out = T.compute(r.source(), [change("src/main/java/Big.java", new=True, lines=4)], {})
        self.assertEqual((out["untested"], out["candidates"]), ([], 0))

    def test_changed_code_a_test_names_is_not_untested(self):
        r = self.repo({"src/main/java/Big.java": "class Big {\n}\n", "src/test/java/BigTest.java": "class BigTest { Big b; }\n"})
        out = T.compute(r.source(), [change("src/main/java/Big.java", new=True, lines=9)], {})
        self.assertEqual(out["untested"], [])

    def test_conventions_lists_a_test_heading_of_an_agents_file_above_a_changed_file(self):
        r = self.repo({"svc/AGENTS.md": "# Style\n\n## Test conventions\n", "AGENTS.md": "# Layout\n", "svc/src/Foo.java": "class Foo {}\n",
                       "other/AGENTS.md": "# Tests\n"})
        out = T.compute(r.source(), [change("svc/src/Foo.java", added=[[1, 1]])], {})
        self.assertEqual(out["conventions"], [dict(path="svc/AGENTS.md", line=3, heading="Test conventions")])

    def test_a_changed_non_code_file_under_a_test_path_is_left_out_of_the_files(self):
        xml = "src/test/resources/x/creditsafe.xml"
        r = self.repo({xml: "<a/>\n", SVC_TEST: "class SvcTest { }\n"})
        out = T.compute(r.source(), [change(xml, "test", new=True, lines=1), change(SVC_TEST, "test", new=True, lines=1)], {})
        self.assertEqual([x["path"] for x in out["files"]], [SVC_TEST])

    def test_a_git_failure_inside_the_analysis_gives_an_error_and_no_candidates(self):
        r = self.repo({"src/main/java/Big.java": "class Big {\n}\n"})
        out = T.compute(r.source(), [change("src/main/java/Gone.java", new=True, lines=9)], {})
        self.assertIn("error", out)
        self.assertEqual(out["candidates"], 0)


def facts_with_tests(**over):
    t = dict(files=[], endpoints=[], transactional=[], untested=[], conventions=[], candidates=0)
    t.update(over)
    f = facts_of([[("src/main/A.java", 100), ("src/main/B.java", 100)]])
    f["tests"] = t
    return f


class DispatchOfTheTestsReader(unittest.TestCase):
    def roles(self, plan):
        return [e["role"] for e in plan["entries"]]

    def test_no_tests_entry_when_there_are_no_candidates(self):
        plan = dispatch.compute(facts_with_tests(), no_mentions())
        self.assertNotIn("tests", self.roles(plan))

    def test_a_tests_entry_with_its_model_and_brief_comes_before_the_verifier(self):
        plan = dispatch.compute(facts_with_tests(untested=["src/main/A.java"], candidates=1), no_mentions())
        self.assertEqual(self.roles(plan)[-2:], ["tests", "verifier"])
        entry = plan["entries"][-2]
        self.assertEqual((entry["model"], entry["effort"], os.path.basename(entry["brief"]), entry["files"]),
                         ("sonnet", "low", "tests-brief.md", ["src/main/A.java"]))

    def test_a_rerun_without_a_changed_test_or_named_file_has_no_tests_entry(self):
        f = facts_with_tests(untested=["src/main/A.java"], candidates=1)
        plan = dispatch.compute(f, no_mentions(), again=({"src/main/B.java"}, []))
        self.assertNotIn("tests", self.roles(plan))

    def test_a_rerun_that_changes_a_file_the_tests_facts_name_has_a_tests_entry(self):
        f = facts_with_tests(untested=["src/main/A.java"], candidates=1)
        plan = dispatch.compute(f, no_mentions(), again=({"src/main/A.java"}, []))
        self.assertIn("tests", self.roles(plan))

    def test_a_rerun_that_changes_a_test_file_has_a_tests_entry(self):
        f = facts_with_tests(untested=["src/main/A.java"], candidates=1)
        plan = dispatch.compute(f, no_mentions(), again=({"src/test/java/BTest.java"}, []))
        self.assertIn("tests", self.roles(plan))


class MergeOfTheTestsNotes(unittest.TestCase):
    def notes_dir(self, data):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        if data is not None:
            with open(os.path.join(tmp.name, "tests.json"), "w") as fh:
                fh.write(data if isinstance(data, str) else json.dumps(data))
        return tmp.name

    GOOD = dict(id="t1", path="src/A.java", title="Mocks", text="Five mocks.", lines=[1, 2], convention=dict(path="AGENTS.md", line=3))

    def test_valid_entries_are_read(self):
        got, broken = merge.read_tests(self.notes_dir([self.GOOD, dict(id="t2", path="b", title="T", text="x")]))
        self.assertEqual(([x["id"] for x in got], broken), (["t1", "t2"], []))

    def test_a_malformed_entry_is_dropped_and_reported(self):
        bad = dict(self.GOOD, id="t2", text="")
        got, broken = merge.read_tests(self.notes_dir([self.GOOD, bad, "nope", dict(self.GOOD, id="t4", lines=[1])]))
        self.assertEqual([x["id"] for x in got], ["t1"])
        self.assertEqual(len(broken), 3)
        self.assertIn("entry 1 is malformed", broken[0])

    def test_no_tests_file_gives_none_so_earlier_entries_stay(self):
        self.assertEqual(merge.read_tests(self.notes_dir(None)), (None, []))

    def test_a_tests_file_that_is_no_list_is_reported_and_keeps_earlier_entries(self):
        got, broken = merge.read_tests(self.notes_dir("{}"))
        self.assertEqual((got, len(broken)), (None, 1))

    def test_the_tests_file_is_not_read_as_file_notes(self):
        notes, broken = merge.read_notes(self.notes_dir([self.GOOD]))
        self.assertEqual((notes, broken), ({}, []))


class TestsInContentAndPage(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)
        self.lines = len(self.src.lines(SERVICE))

    def entry(self, **over):
        return dict(dict(id="t1", path=SERVICE, title="Mocked rollback", text="`mockito` hides the rollback.", lines=[2, 4]), **over)

    def check(self, *entries):
        c = copy.deepcopy(self.content)
        c["tests"] = list(entries)
        return validate.check(c, self.facts, self.src, self.dir)

    def test_a_valid_entry_has_no_error_and_no_warning(self):
        self.assertEqual(self.check(self.entry()), ([], []))

    def test_a_path_missing_at_head_is_an_error(self):
        errors, _ = self.check(self.entry(path="src/Gone.java"))
        self.assertTrue(any("tests[0]" in e and "is not at the head" in e for e in errors), errors)

    def test_lines_outside_the_file_are_an_error(self):
        errors, _ = self.check(self.entry(lines=[2, self.lines + 1]))
        self.assertTrue(any("are outside" in e for e in errors), errors)

    def test_empty_text_is_an_error(self):
        errors, _ = self.check(self.entry(text="  "))
        self.assertTrue(any("needs a title and text" in e for e in errors), errors)

    def test_a_convention_path_missing_at_head_is_a_warning_only(self):
        errors, warnings = self.check(self.entry(convention=dict(path="AGENTS.md", line=1)))
        self.assertEqual(errors, [])
        self.assertTrue(any("convention AGENTS.md is not at the head" in w for w in warnings), warnings)

    def render(self, *entries):
        c = copy.deepcopy(self.content)
        if entries:
            c["tests"] = list(entries)
        page = build.Page(c, self.facts, self.src, self.dir)
        return page, page.render()

    def test_the_page_lists_a_test_entry_with_a_github_link_to_its_lines_and_renders_code_spans(self):
        _, html = self.render(self.entry())
        self.assertIn("Tests to look at", html)
        self.assertIn(f'href="{self.facts["repo_url"]}{SERVICE}#L2-L4"', html)
        self.assertIn("<code>mockito</code> hides the rollback.", html)

    def test_the_page_has_no_tests_section_without_tests_in_the_content(self):
        _, html = self.render()
        self.assertNotIn("Tests to look at", html)

    def test_prose_holds_the_title_and_text_of_each_entry(self):
        page, _ = self.render(self.entry())
        self.assertIn("Mocked rollback. `mockito` hides the rollback.", page.prose())


if __name__ == "__main__":
    unittest.main()
