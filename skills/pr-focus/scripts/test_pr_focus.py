"""Tests of the pr-focus scripts against the small projects in ../fixtures: layer detection for each layout,
the calls through a port, the callers scan in Java, and the checks of the content file. Run: python3 test_pr_focus.py"""
import copy
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from html import escape as html_escape
from io import StringIO
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build                  # noqa: E402
import checks                 # noqa: E402
import deps                   # noqa: E402
import excerpts               # noqa: E402
import lang                   # noqa: E402
import layers                 # noqa: E402
import merge                  # noqa: E402
import pr_focus               # noqa: E402
import sources                # noqa: E402
import tested_by              # noqa: E402
import source                 # noqa: E402
import content as ct          # noqa: E402
import dispatch               # noqa: E402
import facts                  # noqa: E402
import helpers                # noqa: E402
from callers import Callers   # noqa: E402
from lang import jvm, python, typescript  # noqa: E402
from source import DirSource  # noqa: E402
import validate               # noqa: E402

FIXTURES = os.path.join(HERE, "..", "fixtures")


def installed(*relpaths):
    """A stand-in for deps.find that finds only the named files, as an install of the skills that holds just those."""
    return lambda relpath, vendored=True: os.path.join("/skills", relpath) if relpath in relpaths else None


def with_pr_read(case):
    """Makes the pr-read skill findable for the test case's every test, and its removal for one test is a patch of its own."""
    patcher = mock.patch.object(deps, "find", side_effect=installed(deps.PR_READ))
    patcher.start()
    case.addCleanup(patcher.stop)


class Partial(DirSource):
    """A fixture where only some files are part of the change, as in a real pull request."""

    def __init__(self, root, changed):
        super().__init__(root)
        self._changed = changed

    def changed(self):
        return [("M", f) for f in self._all if os.path.basename(f) in self._changed]


def compute(name, rules=None, changed=None):
    root = os.path.join(FIXTURES, name)
    return facts.compute(Partial(root, changed) if changed else DirSource(root), rules)


def names(f):
    return [b["name"] for b in f["bands"]]


def bases(paths):
    return sorted(os.path.basename(p) for p in paths)


def edge_set(f):
    return {(os.path.basename(e["a"]), os.path.basename(e["b"]), e["via"]) for e in f["edges"]}


class LayerDetection(unittest.TestCase):
    def test_hexagonal_kotlin_orders_driving_first_and_driven_last(self):
        f = compute("hexagonal-kotlin")
        self.assertEqual(f["architecture"]["detected_style"], "hexagonal")
        self.assertEqual(names(f), ["Adapter in", "Application", "Domain", "Adapter out"])
        self.assertEqual([b["role"] for b in f["bands"]], ["driving", None, None, "driven"])
        self.assertEqual(f["against_band_order"], [])

    def test_hexagonal_kotlin_leaves_tests_out(self):
        f = compute("hexagonal-kotlin")
        self.assertFalse([x for x in f["files"] if x["kind"] == "code" and "ArchitectureTest" in x["path"]])

    def test_hexagonal_kotlin_reads_the_archunit_rule(self):
        f = compute("hexagonal-kotlin")
        self.assertTrue(any("hexagonal architecture" in r["text"] for r in f["architecture"]["rule_lines"]))

    def test_a_few_adapter_and_port_packages_beside_a_service_core_stay_layered(self):
        f = compute("layered-with-adapters")
        self.assertEqual(f["architecture"]["detected_style"], "layered")

    def test_layered_java_orders_layers_by_what_they_use(self):
        f = compute("layered-java")
        self.assertEqual(f["architecture"]["detected_style"], "layered")
        self.assertEqual(names(f), ["Controller", "Service", "Repository", "Model"])
        self.assertEqual(f["against_band_order"], [])

    def test_layered_java_finds_edges_between_java_files(self):
        self.assertIn(("OrderService.java", "OrderRepository.java", None), edge_set(compute("layered-java")))

    def test_feature_folders_group_by_feature_and_order_by_dependency(self):
        f = compute("feature-folders-kotlin")
        self.assertEqual(f["architecture"]["detected_style"], "feature-folders")
        self.assertEqual([b["group"] for b in f["bands"]], ["billing", "shipping"])
        self.assertEqual(f["against_band_order"], [])

    def test_unstructured_project_gets_unnamed_bands(self):
        f = compute("unstructured-kotlin")
        self.assertEqual(f["architecture"]["detected_style"], "unstructured")
        self.assertEqual(names(f), [""])
        self.assertEqual(bases(f["bands"][0]["paths"]), ["Lexer.kt", "Parser.kt"])

    def test_rules_file_overrides_package_names(self):
        rules = [{"name": "Core logic", "match": ["..application.."], "rank": 2},
                 {"name": "Entities", "match": ["..domain.."], "rank": 3}]
        f = compute("hexagonal-kotlin", rules)
        self.assertIn("Core logic", names(f))
        self.assertIn("Entities", names(f))

    def test_a_layer_of_more_than_eight_files_is_split_into_bands(self):
        placed = {f"s{i}": dict(group="", layer="service", name="Service", role=None, rank=2, pkg="service") for i in range(10)}
        from layers import build_bands
        bands, _ = build_bands(placed, [(f"s{i}", f"s{i + 1}") for i in range(9)])
        self.assertGreater(len(bands), 1)
        self.assertEqual(sum(len(b["paths"]) for b in bands), 10)


class CallsThroughAPort(unittest.TestCase):
    CHANGED = {"AlertService.kt", "Formatter.kt"}

    def test_edge_goes_through_the_interface_to_what_the_implementer_holds(self):
        e = edge_set(compute("via-kotlin", changed=self.CHANGED))
        self.assertIn(("AlertService.kt", "Formatter.kt", "Notifier"), e)

    def test_no_edge_to_a_class_an_implementer_only_constructs(self):
        f = compute("via-kotlin", changed=self.CHANGED)
        self.assertEqual([e for e in edge_set(f) if e[1] == "Formatter.kt" and e[0] == "Banner.kt"], [])

    def test_changed_implementer_gets_the_edge_itself(self):
        e = edge_set(compute("via-kotlin", changed={"AlertService.kt", "SmsNotifier.kt"}))
        self.assertIn(("AlertService.kt", "SmsNotifier.kt", "Notifier"), e)


class ArrowThroughAType(unittest.TestCase):
    def edge(self, f, a, b):
        return next(e for e in f["edges"] if os.path.basename(e["a"]) == a and os.path.basename(e["b"]) == b)

    def test_arrow_to_a_file_used_only_for_another_type_names_that_type(self):
        f = compute("via-kotlin", changed={"Banner.kt", "AlertService.kt"})
        self.assertEqual(self.edge(f, "Banner.kt", "AlertService.kt")["through"], ["AlertFailedException"])

    def test_arrow_to_the_class_a_file_is_named_after_has_no_label(self):
        f = compute("layered-java")
        self.assertIsNone(self.edge(f, "OrderService.java", "OrderRepository.java")["through"])


class CallersInJava(unittest.TestCase):
    def test_finds_the_rest_endpoint_that_starts_the_call(self):
        src = DirSource(os.path.join(FIXTURES, "layered-java"))
        path = "src/main/java/com/acme/shop/service/OrderService.java"
        c = Callers(src)
        line = next(i for i, t in enumerate(src.lines(path), 1) if "cancelOrder" in t)
        keys = c.for_excerpt(path, "cancelOrder", line, line + 2)
        self.assertEqual(len(keys), 1)
        site = c.sites[keys[0]]
        self.assertEqual((site["cls"], site["name"], site["entry"]), ("OrderController", "delete", "REST endpoint"))


class InferredCallersPastLongComments(unittest.TestCase):
    """An excerpt that opens at a KDoc or Javadoc of any length still finds the declaration under it."""

    def infer(self, files, path, start, end):
        with tempfile.TemporaryDirectory() as d:
            for name, text in files.items():
                os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
                with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
                    fh.write(text)
            c = Callers(DirSource(d))
            keys = c.inferred_for_excerpt(path, start, end)
            return [(c.sites[k]["cls"], c.sites[k]["name"]) for k in keys]

    def test_kotlin_function_under_a_five_line_kdoc(self):
        svc = "\n".join(["package a", "class Svc {", "    /**", "     * Records the attempt.", "     *", "     * Runs once per claim.",
                         "     * Never throws.", "     */", "    internal fun recordAttempt(id: Int) {", "        println(id)", "    }", "}"]) + "\n"
        caller = "package a\nclass Other {\n    fun run(s: Svc) {\n        s.recordAttempt(1)\n    }\n}\n"
        got = self.infer({"a/Svc.kt": svc, "a/Other.kt": caller}, "a/Svc.kt", 3, 11)
        self.assertEqual(got, [("Other", "run")])

    def test_java_method_under_a_long_javadoc_and_an_annotation(self):
        svc = "\n".join(["package a;", "class Svc {", "    /**", "     * Records the attempt.", "     *", "     * Runs once per claim.",
                         "     * Never throws.", "     */", "    // note", "", "    @Deprecated", "    void recordAttempt(int id) {",
                         "        System.out.println(id);", "    }", "}"]) + "\n"
        caller = "package a;\nclass Other {\n    void run(Svc s) {\n        s.recordAttempt(1);\n    }\n}\n"
        got = self.infer({"a/Svc.java": svc, "a/Other.java": caller}, "a/Svc.java", 3, 14)
        self.assertEqual(got, [("Other", "run")])

    def test_kotlin_function_with_its_annotation_on_the_same_line_under_a_kdoc(self):
        svc = "\n".join(["package a", "class Svc {", "    /**", "     * Records the attempt.", "     *", "     * Runs once per claim.",
                         "     * Never throws.", "     */", "    @Scheduled(fixedDelay = 1000) fun recordAttempt(id: Int) {", "        println(id)", "    }", "}"]) + "\n"
        caller = "package a\nclass Other {\n    fun run(s: Svc) {\n        s.recordAttempt(1)\n    }\n}\n"
        got = self.infer({"a/Svc.kt": svc, "a/Other.kt": caller}, "a/Svc.kt", 3, 11)
        self.assertEqual(got, [("Other", "run")])

    def test_excerpt_starting_mid_body_has_no_inferred_callers(self):
        svc = "package a\nclass Svc {\n    fun recordAttempt(id: Int) {\n        println(id)\n        println(id)\n    }\n}\n"
        caller = "package a\nclass Other {\n    fun run(s: Svc) {\n        s.recordAttempt(1)\n    }\n}\n"
        self.assertEqual(self.infer({"a/Svc.kt": svc, "a/Other.kt": caller}, "a/Svc.kt", 4, 5), [])


class Quotes(unittest.TestCase):
    def test_quote_matches_across_line_breaks_and_comment_marks(self):
        lines = ["/**", " * A claim is taken", " * before the call.", " */"]
        self.assertEqual(ct.find_quote(lines, "A claim is taken before the call."), 2)

    def test_missing_quote_is_not_found(self):
        self.assertIsNone(ct.find_quote(["one two"], "three"))

    def test_markdown_link_goes_to_the_plain_view(self):
        src = DirSource(os.path.join(FIXTURES, "hexagonal-kotlin"))
        src.exists = lambda p: True
        src.lines = lambda p: ["The domain never names an adapter."]
        r, errs = ct.resolve_why(src, None, dict(source="adr", path="doc/adr/0001-x.md", quote="never names an adapter"), "https://h/blob/x/")
        self.assertEqual(errs, [])
        self.assertTrue(r["url"].endswith("doc/adr/0001-x.md?plain=1#L1"))


class ContentChecks(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)

    def check(self, content):
        return validate.check(content, self.facts, self.src, self.dir)

    def test_the_example_content_has_no_errors_and_no_warnings(self):
        self.assertEqual(self.check(self.content), ([], []))

    def test_skeleton_fails_until_todos_are_written(self):
        errors, _ = self.check(facts.skeleton(self.facts))
        self.assertEqual(errors, ["content: still holds TODO from the skeleton"])

    def test_a_quote_that_is_not_in_the_file_is_an_error(self):
        c = copy.deepcopy(self.content)
        c["nodes"][0]["why"]["quote"] = "A sentence the author never wrote."
        errors, _ = self.check(c)
        self.assertTrue(any("does not contain the quote" in e for e in errors), errors)

    def test_a_changed_file_without_a_box_or_a_reason_is_an_error(self):
        c = copy.deepcopy(self.content)
        c["nodes"] = [n for n in c["nodes"] if n["id"] != "model"]
        c["reading"] = ["service", "controller"]
        errors, _ = self.check(c)
        self.assertTrue(any("Order.java" in e and "no box" in e for e in errors), errors)

    def no_choice_warnings(self, summary):
        c = copy.deepcopy(self.content)
        c["nodes"][1]["summary"] = summary
        return [w for w in self.check(c)[1] if "no_choice" in w]

    def test_a_no_choice_summary_that_only_describes_gives_no_warning(self):
        self.assertEqual(self.no_choice_warnings("Holds only the outcome fields."), [])

    def test_a_no_choice_summary_with_only_when_is_a_warning(self):
        self.assertTrue(self.no_choice_warnings("Sent again only when the provider dedupes."))

    def test_a_no_choice_summary_with_never_is_a_warning(self):
        self.assertTrue(self.no_choice_warnings("Never charges twice."))

    def test_reading_order_lists_every_numbered_node_once(self):
        c = copy.deepcopy(self.content)
        c["reading"] = ["service"]
        errors, _ = self.check(c)
        self.assertTrue(any("lists every node that is not skim" in e for e in errors), errors)

    def test_no_choice_on_text_that_reads_like_a_choice_is_a_warning(self):
        c = copy.deepcopy(self.content)
        c["nodes"][1]["summary"] = "Exposes the cancellation because the shop asked for it."
        _, warnings = self.check(c)
        self.assertTrue(any("no_choice" in w for w in warnings), warnings)

    def test_unknown_node_reference_in_prose_is_an_error(self):
        c = copy.deepcopy(self.content)
        c["executive_summary"]["paragraphs"][0] += " See [[nowhere]]."
        errors, _ = self.check(c)
        self.assertTrue(any("nowhere" in e for e in errors), errors)

    def test_a_project_without_stories_says_why_there_are_none(self):
        c = copy.deepcopy(self.content)
        del c["stories_skipped"]
        errors, _ = self.check(c)
        self.assertTrue(any("stories_skipped" in e for e in errors), errors)


class BuiltPage(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)
        self.page = build.Page(self.content, self.facts, self.src, self.dir)
        self.html = self.page.render()

    def test_page_has_one_box_per_changed_class_and_no_dashes(self):
        self.assertEqual(self.html.count('class="node'), 4)
        self.assertNotRegex(self.page.prose(), "[\u2013\u2014]")

    def test_prose_ends_with_the_fixed_headings_the_page_shows(self):
        tail = self.page.prose().split("## Page headings\n", 1)[1]
        for heading in ("Classes by layer", "Reading the map", "Class table", "Changes to skim", "Points to check"):
            self.assertIn(f"- {heading}\n", tail)

    def test_quoted_reason_links_to_its_line_in_the_file(self):
        self.assertIn("OrderService.java#L", self.html)

    def test_the_callers_scan_reaches_the_rest_endpoint(self):
        self.assertIn("OrderController", self.html)
        self.assertIn("REST endpoint", self.html)

    def test_the_table_of_a_change_with_jvm_code_is_of_classes(self):
        self.assertIn("Class table", self.html)
        self.assertNotIn("File table", self.html)

    def callers_of_first_look(self, callers):
        c = copy.deepcopy(self.content)
        look = c["nodes"][0]["looks"][0]
        if callers == "absent":
            del look["callers"]
        else:
            look["callers"] = callers
        html = build.Page(c, self.facts, self.src, self.dir).render()
        data = next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if t.strip().startswith("{"))
        return json.loads(data)["nodes"]["service"]["look"][0]["calls"]

    def test_callers_are_found_for_a_function_excerpt_without_naming_the_symbol(self):
        self.assertEqual(len(self.callers_of_first_look("absent")), 1)

    def test_callers_false_leaves_the_tree_out(self):
        self.assertEqual(self.callers_of_first_look(False), [])

    def test_page_declares_a_viewport_and_dark_mode_tokens(self):
        self.assertIn('name="viewport"', self.html)
        self.assertIn("light-dark(", self.html)


class ReaderFacts(unittest.TestCase):
    """The repository and whether the author is the gh user, which decide if the page offers the author's read."""

    def setUp(self):
        with_pr_read(self)

    def facts_with(self, author, viewer="alice", repo_name="acme/widgets"):
        self.asked = []
        answers = {"nameWithOwner": repo_name, "author": author, "user": viewer}
        def sh(args, cwd=None):
            self.asked.append(args)
            for key, value in answers.items():
                if key in args:
                    if isinstance(value, Exception):
                        raise value
                    return value + "\n"
            raise AssertionError(args)
        with mock.patch.object(pr_focus, "sh", side_effect=sh):
            return pr_focus.reader_facts("/repo", 106)

    def test_the_author_who_is_the_viewer_gets_the_read(self):
        self.assertEqual(self.facts_with("alice"), {"repo": "acme/widgets", "authorIsViewer": True})

    def test_another_author_is_not_the_viewer(self):
        self.assertEqual(self.facts_with("someone"), {"repo": "acme/widgets", "authorIsViewer": False})

    def test_when_gh_fails_there_is_no_answer_about_the_author(self):
        failure = subprocess.CalledProcessError(1, ["gh"])
        for answers in ({"viewer": failure}, {"author": failure}, {"repo_name": failure}):
            with self.subTest(answers=list(answers)):
                self.assertNotIn("authorIsViewer", self.facts_with(**dict({"author": "alice"}, **answers)))

    def test_an_empty_viewer_is_no_answer(self):
        self.assertNotIn("authorIsViewer", self.facts_with("alice", viewer=""))

    def test_without_the_pr_read_skill_the_author_and_the_viewer_are_not_asked_for(self):
        with mock.patch.object(deps, "find", side_effect=installed()):
            self.assertEqual(self.facts_with("alice"), {"repo": "acme/widgets"})
        self.assertEqual(len(self.asked), 1)
        self.assertIn("repo", self.asked[0])
        self.assertFalse([a for a in self.asked if "api" in a or "pr" in a])

    def test_a_vendored_copy_of_pr_read_does_not_count_as_the_skill(self):
        seen = []
        def find(relpath, vendored=True):
            seen.append((relpath, vendored))
            return None if not vendored else "/skills/vendored/SKILL.md"
        with mock.patch.object(deps, "find", side_effect=find):
            self.assertEqual(self.facts_with("alice"), {"repo": "acme/widgets"})
        self.assertEqual(seen, [(deps.PR_READ, False)])


BLOCK = """### What this needs from a reader
- If it is wrong: high. Charges money twice.
- New to understand: low. A rename.
- Not verified: the retry path
- Start reading at: ChargeService
<!-- oversight v1 risk=high understanding=low implementer=claude -->"""


SCORES = {"oversight": {"risk": {"level": "high", "reason": "Charges money twice."}, "understanding": {"level": "low", "reason": "A rename."}}}


class OversightFacts(unittest.TestCase):
    """The scores facts reads from the PR body with oversight's parser."""


    def test_a_body_without_a_block_gives_no_scores(self):
        for body in ("", None, "Adds a retry."):
            self.assertEqual(pr_focus.oversight_facts(body), {})

    def test_a_marker_oversight_cannot_read_gives_no_scores(self):
        self.assertEqual(pr_focus.oversight_facts(BLOCK.replace("risk=high", "risk=severe")), {})

    def test_without_the_oversight_skill_there_are_no_scores(self):
        with mock.patch.object(deps, "find", return_value=None):
            self.assertEqual(pr_focus.oversight_facts(BLOCK), {})


class OversightBadge(unittest.TestCase):
    """The badge before the read button."""

    def setUp(self):
        with_pr_read(self)
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)

    def page(self, **pr):
        f = dict(self.facts, pr=dict({"number": 106, "repo": "acme/widgets"}, **pr))
        return build.Page(self.content, f, self.src, self.dir).render()

    def test_the_badge_writes_each_level_out_and_shows_the_reasons(self):
        html = self.page(**SCORES)
        self.assertIn('data-level="high"', html)
        self.assertIn('<b class="ovs-level">High</b>', html)
        self.assertIn('<b class="ovs-level">Low</b>', html)
        self.assertIn("Charges money twice.", html)
        self.assertLess(html.index('class="ovs"'), html.index('id="read-btn"'))
        self.assertLess(html.index('class="ovs-k risk"'), html.index('class="ovs-k understanding"'))

    def test_the_badge_shows_without_the_read_button(self):
        for pr in ({"authorIsViewer": False}, {"authorIsViewer": False, "number": None}):
            html = self.page(**dict(SCORES, **pr))
            self.assertIn('class="ovs"', html)
            self.assertNotIn('id="read-btn"', html)

    def test_the_badge_shows_without_pr_read_installed(self):
        with mock.patch.object(deps, "find", side_effect=installed()):
            self.assertIn('class="ovs"', self.page(**SCORES))

    def test_without_scores_there_is_no_badge(self):
        self.assertNotIn('class="ovs"', self.page())
        self.assertNotIn('role="tooltip"', self.page())

    def test_a_reason_is_escaped_and_a_missing_one_leaves_no_tooltip(self):
        scores = {"oversight": {"risk": {"level": "low", "reason": "<b>x</b>"}, "understanding": {"level": "medium", "reason": ""}}}
        html = self.page(**scores)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertEqual(html.count('role="tooltip"'), 1)


class ReviewScopeBadge(OversightBadge):
    """The badge a PR gets from its review-scope label when its body has no oversight marker."""

    def test_the_facts_read_one_known_review_scope_label(self):
        label = lambda n: {"name": n}
        self.assertEqual(pr_focus.review_scope_facts([label("bug"), label("review-scope:medium")]),
                         {"review_scope": {"level": "medium", "source": "label"}})
        for labels in ([], None, [label("review-scope:huge")], [label("review-scope:low"), label("review-scope:high")]):
            self.assertEqual(pr_focus.review_scope_facts(labels), {}, labels)

    def test_a_label_alone_shows_the_level_without_an_understanding_row(self):
        html = self.page(review_scope={"level": "high", "source": "label"})
        self.assertIn("Review scope", html)
        self.assertIn('<b class="ovs-level">High</b>', html)
        self.assertEqual(html.count("<i></i>"), 3)
        self.assertIn("comes from the PR's review-scope label", html)
        self.assertNotIn("Understanding", html)
        self.assertNotIn('class="ovs-k risk"', html)

    def test_a_marker_wins_over_the_label(self):
        html = self.page(review_scope={"level": "low", "source": "label"}, **SCORES)
        self.assertIn('class="ovs-k risk"', html)
        self.assertNotIn("Review scope", html)

    def test_a_marker_alone_has_no_review_scope(self):
        self.assertNotIn("Review scope", self.page(**SCORES))

    def test_neither_marker_nor_label_has_no_badge(self):
        self.assertNotIn('class="ovs"', self.page())
        self.assertNotIn('class="ovs"', self.page(review_scope={"level": "extreme", "source": "label"}))


class ConfigScope(unittest.TestCase):
    """Config under a test or production folder."""

    def test_config_under_a_config_test_folder_is_config_not_a_test(self):
        self.assertEqual(facts.kind_of("app/conf/test/application.properties"), "config")
        self.assertEqual(facts.kind_of("app/conf/test/README.md"), "doc")
        self.assertEqual(facts.kind_of("app/src/test/java/OrderTest.java"), "test")
        self.assertEqual(facts.kind_of("app/src/test/resources/application.properties"), "test")

    def test_production_config_is_skipped_by_default_with_a_reason(self):
        files = [dict(path=p, kind=facts.kind_of(p), status="M") for p in
                 ("app/conf/prod/application.properties", "app/conf/production/db.yml", "app/conf/test/application.properties",
                  "docs/prod/runbook.md")]
        sk = facts.skeleton(dict(files=files, architecture=dict(detected_style="x"), locks={}))
        self.assertEqual([n["path"] for n in sk["nodes"]], ["app/conf/test/application.properties", "docs/prod/runbook.md"])
        self.assertEqual([(s["path"], s["reason"]) for s in sk["skipped"]],
                         [("app/conf/prod/application.properties", "production configuration, left off the page"),
                          ("app/conf/production/db.yml", "production configuration, left off the page")])


class PrLink(unittest.TestCase):
    """The link to the pull request above the heading: present for a run with a PR, absent otherwise, and its URL escaped."""

    def setUp(self):
        with_pr_read(self)
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)

    def render(self, pr=None):
        base = {k: v for k, v in self.facts.items() if k != "pr"}
        if pr is not None:
            base["pr"] = pr
        return build.Page(self.content, base, self.src, self.dir).render()

    def test_link_points_at_the_pr_url_when_given(self):
        html = self.render(pr={"number": 106, "repo": "acme/shop", "url": "https://github.com/acme/shop/pull/106"})
        self.assertIn('<p class="pr-link"><a href="https://github.com/acme/shop/pull/106" target="_blank" rel="noopener">PR 106 on GitHub</a></p>', html)

    def test_link_falls_back_to_the_repo_and_number_without_a_url(self):
        html = self.render(pr={"number": 106, "repo": "acme/shop"})
        self.assertIn('<a href="https://github.com/acme/shop/pull/106" target="_blank" rel="noopener">PR 106 on GitHub</a>', html)

    def test_no_link_without_a_pr(self):
        self.assertNotIn('class="pr-link"', self.render())

    def test_no_link_without_a_repo(self):
        self.assertNotIn('class="pr-link"', self.render(pr={"number": 106, "url": "https://github.com/acme/shop/pull/106"}))

    def test_no_link_without_a_number(self):
        self.assertNotIn('class="pr-link"', self.render(pr={"repo": "acme/shop", "url": "https://github.com/acme/shop/pull/106"}))

    def test_no_link_for_a_non_https_url(self):
        self.assertNotIn('class="pr-link"', self.render(pr={"number": 106, "repo": "acme/shop", "url": "http://example.invalid/pull/106"}))

    def test_link_comes_before_the_heading(self):
        html = self.render(pr={"number": 106, "repo": "acme/shop"})
        self.assertLess(html.index('class="pr-link"'), html.index("<h1>"))

    def test_url_is_html_escaped_in_the_href(self):
        url = 'https://example.invalid/pull/106?x="1"&y=2'
        html = self.render(pr={"number": 106, "repo": "acme/shop", "url": url})
        m = re.search(r'<p class="pr-link"><a href="([^"]*)"', html)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), html_escape(url))


class LineNotes(unittest.TestCase):
    """What the page hands the line notes: the head, the file of each excerpt and the capabilities the publisher declares."""

    def setUp(self):
        with_pr_read(self)
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)
        self.html = build.Page(self.content, self.facts, self.src, self.dir).render()
        data = next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", self.html, re.S) if t.strip().startswith("{"))
        self.data = json.loads(data)

    def test_notes_carry_the_head_they_were_written_against(self):
        self.assertEqual(self.data["notes"]["head"], self.facts["head"])

    def test_notes_carry_the_pull_request_number_and_title_when_there_is_one(self):
        facts_with_pr = dict(self.facts, pr={"number": 106, "title": "Charge under a claim", "url": "https://example.invalid/pull/106"})
        html = build.Page(self.content, facts_with_pr, self.src, self.dir).render()
        self.assertIn('"number": 106', html)
        self.assertIn('"title": "Charge under a claim"', html)

    def test_every_excerpt_names_its_file(self):
        looks = [l["code"] for n in self.data["nodes"].values() for l in n["look"] if l["code"]]
        self.assertTrue(looks)
        self.assertTrue(all(c["path"].endswith(".java") for c in looks))
        self.assertTrue(all(s["path"].endswith(".java") for s in self.data["sites"].values()))

    def test_the_notes_script_is_part_of_the_page(self):
        self.assertIn("prf:excerpt", self.html)
        self.assertIn("sendToClaude", self.html)
        self.assertIn('id="route-data"', self.html)

    def test_publisher_declares_comments_only_when_no_connector_is_named(self):
        self.assertEqual(build.CAPABILITIES, {"comments": {"customAnchors": True}, "user": {}})

    def test_build_writes_the_capabilities_next_to_the_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            shutil.copytree(self.dir, out, ignore=shutil.ignore_patterns("src"))
            with mock.patch.object(pr_focus, "load", return_value=(self.facts, self.content, self.src)), \
                    mock.patch.object(pr_focus.V, "check", return_value=([], [])), redirect_stdout(StringIO()):
                args = type("A", (), {"out": out, "page": None})()
                self.assertEqual(pr_focus.cmd_build(args), 0)
            with open(os.path.join(out, "capabilities.json")) as fh:
                self.assertEqual(json.load(fh), {"comments": {"customAnchors": True}, "user": {}})


    def test_page_has_no_database_route(self):
        for gone in ("claude.use('db')", "line-notes", "viaDb", "Save ${plural", "for Claude`"):
            self.assertNotIn(gone, self.html)

    def run_notes(self, **scenario):
        """Runs the page's notes script in node (notes_harness.js) with three seeded notes and a stubbed claude.use."""
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        r = subprocess.run(["node", os.path.join(HERE, "notes_harness.js")], input=json.dumps({"html": self.html, "scenario": scenario}),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def read_page(self, **pr):
        facts_with_pr = dict(self.facts, pr=dict({"number": 106, "title": "Charge under a claim", "repo": "acme/widgets"}, **pr))
        return build.Page(self.content, facts_with_pr, self.src, self.dir).render()

    def run_read(self, html, click=True, **scenario):
        saved, self.html = self.html, html
        try:
            return self.run_notes(readClick=click, **scenario)
        finally:
            self.html = saved

    def pick_line(self, composer_bottom, notes=True, **pick):
        """Picks line 3 in a drawer scrolled to 200, in an 800 px viewport whose tray starts at 500."""
        given = dict(line=3, composerBottom=composer_bottom, trayTop=500, viewport=800, scrollTop=200)
        return self.run_notes(noNotes=not notes, pick=dict(given, **pick))["pick"]

    def test_a_new_composer_behind_the_tray_scrolls_the_drawer_until_it_ends_8_px_above_it(self):
        for bottom in (640, 500, 493):
            with self.subTest(bottom=bottom):
                got = self.pick_line(bottom)
                self.assertTrue(got["opened"] and got["focused"], got)
                self.assertEqual(bottom - (got["scrollTop"] - 200), 500 - 8)
                # The drawer's body needs room below the last excerpt for that scroll, at least the tray's height and the gap
                self.assertGreaterEqual(int(got["paddingBottom"].removesuffix("px")), 800 - 500 + 8)

    def test_a_new_composer_already_clear_of_the_tray_leaves_the_drawer_where_it_is(self):
        for bottom in (492, 300):
            with self.subTest(bottom=bottom):
                got = self.pick_line(bottom)
                self.assertTrue(got["opened"], got)
                self.assertEqual((got["scrollTop"], got["paddingBottom"]), (200, None))

    def test_a_new_composer_scrolls_nothing_without_a_tray_or_outside_the_drawer(self):
        for name, args in (("no tray", dict(notes=False)), ("outside the drawer", dict(outsideDrawer=True))):
            with self.subTest(name):
                got = self.pick_line(640, **args)
                self.assertTrue(got["opened"] and got["focused"], got)
                self.assertEqual(got["trayHidden"], name == "no tray")
                self.assertEqual((got["scrollTop"], got["paddingBottom"]), (200, None))

    def test_the_read_button_is_not_on_a_page_without_a_pull_request(self):
        self.assertNotIn('id="read-btn"', self.html)

    def test_the_read_button_is_not_on_a_page_for_a_pull_request_by_someone_else(self):
        self.assertNotIn('id="read-btn"', self.read_page(authorIsViewer=False))

    def test_the_read_button_names_the_pull_request_and_the_short_head_when_the_author_is_unknown_or_the_viewer(self):
        for pr in ({}, {"authorIsViewer": True}):
            with self.subTest(pr=pr):
                out = self.run_read(self.read_page(**pr), can="off")
                self.assertFalse(out["read"]["hidden"])
                self.assertEqual(out["read"]["text"], f"I have read #106 at {self.facts['head'][:9]}")

    def test_the_read_click_sends_the_statement_to_the_session_that_can_receive_it(self):
        out = self.run_read(self.read_page(), can="available")
        self.assertEqual(out["calls"]["sends"], [{"anchor": {"path": "el:read-btn", "x": 0, "y": 0}, "text": f"I have read #106 at {self.facts['head'][:9]}"}])
        self.assertEqual(out["read"]["clipboard"], [])

    def test_the_read_click_copies_the_command_when_the_button_cannot_be_anchored(self):
        out = self.run_read(self.read_page(), can="available", anchorFails="detached")
        self.assertEqual(out["calls"]["sends"], [])
        self.assertEqual(out["read"]["clipboard"], ["/pr-read acme/widgets#106"])
        self.assertIn("Claude could not be reached (detached)", out["read"]["status"])
        self.assertEqual((out["banner"]["state"], out["banner"]["text"]), ("failed", "Could not reach Claude."))

    def test_the_read_click_copies_the_command_when_the_session_cannot_receive_it(self):
        for scenario in ({"can": "off"}, {"can": "writers_only"}, {"noComments": True}):
            with self.subTest(scenario=scenario):
                out = self.run_read(self.read_page(), **scenario)
                self.assertEqual(out["read"]["clipboard"], ["/pr-read acme/widgets#106"])
                self.assertEqual(out["calls"]["sends"], [])

    def test_the_read_click_copies_the_command_when_sending_throws(self):
        out = self.run_read(self.read_page(), can="available", sendFails=True)
        self.assertEqual(out["read"]["clipboard"], ["/pr-read acme/widgets#106"])
        self.assertEqual((out["banner"]["state"], out["banner"]["text"]), ("failed", "Could not reach Claude."))

    def test_the_read_click_shows_the_banner_as_sent_with_the_time(self):
        out = self.run_read(self.read_page(), can="available")
        self.assertEqual(out["banner"]["state"], "sent")
        self.assertRegex(out["banner"]["text"], r"^Asked Claude to record your read of #106\. Sent at \d{1,2}:\d{2}[^.]*\.$")

    def test_the_read_click_shows_no_banner_when_the_session_cannot_receive_it(self):
        for scenario in ({"can": "off"}, {"can": "writers_only"}, {"noComments": True}):
            with self.subTest(scenario=scenario):
                self.assertIsNone(self.run_read(self.read_page(), **scenario)["banner"]["state"])

    def test_the_read_command_leaves_the_repository_out_when_it_is_not_known(self):
        out = self.run_read(self.read_page(repo=""), can="off")
        self.assertEqual(out["read"]["clipboard"], ["/pr-read #106"])

    def notes_of(self, html):
        data = next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if t.strip().startswith("{"))
        return json.loads(data)["notes"]

    def without_pr_read(self):
        return mock.patch.object(deps, "find", side_effect=installed())

    def test_the_page_carries_the_read_command_for_the_pull_request_when_pr_read_is_installed(self):
        notes = self.notes_of(self.read_page())
        self.assertEqual((notes["readCommand"], notes["readable"]), ("/pr-read acme/widgets#106", True))
        self.assertEqual(self.notes_of(self.read_page(repo=""))["readCommand"], "/pr-read #106")

    def test_the_read_is_asked_for_at_each_build_and_only_from_pr_read_itself(self):
        with mock.patch.object(deps, "find", side_effect=installed(deps.PR_READ)) as find:
            self.read_page()
        self.assertIn(mock.call(deps.PR_READ, vendored=False), find.call_args_list)

    def test_without_pr_read_the_page_has_no_read_button(self):
        with self.without_pr_read():
            html = self.read_page()
        self.assertNotIn('id="read-btn"', html)
        self.assertNotIn('id="read-status"', html)

    def test_without_pr_read_the_notes_carry_neither_a_read_command_nor_readable(self):
        with self.without_pr_read():
            notes = self.notes_of(self.read_page())
        self.assertNotIn("readCommand", notes)
        self.assertNotIn("readable", notes)
        self.assertEqual(notes["number"], 106)

    def test_without_pr_read_the_notes_script_shows_no_read_action(self):
        with self.without_pr_read():
            html = self.read_page()
        out = self.run_read(html, click=False, can="available")
        self.assertTrue(out["read"]["hidden"])
        self.assertEqual(out["read"]["clipboard"], [])
        self.assertEqual(out["calls"]["sends"], [])

    def test_a_stored_author_answer_cannot_switch_the_read_on_when_pr_read_is_absent(self):
        for pr in ({"authorIsViewer": True}, {"authorIsViewer": False}):
            with self.subTest(pr=pr), self.without_pr_read():
                html = self.read_page(**pr)
                self.assertNotIn('id="read-btn"', html)
                self.assertNotIn("readCommand", self.notes_of(html))
                self.assertTrue(self.run_read(html, click=False, can="off")["read"]["hidden"])

    def test_the_read_command_is_shown_when_the_clipboard_refuses(self):
        for clipboard in ("fail", "none"):
            with self.subTest(clipboard=clipboard):
                out = self.run_read(self.read_page(), can="off", clipboard=clipboard)
                self.assertEqual(out["read"]["clipboard"], [])
                self.assertIn("/pr-read acme/widgets#106", out["read"]["status"])
                self.assertTrue(out["read"]["status"].startswith("Run "))

    def test_an_editor_with_a_session_sends_and_may_post_instead(self):
        out = self.run_notes(can="available")
        self.assertEqual(out["initial"]["mode"], "Send 3 notes to Claude")
        self.assertFalse(out["initial"]["postHidden"])
        self.assertEqual(out["initial"]["postText"], "Post as comments")

    def test_a_commenter_who_cannot_send_posts_comments(self):
        for can in ("writers_only", "no_session", "off"):
            with self.subTest(can=can):
                out = self.run_notes(can=can)
                self.assertEqual(out["initial"]["mode"], "Post 3 comments")
                self.assertTrue(out["initial"]["postHidden"])

    def test_without_the_comments_capability_the_notes_are_copied(self):
        out = self.run_notes(noComments=True)
        self.assertEqual(out["initial"]["mode"], "Copy 3 notes as a prompt")
        self.assertTrue(out["initial"]["postHidden"])
        self.assertEqual(out["calls"], {"sends": [], "creates": [], "placed": [], "mcp": []})

    def test_send_goes_to_claude_and_creates_no_comment(self):
        out = self.run_notes(can="available", clicks=[".tr-send"])
        self.assertEqual(out["calls"]["creates"], [])
        self.assertEqual(len(out["calls"]["sends"]), 3)
        self.assertTrue(out["calls"]["sends"][0]["text"].startswith("Reviewer line note 1 of 3"))

    def test_sending_notes_to_claude_shows_the_banner_as_sent_with_the_time(self):
        out = self.run_notes(can="available", clicks=[".tr-send"])
        self.assertEqual(out["banner"]["state"], "sent")
        self.assertRegex(out["banner"]["text"], r"^Sent 3 notes to Claude\. Each answer arrives in a thread at its lines\. Sent at \d{1,2}:\d{2}[^.]*\.$")
        self.assertFalse(out["banner"]["hidden"])
        self.assertNotIn("done", out["banner"]["text"].lower())

    def test_a_failed_send_to_claude_shows_the_banner_as_failed(self):
        out = self.run_notes(can="available", sendFails=True, clicks=[".tr-send"])
        self.assertEqual((out["banner"]["state"], out["banner"]["text"]), ("failed", "Could not reach Claude. Your notes are kept."))

    def test_there_is_no_banner_before_anything_is_sent(self):
        self.assertIsNone(self.run_notes(can="available")["initial"]["banner"]["state"])

    def test_every_sent_note_carries_the_trust_rules_with_the_batch_intro(self):
        out = self.run_notes(can="available", clicks=[".tr-send"])
        for sent in out["calls"]["sends"]:
            self.assertIn("one batch", sent["text"])
            self.assertIn("Trust rules", sent["text"])
            self.assertIn("page owner", sent["text"])

    def test_post_creates_one_thread_per_note_in_note_order_without_the_claude_intro(self):
        out = self.run_notes(can="available", clicks=[".tr-post"])
        self.assertEqual(out["calls"]["sends"], [])
        self.assertEqual([c["anchor"]["path"] for c in out["calls"]["creates"]], ["dom:2", "dom:4", "dom:11"])
        texts = [c["text"] for c in out["calls"]["creates"]]
        self.assertEqual(texts[0], "A.java, line 3\n\nRename this.\n\n```java\nint a = 1;\n```")
        self.assertTrue(texts[1].startswith("A.java, lines 5 to 9\n\nWhy a loop?\n\n```java\n"))
        for t in texts:
            self.assertNotIn("Reviewer line note", t)
        self.assertEqual(texts[1].count("\n  "), 2)
        self.assertEqual(out["final"]["status"], "Posted 3 comments, each at its lines.")
        self.assertEqual(out["final"]["listed"], 0)

    def test_forbidden_after_the_first_comment_keeps_the_rest_and_falls_back_to_copy(self):
        out = self.run_notes(can="writers_only", createFails={"2": "forbidden"}, clicks=[".tr-send"])
        self.assertEqual(len(out["calls"]["creates"]), 2)
        self.assertEqual(out["final"]["listed"], 2)
        self.assertEqual(out["final"]["mode"], "Copy 2 notes as a prompt")
        self.assertIn("copy them as a prompt", out["final"]["status"])

    def test_rate_limited_leaves_the_rest_to_post_later_without_retrying(self):
        out = self.run_notes(can="writers_only", createFails={"2": "rate_limited"}, clicks=[".tr-send", ".tr-send"])
        first, second = out["after"]
        self.assertEqual(first["mode"], "Post the remaining 2")
        self.assertIn("rate_limited", first["status"])
        self.assertEqual(first["listed"], 2)
        self.assertEqual([c["anchor"]["path"] for c in out["calls"]["creates"]], ["dom:2", "dom:4", "dom:4", "dom:11"])
        self.assertEqual(second["status"], "Posted 2 comments, each at its lines.")
        self.assertEqual(second["listed"], 0)

    def test_consent_required_keeps_every_note(self):
        out = self.run_notes(can="writers_only", createFails={"1": "consent_required"}, clicks=[".tr-send"])
        self.assertEqual(out["final"]["listed"], 3)
        self.assertEqual(out["final"]["mode"], "Post 3 comments")
        self.assertIn("allow this page to comment", out["final"]["status"])

    def sent_key(self):
        return f"pr-focus-sent:{self.data['notes']['head']}"

    def test_a_posted_note_is_remembered_with_its_file_lines_and_the_anchor_it_was_given(self):
        out = self.run_notes(can="available", clicks=[".tr-post"])
        sent = json.loads(out["store"][self.sent_key()])
        self.assertEqual(sent[1], {"path": "src/A.java", "a": 5, "b": 9, "anchor": "dom:4"})
        self.assertEqual([s["anchor"] for s in sent], [c["anchor"]["path"] for c in out["calls"]["creates"]])

    def test_a_sent_note_is_remembered_the_same_way(self):
        out = self.run_notes(can="available", clicks=[".tr-send"])
        self.assertEqual(json.loads(out["store"][self.sent_key()])[1], {"path": "src/A.java", "a": 5, "b": 9, "anchor": "dom:4"})

    def test_after_a_reload_a_thread_pins_at_its_notes_last_line_by_file_line_not_by_row_position(self):
        posted = self.run_notes(can="available", clicks=[".tr-post"])
        anchor = posted["calls"]["creates"][1]["anchor"]["path"]
        # Shown from line 3, row index 4 is line 7 and the path dom:4 alone would land there
        out = self.run_notes(can="available", noNotes=True, start=3, store={self.sent_key(): posted["store"][self.sent_key()]},
                             threads=[{"id": "t", "anchor": anchor}])
        self.assertEqual(out["placedLast"], {"t": {"x": 492, "y": 95}})

    def test_a_thread_with_an_unknown_anchor_is_unplaced_or_follows_its_row_path(self):
        posted = self.run_notes(can="available", clicks=[".tr-post"])
        out = self.run_notes(can="available", noNotes=True, start=3, store={self.sent_key(): posted["store"][self.sent_key()]},
                             threads=[{"id": "u", "anchor": "dom:99"}, {"id": "r", "anchor": "dom:7"}, {"id": "l", "anchor": "src/A.java:12-12"}])
        self.assertEqual(out["placedLast"], {"u": None, "r": {"x": 492, "y": 105}, "l": {"x": 492, "y": 125}})

    def test_a_note_sent_before_anchors_were_kept_still_resolves_through_its_row(self):
        legacy = json.dumps([{"path": "src/A.java", "a": 5, "b": 9}])
        # Row index 4 of the excerpt is line 5 here, and the legacy record has no anchor of its own
        out = self.run_notes(can="available", noNotes=True, start=1, store={self.sent_key(): legacy}, threads=[{"id": "t", "anchor": "dom:4"}])
        self.assertEqual(out["placedLast"], {"t": {"x": 492, "y": 95}})

    def test_the_page_registers_custom_anchors_and_reports_where_threads_sit(self):
        self.assertIn("comments.customAnchors", self.html)
        self.assertIn("placed(", self.html)
        self.assertIn("anchorFor(", self.html)

    def test_each_note_goes_as_its_own_message_and_unsent_ones_can_be_sent_later(self):
        self.assertIn("sendToClaude", self.html)
        self.assertIn("from one batch", self.html)
        self.assertIn("Send the remaining", self.html)

    def test_the_intro_tells_claude_what_a_change_request_is(self):
        self.assertIn("a question or a change request", self.html)
        self.assertIn("on the PR\\'s branch while the PR is open", self.html)
        self.assertIn("on a new branch from the default branch once it is merged", self.html)
        self.assertIn("the answer names the commit", self.html)

    def test_notes_anchor_on_their_own_row_not_on_the_tray_button(self):
        self.assertNotIn("anchorFor($('.tr-send'))", self.html)
        self.assertNotIn("anchorEl", self.html)

    def test_thread_pins_are_not_driven_by_a_page_scroll_listener(self):
        with open(os.path.join(os.path.dirname(HERE), "assets", "notes.js")) as fh:
            js = fh.read()
        self.assertIsNone(re.search(r"(?<![\w.])addEventListener\(\s*['\"]scroll['\"]", js))
        self.assertIsNone(re.search(r"(window|document)\.addEventListener\(\s*['\"]scroll['\"]", js))

    def test_a_drag_over_line_numbers_opens_the_composer_only_after_the_pointer_is_released(self):
        with open(os.path.join(os.path.dirname(HERE), "assets", "notes.js")) as fh:
            js = fh.read()
        paint = js[js.index("function paint("):]
        paint = paint[:paint.index("composer(ex)")]
        self.assertIn("if (sel && sel.ex === ex && !drag && row(ex, sb)) {", paint)
        up = js[js.index("addEventListener('pointerup'"):]
        up = up[:up.index("\n  });")]
        self.assertIn("const done = drag;", up)
        self.assertLess(up.index("drag = null;"), up.index("paint(done.ex)"))
        self.assertNotIn("paint(drag.ex)", up)


class HighlightShortcut(unittest.TestCase):
    """Alt+H flips the Highlight changes switch, and the page says so."""

    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.html = build.Page(json.load(fh), self.facts, self.src, self.dir).render()

    def test_the_switch_announces_its_shortcut(self):
        self.assertIn('aria-keyshortcuts="Alt+H"', self.html)
        self.assertIn("(Alt+H)", self.html)

    def test_the_shortcut_is_matched_on_the_key_code(self):
        self.assertIn("ev.code !== 'KeyH'", self.html)


class WholeFileData(unittest.TestCase):
    """The files the expander can show whole: those of an excerpt of a file the change touches and those of the rows the page shows, each once."""
    SV = "src/main/java/com/acme/shop/service/OrderService.java"
    CT = "src/main/java/com/acme/shop/controller/OrderController.java"
    MD = "src/main/java/com/acme/shop/model/Order.java"

    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)

    def files(self, content=None, f=None):
        return build.Page(content or self.content, f or self.facts, self.src, self.dir).payload()["files"]

    def second_look(self, content, code):
        look = copy.deepcopy(content["nodes"][0]["looks"][0])
        look["code"], look["callers"] = code, False
        content["nodes"][0]["looks"].append(look)

    def test_a_new_file_has_its_text_and_line_count_and_the_new_mark_only(self):
        e = self.files()[self.SV]
        self.assertEqual(e["text"], "\n".join(self.src.lines(self.SV)))
        self.assertEqual(e["n"], len(self.src.lines(self.SV)))
        self.assertTrue(e["new"])
        self.assertNotIn("chg", e)
        self.assertNotIn("rm", e)

    def test_a_changed_file_has_its_whole_file_marks(self):
        f = copy.deepcopy(self.facts)
        next(x for x in f["files"] if x["path"] == self.SV)["marks"] = {"new": False, "added": [[10, 12]], "removed": [[11, 1]]}
        e = self.files(f=f)[self.SV]
        self.assertEqual((e["chg"], e["rm"]), ([[10, 12]], [[11, 1]]))
        self.assertNotIn("new", e)

    def test_a_file_with_two_excerpts_is_embedded_once(self):
        c = copy.deepcopy(self.content)
        self.second_look(c, {"block": "public class OrderService"})
        payload = build.Page(c, self.facts, self.src, self.dir).payload()
        starts = {l["code"]["start"] for l in payload["nodes"]["service"]["look"]}
        self.assertEqual(len(starts), 2)
        self.assertEqual(list(payload["files"]).count(self.SV), 1)

    def test_a_file_only_shown_as_a_caller_row_is_embedded_and_no_file_beyond_cards_and_rows(self):
        c = copy.deepcopy(self.content)
        c["nodes"] = [n for n in c["nodes"] if n["id"] != "controller"]
        payload = build.Page(c, self.facts, self.src, self.dir).payload()
        self.assertEqual({s["path"] for s in payload["sites"].values()}, {self.CT})
        cards = {l["code"]["path"] for n in payload["nodes"].values() for l in n["look"] if l["code"]}
        self.assertNotIn(self.CT, cards)
        self.assertEqual(set(payload["files"]), cards | {self.CT})

    def test_an_excerpt_of_a_file_the_change_does_not_touch_gets_no_expander_but_is_embedded_as_a_link_target(self):
        c = copy.deepcopy(self.content)
        c["nodes"] = [n for n in c["nodes"] if n["id"] != "model"]
        self.second_look(c, {"path": self.MD, "block": "class Order"})
        f = copy.deepcopy(self.facts)
        f["files"] = [x for x in f["files"] if x["path"] != self.MD]
        payload = build.Page(c, f, self.src, self.dir).payload()
        self.assertIn(self.MD, [l["code"]["path"] for l in payload["nodes"]["service"]["look"]])
        self.assertEqual([l["code"]["whole"] for l in payload["nodes"]["service"]["look"] if l["code"]["path"] == self.MD], [False])
        self.assertIn(self.MD, {path for path, _, _ in payload["nav"]["targets"]})
        self.assertIn(self.MD, payload["files"])


class WholeFileExpander(unittest.TestCase):
    """The expander under an excerpt, as the page script and styles spell it, and the marker on the excerpt's own lines."""

    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.html = build.Page(json.load(fh), facts.compute(self.src), self.src, self.dir).render()
        assets = os.path.join(os.path.dirname(HERE), "assets")
        with open(os.path.join(assets, "page.js")) as fh:
            self.js = fh.read()
        with open(os.path.join(assets, "page.css")) as fh:
            self.css = fh.read()

    def fn(self, name):
        """The text of one top-level function of page.js, up to the next function at the same indent."""
        m = re.search(r"\n  function %s\(.*?(?=\n  function |\n  const \w+ = )" % name, self.js, re.S)
        self.assertIsNotNone(m, name)
        return m.group(0)

    def fn_src(self, name):
        m = re.search(r"\n  const %s = .*?</kbd></button>`;" % name, self.js, re.S)
        self.assertIsNotNone(m, name)
        return m.group(0)

    def keydown(self):
        m = re.search(r"addEventListener\('keydown', ev => \{\n    if \(ev\.code !== 'KeyE'.*?\n  \}\);", self.js, re.S)
        self.assertIsNotNone(m)
        return m.group(0)

    def test_the_button_is_a_labelled_toggle_of_the_excerpt_box(self):
        for part in ('class="xbtn"', 'aria-expanded="${full}"', 'aria-controls="${id}"'):
            self.assertIn(part, self.js)
        self.assertNotIn('data-x=', self.js)
        self.assertIn("Show the whole file (${count} lines)", self.js)
        self.assertNotIn("${what}", self.js)
        self.assertIn("`Show ${lineSpan({start: a, end: b})} only`", self.js)

    def test_the_button_script_is_in_the_built_page(self):
        self.assertIn("xbtn", self.html)
        self.assertIn("Show the whole file (", self.html)

    def test_expand_and_collapse_icons_exist_and_are_used(self):
        self.assertIn('"expand":', json.dumps(build.ICON))
        self.assertIn('"collapse":', json.dumps(build.ICON))
        self.assertRegex(self.js, r"D\.icon\[full \? 'collapse' : 'expand'\]")
        self.assertIn('"expand": "<svg', self.html)
        self.assertIn('"collapse": "<svg', self.html)

    def test_a_click_on_the_button_toggles_the_whole_file(self):
        self.assertRegex(self.js, r"closest\('\.xbtn'\)")
        self.assertRegex(self.js, r"if \(xb\) \{ toggleWhole\(xb\)")

    def test_the_whole_file_is_drawn_on_click_not_at_load(self):
        jumped = "short: () => codeHTML(f.text"   # the file view of a Cmd+click draws when fillCode asks its source
        self.assertEqual(len(re.findall(r"codeHTML\(f\.text", self.js)), 2)
        self.assertIn("codeHTML(f.text", self.fn("fillCode"))
        self.assertIn(jumped, self.fn("fileView"))
        self.assertNotRegex(self.js.replace(self.fn("fillCode"), "").replace(jumped, ""), r"f\.text|\.files\[[^\]]*\]\.text")
        self.assertIn("fillCode(ex, full, true)", self.fn("toggleWhole"))

    def test_drawing_an_excerpt_or_the_whole_file_announces_it_to_the_line_notes(self):
        self.assertRegex(self.fn("fillCode"), r"excerptReady\(ex\)")
        self.assertIn("new CustomEvent('prf:excerpt'", self.js)

    def test_only_rows_inside_the_original_range_get_the_in_class(self):
        self.assertIn("inside && l >= inside[0] && l <= inside[1] ? ' in'", self.js)
        self.assertIn("full ? codeHTML(f.text, 1, s.lang, s.hits, f.new ? {} : f, [s.start, s.end]) : s.short()", self.fn("fillCode"))
        self.assertIn("short: () => codeHTML(c.text, c.start, c.lang, [], c)}", self.fn("sourceOf"))

    def test_the_marker_rule_is_there_and_independent_of_the_highlight_switch(self):
        rule = re.search(r"(?m)^\.ex\.full \.ln\.in \.gl\{([^}]*)\}", self.css)
        self.assertIsNotNone(rule)
        self.assertNotIn("hl-off", self.css[self.css.index(".ex.full .ln.in .gl") - 20:][:rule.end()])
        self.assertNotRegex(self.css, r"hl-off[^{]*\.ln\.in")
        self.assertNotRegex(rule.group(1), r"--add-bg|--add-ink|--rm-line")
        self.assertNotIn("box-shadow", rule.group(1))
        self.assertIn("--gut:", rule.group(1))

    def test_the_button_announces_alt_e_and_shows_it_as_a_hint(self):
        self.assertIn('aria-keyshortcuts="Alt+E"', self.fn_src("expander"))
        self.assertIn('title="Alt+E"', self.fn_src("expander"))
        self.assertIn('<kbd aria-hidden="true">Alt+E</kbd>', self.js)
        self.assertRegex(self.css, r"(?m)^\.xbtn kbd\{")
        self.assertRegex(self.css, r"@media \(max-width:900px\),\(pointer:coarse\)\{\.xbtn kbd\{display:none\}\}")

    def test_render_emits_the_row_after_the_excerpt_box_only_for_a_file_in_the_change(self):
        self.assertRegex(self.js, r'<div class="ex" id="ex-\$\{k\}" hidden></div>\$\{l\.code\.whole \? \'<div class="xp" hidden></div>\' : \'\'\}')

    def test_the_expander_row_and_button_styles(self):
        css = self.css
        self.assertIn(".xp[hidden]{display:none}", css)
        self.assertRegex(css, r"\.xp\.is-full\{[^}]*position:sticky")
        self.assertRegex(css, r"\.xbtn svg\{[^}]*width:\d+px")
        self.assertRegex(css, r"(?m)^\.xbtn\{[^}]*height:32px")
        self.assertRegex(css, r"\.xbtn span\{[^}]*white-space:nowrap")
        self.assertNotRegex(css, r"\.xp\.(up|down)\b")

    def test_a_note_on_a_collapsed_excerpt_line_reopens_the_whole_file_through_the_button(self):
        with open(os.path.join(os.path.dirname(HERE), "assets", "notes.js")) as fh:
            self.assertIn('.xbtn[aria-controls="ex-${hit.k}"]', fh.read())

    def test_alt_e_is_matched_on_the_key_code_with_alt_alone(self):
        h = self.keydown()
        self.assertIn("ev.code !== 'KeyE'", h)
        for guard in ("!ev.altKey", "ev.ctrlKey", "ev.metaKey", "ev.shiftKey", "ev.repeat", "typing(ev.target)", "!current"):
            self.assertIn(guard, h)

    def reveal_code(self):
        return self.fn("reveal")

    def toggle_whole(self):
        return self.fn("toggleWhole")

    def escape_handler(self):
        m = re.search(r"document\.addEventListener\('keydown', ev => \{\n    if \(ev\.key !== 'Escape'.*?\n  \}\);\n", self.js, re.S)
        self.assertIsNotNone(m)
        return m.group(0)

    def test_opening_a_card_scrolls_the_drawer_only_on_open(self):
        m = re.search(r"function toggleCode\(btn, reveal = true\) \{.*?\n  \}\n", self.js, re.S)
        self.assertIsNotNone(m)
        self.assertIn("if (open && reveal) revealCode(btn);", m.group(0))
        self.assertEqual(self.js.count("revealCode(btn)"), 2)

    def test_revealing_a_card_reveals_its_button_above_its_opened_excerpt(self):
        r = self.fn("revealCode")
        self.assertIn("if (ex && !ex.hidden) reveal(btn, ex, ex);", r)
        self.assertNotIn("scrollTo(", r)

    def test_reveal_measures_the_drawer_below_its_sticky_header(self):
        r = self.reveal_code()
        self.assertIn("drawer.getBoundingClientRect()", r)
        self.assertIn("drawer.querySelector('.dh')", r)
        self.assertIn("top = box.top + (head ? head.offsetHeight : 0)", r)
        self.assertIn("scrollDrawer(", r)
        for window_based in ("window.", "innerHeight", "scrollIntoView", "scrollBy"):
            self.assertNotIn(window_based, r)

    def test_reveal_skips_the_scroll_when_a_third_of_the_visible_height_or_the_whole_span_shows(self):
        r = self.reveal_code()
        self.assertIn("if (shown >= (all ? b - a : Math.min(b - a, (box.bottom - top) / 3))) return;", r)
        self.assertLess(r.index("if (shown >="), r.index("scrollDrawer("))

    def test_reveal_puts_the_target_twelve_pixels_under_the_header(self):
        self.assertIn("scrollDrawer(drawer.scrollTop + to.getBoundingClientRect().top - top - 12)", self.reveal_code())
        self.assertIn("drawer.scrollTo({top: Math.max(0, top), behavior});", self.js)

    def test_reveal_is_smooth_unless_the_reader_prefers_reduced_motion(self):
        self.assertIn("const motion = () => matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';", self.js)
        self.assertIn("const behavior = motion();", self.js)
        self.assertIn("drawer.scrollTo({top: Math.max(0, top), behavior});", self.js)

    def test_reveal_leaves_focus_where_it_is(self):
        self.assertNotIn("focus(", self.reveal_code())

    def test_collapsing_the_whole_file_returns_focus_to_the_expander_button_without_scrolling(self):
        self.assertIn("rowOf(ex).querySelector('.xbtn').focus({preventScroll: true});", self.toggle_whole())

    def test_escape_collapses_a_visible_whole_file_through_the_expander_button(self):
        h = self.escape_handler()
        self.assertIn("const wholes = scope => [...scope.querySelectorAll('.xp.is-full')].map(x => x.previousElementSibling).filter(showing);", self.js)
        self.assertIn("if (ex) { ev.preventDefault(); toggleWhole(rowOf(ex).querySelector('.xbtn')); return; }", h)

    def test_escape_collapses_the_held_cards_whole_file_before_the_latest_expansion(self):
        h = self.escape_handler()
        self.assertIn("const held = cardHeld()", h)
        self.assertIn("(held && wholes(held)[0]) || wholes(drawer).sort((a, b) => b.dataset.expansion - a.dataset.expansion)[0]", h)

    def test_escape_closes_the_drawer_only_when_no_whole_file_shows(self):
        h = self.escape_handler()
        self.assertEqual(h.count("shut()"), 1)
        self.assertLess(h.index("toggleWhole("), h.index("shut()"))
        self.assertLess(h.index("return; }"), h.index("shut()"))

    def test_escape_still_ignores_the_note_composer_and_the_tray_and_a_closed_drawer(self):
        h = self.escape_handler()
        self.assertIn("ev.key !== 'Escape' || !current || (ev.target.closest && ev.target.closest('.nc, #tray'))", h)
        self.assertLess(h.index("closest('.nc, #tray')"), h.index("toggleWhole("))

    def test_the_walked_card_is_declared_with_current_before_render_and_reset_by_it(self):
        decl = re.search(r"\n  let ([^;]*);", self.js).group(1)
        self.assertRegex(decl, r"\bcurrent = null\b")
        self.assertRegex(decl, r"\bwalked = null\b")
        self.assertEqual(len(re.findall(r"\bwalked = null\b", self.js.split("function render")[0])), 1)
        body = re.search(r"function render\(id\) \{.*?\n  \}\n", self.js, re.S).group(0)
        self.assertIn("walked = null;", body)

    def test_alt_down_and_alt_up_with_no_card_held_both_move_to_the_first_card(self):
        m = re.search(r"function step\(d, cardsOnly, scroll = true\) \{.*?\n  \}\n", self.js, re.S)
        self.assertIsNotNone(m)
        self.assertIn("held ? stops[i + d] : stops[0]", m.group(0))
        self.assertNotRegex(m.group(0), r"d\s*[<>]\s*0\s*\?")

    def test_a_walked_card_heading_shows_a_solid_two_pixel_focus_outline(self):
        # focus-visible alone hides the ring after a mouse click opened the drawer
        self.assertRegex(self.css, r"\.looks h4:focus\{[^}]*outline:2px solid ")

    def test_the_drawer_keys_are_matched_on_the_key_code_with_alt_alone(self):
        m = re.search(r"const act = DRAWER_KEYS\[ev\.code\];\n(.*?)\n", self.js)
        self.assertIsNotNone(m)
        for guard in ("!act", "!ev.altKey", "ev.ctrlKey", "ev.metaKey", "ev.shiftKey", "ev.repeat", "typing(ev.target)", "!current"):
            self.assertIn(guard, m.group(1))
        for code in ("KeyL", "KeyR", "KeyP", "KeyN"):
            self.assertRegex(self.js, r"\b" + code + r": \(\) =>")
        for code in ("ArrowDown", "ArrowUp"):
            self.assertRegex(self.js, r"\b" + code + r": ev => step\(")

    def test_only_the_vertical_arrows_accept_shift_and_it_reaches_step_as_cards_only(self):
        self.assertRegex(self.js, r"const ALT_SHIFT_KEYS = \{ArrowDown: 1, ArrowUp: 1\};")
        self.assertIn("(ev.shiftKey && !ALT_SHIFT_KEYS[ev.code])", self.js)
        self.assertIn("ArrowDown: ev => step(1, ev.shiftKey)", self.js)
        self.assertIn("ArrowUp: ev => step(-1, ev.shiftKey)", self.js)
        self.assertIn("act(ev);", self.js)
        self.assertRegex(self.js, r"function step\(d, cardsOnly, scroll = true\)")

    def test_the_walk_stops_at_each_card_then_its_callers_summary_then_each_caller_of_an_open_list(self):
        self.assertIn("details.rel > summary, details.rel[open] > .sites > details.site > summary", self.js)
        self.assertRegex(self.js, r"cardsOnly \? \[\] : \[\.\.\.c\.querySelectorAll\(")
        self.assertRegex(self.js, r"cardsOf\(\)\.flatMap\(c => \[c\.querySelector\('h4'\),")

    def arrows(self):
        m = re.search(r"document\.addEventListener\('keydown', ev => \{\n(    if \(\(ev\.key !== 'ArrowRight'.*?)\n  \}\);", self.js, re.S)
        self.assertIsNotNone(m)
        return m.group(1)

    def test_the_bare_arrows_refuse_every_modifier_and_stay_inside_the_drawer(self):
        h = self.arrows()
        guard = h.split("\n")[0]
        for part in ("ev.altKey", "ev.ctrlKey", "ev.metaKey", "ev.shiftKey", "!current"):
            self.assertIn(part, guard)
        self.assertIn("drawer.contains(t)", h)

    def test_bare_left_on_a_closed_caller_closes_the_list_and_focuses_its_summary_but_on_an_open_one_only_closes_it(self):
        h = self.arrows()
        self.assertIn("t.matches('details.site > summary')", h)
        self.assertIn("if (!right && !site.open) {", h)
        self.assertIn("list.open = false;", h)
        self.assertIn("list.querySelector(':scope > summary').focus(", h)
        self.assertIn("else site.open = right;", h)
        self.assertLess(h.index("if (!right && !site.open)"), h.index("else site.open = right;"))

    def test_bare_right_and_left_on_the_callers_summary_open_filling_and_close_it(self):
        h = self.arrows()
        self.assertIn("t.matches('details.rel > summary')", h)
        self.assertIn("setRel(list, right);", h)
        self.assertRegex(self.js, r"const setRel = \(d, open\) => \{ const was = d\.open; d\.open = open; if \(open\) \{ fillRel\(d\); if \(!was\) revealOpened\(d\); \} \};")

    def test_alt_r_opens_the_callers_through_setrel_so_they_are_filled(self):
        self.assertRegex(self.js, r"KeyR: \(\) => \{[^}]*setRel\(d, !d\.open\)")
        self.assertNotRegex(self.js, r"KeyR: \(\) => \{[^}]*d\.open = !d\.open")

    def test_bare_right_only_shows_and_left_only_hides_the_lines_of_a_card_title(self):
        h = self.arrows()
        self.assertIn("t.matches('.looks > li > h4')", h)
        self.assertIn("querySelector('.show')", h)
        self.assertRegex(h, r"if \(!b\) return;\n\s+ev\.preventDefault\(\);")
        self.assertIn("if ((b.getAttribute('aria-expanded') === 'true') !== right) toggleCode(b);", h)

    def test_a_card_title_with_code_announces_the_arrows_and_one_without_does_not(self):
        self.assertIn("""<h4 tabindex="-1"${l.code ? ' aria-keyshortcuts="ArrowRight ArrowLeft"' : ''}>""", self.js)

    def test_the_callers_summary_announces_alt_r_and_the_arrows(self):
        self.assertIn('<summary aria-keyshortcuts="Alt+R ArrowRight ArrowLeft"', self.js)

    def test_step_takes_a_focused_callers_summary_as_the_current_stop_and_has_no_special_case(self):
        m = re.search(r"function step\(d, cardsOnly, scroll = true\) \{.*?\n  \}\n", self.js, re.S)
        self.assertIsNotNone(m)
        f = m.group(0)
        self.assertIn("at.matches('details.rel > summary') ? at", f)
        self.assertIn("const to = held ? stops[i + d] : stops[0];", f)
        self.assertNotIn("onCallers", f)
        self.assertIn("cardsOnly ? held.querySelector('h4')", f)

    def test_bare_right_on_an_already_open_callers_list_opens_and_focuses_the_first_caller_but_on_a_closed_one_only_opens_it(self):
        h = self.arrows()
        self.assertIn("wasOpen = list.open;", h)
        self.assertIn("setRel(list, right);", h)
        self.assertIn("right && wasOpen && list.querySelector(':scope > .sites > details.site > summary')", h)
        self.assertIn("openSite(first.parentElement);", h)
        self.assertIn("const openSite = site => { site.open = true; fillRow(site); revealOpened(site); };", self.js)
        self.assertIn("const fillRow = row => row.classList.contains('helper') ? fillHelper(row) : fillSite(row);", self.js)
        self.assertIn("first.focus(", h)
        self.assertLess(h.index("wasOpen = list.open"), h.index("setRel(list, right)"))
        self.assertLess(h.index("openSite(first.parentElement);"), h.index("first.focus("))

    def test_a_site_summary_announces_the_arrow_keys_that_open_and_close_it(self):
        m = re.search(r"function siteHTML\(k, how, via\) \{.*?<summary([^>]*)>", self.js, re.S)
        self.assertIsNotNone(m)
        self.assertIn('aria-keyshortcuts="ArrowRight ArrowLeft"', m.group(1))

    def test_an_opened_caller_does_not_list_its_own_callers(self):
        body = self.fn("fillSite")
        self.assertNotIn("siteHTML", body)
        self.assertNotIn("Called from", body)

    def test_an_opened_caller_with_calls_ends_after_its_github_link(self):
        body = self.fn("fillSite")
        self.assertIn("const next = s.calls.length || s.level ? ''", body)
        self.assertRegex(body, r"on GitHub</a></p>\$\{w && w\.gh .*?</p>` : ''\}\$\{next\}\$\{helpersHTML\(s\)\}`;")
        self.assertIn("if (!s.helpers) return '';", self.fn("helpersHTML"))

    def test_an_opened_caller_without_calls_says_where_the_call_starts_or_that_no_caller_was_found(self):
        body = self.fn("fillSite")
        self.assertIn("The call starts here, at a ${esc(s.entry)}.", body)
        self.assertIn("No caller found in the main code.", body)
        self.assertLess(body.index("s.calls.length || s.level ?"), body.index("s.entry ?"))

    def test_the_reached_from_count_still_walks_the_whole_chain_of_callers(self):
        self.assertIn("walk(s.calls)", self.fn("reach"))

    def test_no_up_selector_is_left_in_the_styles_or_the_script(self):
        self.assertNotRegex(self.css, r"\.up\b")
        self.assertNotRegex(self.js, r"""class="[^"]*\bup\b|\.up\b""")

    def test_a_focused_site_summary_gets_the_focus_outline_without_needing_the_keyboard_heuristic(self):
        self.assertRegex(self.css, r"\.site>summary:focus\{outline:2px solid var\(--inw\);outline-offset:2px\}")


class MapKeys(unittest.TestCase):
    """Walking the review map from the keyboard. The source checks pin the wiring, the node runs (map_keys_harness.js) drive the real page.js against a DOM stub."""

    # Two rows of boxes, a b c over d e, so sideways moves stay in a row and up and down cross to the other one
    BOXES = [dict(id="a", x=0, y=0, w=100, h=40), dict(id="b", x=200, y=0, w=100, h=40), dict(id="c", x=400, y=0, w=100, h=40),
             dict(id="d", x=0, y=100, w=100, h=40), dict(id="e", x=200, y=100, w=100, h=40)]

    @classmethod
    def setUpClass(cls):
        assets = os.path.join(os.path.dirname(HERE), "assets")
        with open(os.path.join(assets, "page.js")) as fh:
            cls.js = fh.read()
        with open(os.path.join(assets, "page.css")) as fh:
            cls.css = fh.read()

    def run_keys(self, steps, boxes=None, edges=()):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        r = subprocess.run(["node", os.path.join(HERE, "map_keys_harness.js")],
                           input=json.dumps({"js": self.js, "scenario": {"boxes": boxes or self.BOXES, "edges": list(edges), "steps": steps}}),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    @staticmethod
    def key(code, alt=False, shift=False, **more):
        return {"key": dict(code=code, alt=alt, shift=shift, **more)}

    def walk(self, code, **more):
        return self.key(code, alt=True, shift=True, **more)

    # What moves a box or its neighbours. Colour, opacity and shadow are how pointing is meant to show.
    LAYOUT = re.compile(r"(?:^|;)\s*(?:margin|padding|border(?:-(?:top|right|bottom|left))?(?:-(?:width|style))?\s*:|width|height|min-|max-|display|position|"
                        r"top|right|bottom|left|float|flex|gap|font|line-height|box-sizing|transform|translate|scale|zoom)")

    def layout_rules_on(self, classes, gained):
        """The selectors in page.css whose rule changes layout and can match a map box only now that it has the gained classes."""
        found = []
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)):
            for selector in selectors.split(","):
                subject = re.split(r"[\s>+~]+", selector.strip())[-1]
                tag, needed = re.match(r"[a-z]*", subject).group(), set(re.findall(r"\.([\w-]+)", subject))
                if tag in ("", "button") and needed <= set(classes) and needed & set(gained) and self.LAYOUT.search(body):
                    found.append(selector.strip())
        return found

    def test_pointing_at_a_box_gives_no_box_a_class_that_a_layout_rule_targets(self):
        edges = [dict(a="a", b="b"), dict(a="c", b="a")]
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        for how in ("point", "focus"):
            with self.subTest(how=how):
                before, after = self.run_keys([{"focus": "body"}, {how: "node:a"}], edges=edges)
                gained = {i: set(after["classes"][i]) - set(before["classes"][i]) for i in "abcde"}
                self.assertTrue(gained["a"] and gained["b"] and gained["c"], gained)
                self.assertEqual((gained["d"], gained["e"]), (set(), set()))
                for i in "abc":
                    self.assertEqual(self.layout_rules_on(after["classes"][i], gained[i]), [], f"box {i} gained {gained[i]}")
                # The box it uses and the box that uses it stay at full strength while the others dim
                for i in "bc":
                    self.assertTrue(any(f".map.focus .node.{c}" in self.css for c in gained[i]), gained[i])

    def test_the_boxes_are_buttons_so_the_browser_clicks_them_on_enter(self):
        with open(os.path.join(HERE, "build.py")) as fh:
            self.assertIn('<button type="button" class="{cls}" data-id="{nid}"', fh.read())

    def test_every_box_declares_its_keys_and_the_map_has_one_tab_stop(self):
        steps = self.run_keys([{"focus": "body"}])
        keys = steps[0]["keyshortcuts"]
        for i in "abcde":
            self.assertEqual(keys[i], "Alt+Shift+ArrowRight Alt+Shift+ArrowLeft Alt+Shift+ArrowUp Alt+Shift+ArrowDown ArrowRight Enter ArrowLeft")
            self.assertIn("Alt+Shift+arrows", steps[0]["title"][i])
        self.assertEqual(steps[0]["tabIndex"], dict(a=0, b=-1, c=-1, d=-1, e=-1))

    def test_the_first_press_focuses_the_first_box_whatever_the_direction(self):
        for code in ("ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown"):
            with self.subTest(code=code):
                s = self.run_keys([{"focus": "body"}, self.walk(code)])
                self.assertEqual(s[1]["focus"], "node:a")
                self.assertTrue(s[1]["prevented"])

    def test_alt_shift_right_and_left_walk_along_the_row(self):
        s = self.run_keys([{"focus": "node:a"}, self.walk("ArrowRight"), self.walk("ArrowRight"), self.walk("ArrowLeft")])
        self.assertEqual([x["focus"] for x in s[1:]], ["node:b", "node:c", "node:b"])

    def test_alt_shift_down_and_up_cross_to_the_row_below_and_back(self):
        s = self.run_keys([{"focus": "node:b"}, self.walk("ArrowDown"), self.walk("ArrowUp")])
        self.assertEqual([x["focus"] for x in s[1:]], ["node:e", "node:b"])

    def test_sideways_never_leaves_the_row_and_up_and_down_pick_the_box_in_line(self):
        s = self.run_keys([{"focus": "node:d"}, self.walk("ArrowRight"), self.walk("ArrowRight"), self.walk("ArrowUp"), self.walk("ArrowUp")])
        self.assertEqual([x["focus"] for x in s[1:]], ["node:e", "node:e", "node:b", "node:b"])

    def test_at_an_edge_nothing_moves_but_the_key_is_still_taken(self):
        for start, code in (("a", "ArrowLeft"), ("a", "ArrowUp"), ("c", "ArrowRight"), ("d", "ArrowDown"), ("d", "ArrowLeft"), ("c", "ArrowUp")):
            with self.subTest(start=start, code=code):
                s = self.run_keys([{"focus": f"node:{start}"}, self.walk(code)])
                self.assertEqual(s[1]["focus"], f"node:{start}")
                self.assertTrue(s[1]["prevented"])

    def test_the_tab_stop_follows_focus(self):
        s = self.run_keys([{"focus": "node:a"}, self.walk("ArrowRight"), self.walk("ArrowDown")])
        self.assertEqual(s[1]["tabIndex"], dict(a=-1, b=0, c=-1, d=-1, e=-1))
        self.assertEqual(s[2]["tabIndex"], dict(a=-1, b=-1, c=-1, d=-1, e=0))

    def test_right_opens_the_focused_box_and_moves_focus_to_the_first_card_title(self):
        s = self.run_keys([{"focus": "node:b"}, self.key("ArrowRight")])
        self.assertEqual(s[1]["open"], ["b"])
        self.assertEqual(s[1]["focus"], "card:first")
        self.assertEqual(s[1]["hash"], "#b")
        self.assertTrue(s[1]["prevented"])

    def test_opening_a_drawer_with_cards_focuses_the_first_card_title_not_the_drawer_title(self):
        for k in (self.key("ArrowRight"), self.key("Enter")):
            with self.subTest(k=k["key"]["code"]):
                s = self.run_keys([{"focus": "node:a"}, k])
                self.assertEqual(s[1]["focus"], "card:first")
                self.assertNotEqual(s[1]["focus"], "d-title")

    def test_opening_a_drawer_without_cards_focuses_the_drawer_title(self):
        boxes = [dict(b, cards=0) if b["id"] == "b" else b for b in self.BOXES]
        for k in (self.key("ArrowRight"), self.key("Enter")):
            with self.subTest(k=k["key"]["code"]):
                s = self.run_keys([{"focus": "node:b"}, k], boxes)
                self.assertEqual(s[1]["open"], ["b"])
                self.assertEqual(s[1]["focus"], "d-title")

    def test_bare_right_right_after_opening_shows_the_first_cards_lines(self):
        boxes = [dict(b, code=True) for b in self.BOXES]
        s = self.run_keys([{"focus": "node:a"}, self.key("ArrowRight"), self.key("ArrowRight")], boxes)
        self.assertEqual(s[1]["focus"], "card:first")
        self.assertEqual(s[1]["shown"], [])
        self.assertEqual(s[2]["shown"], ["ex-0"])
        self.assertTrue(s[2]["prevented"])

    def test_alt_n_lands_on_the_first_card_of_the_next_drawer(self):
        s = self.run_keys([{"focus": "node:a"}, self.key("Enter"), self.key("KeyN", alt=True)])
        self.assertEqual(s[2]["open"], ["b"])
        self.assertEqual(s[2]["focus"], "card:first")
        self.assertTrue(s[2]["prevented"])

    def test_alt_n_into_a_drawer_without_cards_lands_on_its_title_and_alt_p_goes_back_to_a_card(self):
        boxes = [dict(b, cards=0) if b["id"] == "b" else b for b in self.BOXES]
        s = self.run_keys([{"focus": "node:a"}, self.key("Enter"), self.key("KeyN", alt=True), self.key("KeyP", alt=True)], boxes)
        self.assertEqual([x["focus"] for x in s[2:]], ["d-title", "card:first"])
        self.assertEqual([x["open"] for x in s[2:]], [["b"], ["a"]])

    def test_enter_opens_the_focused_box_and_moves_focus_to_the_first_card_title(self):
        s = self.run_keys([{"focus": "node:c"}, self.key("Enter")])
        self.assertEqual(s[1]["open"], ["c"])
        self.assertEqual(s[1]["focus"], "card:first")

    def test_left_closes_the_open_box_and_focus_stays_on_it(self):
        s = self.run_keys([{"focus": "node:b"}, self.key("ArrowRight"), {"focus": "node:b"}, self.key("ArrowLeft")])
        self.assertEqual(s[2]["open"], ["b"])
        self.assertEqual(s[3]["open"], [])
        self.assertEqual(s[3]["focus"], "node:b")
        self.assertEqual(s[3]["hash"], "")
        self.assertTrue(s[3]["prevented"])

    def test_left_on_a_box_that_is_not_open_does_nothing_and_is_left_to_the_browser(self):
        s = self.run_keys([{"focus": "node:b"}, self.key("ArrowRight"), {"focus": "node:c"}, self.key("ArrowLeft")])
        self.assertEqual(s[3]["open"], ["b"])
        self.assertEqual(s[3]["focus"], "node:c")
        self.assertFalse(s[3]["prevented"])

    def test_esc_closes_the_drawer_and_focus_returns_to_the_box_it_opened_from(self):
        s = self.run_keys([{"focus": "node:d"}, self.key("ArrowRight"), self.key("Escape", key="Escape")])
        self.assertEqual(s[1]["focus"], "card:first")
        self.assertEqual(s[2]["open"], [])
        self.assertEqual(s[2]["focus"], "node:d")

    def test_esc_returns_to_the_box_opened_by_enter_too(self):
        s = self.run_keys([{"focus": "node:e"}, self.key("Enter"), self.key("Escape", key="Escape")])
        self.assertEqual(s[2]["focus"], "node:e")

    def test_alt_shift_up_and_down_inside_the_open_drawer_still_step_the_card_titles(self):
        s = self.run_keys([{"focus": "node:a"}, self.key("ArrowRight"), self.walk("ArrowDown"), self.walk("ArrowDown"), self.walk("ArrowUp")])
        self.assertEqual([x["focus"] for x in s[2:]], ["card:second", "card:second", "card:first"])
        self.assertTrue(all(x["prevented"] for x in s[2:]))
        self.assertEqual(s[-1]["open"], ["a"])

    def test_alt_shift_left_and_right_inside_the_open_drawer_do_not_walk_the_map(self):
        s = self.run_keys([{"focus": "node:a"}, self.key("ArrowRight"), self.walk("ArrowRight"), self.walk("ArrowLeft")])
        self.assertEqual([x["focus"] for x in s[2:]], ["card:first", "card:first"])
        self.assertFalse(any(x["prevented"] for x in s[2:]))

    def test_alt_shift_in_the_drawer_does_not_leave_for_the_map_even_with_a_card_focused(self):
        s = self.run_keys([{"focus": "node:a"}, self.key("ArrowRight"), self.walk("ArrowDown")])
        self.assertEqual(s[2]["focus"], "card:second")

    def test_alt_shift_walks_from_the_map_while_the_drawer_is_open_and_focus_is_outside_it(self):
        s = self.run_keys([{"focus": "node:a"}, self.key("ArrowRight"), {"focus": "node:a"}, self.walk("ArrowRight")])
        self.assertEqual(s[3]["focus"], "node:b")
        self.assertEqual(s[3]["open"], ["a"])

    def test_the_keys_are_ignored_in_a_text_field(self):
        for k in (self.walk("ArrowRight"), self.key("ArrowRight"), self.key("Enter")):
            with self.subTest(k=k):
                s = self.run_keys([{"focus": "node:a"}, {"focus": "field"}, k])
                self.assertEqual(s[2]["focus"], "field")
                self.assertEqual(s[2]["open"], [])
                self.assertFalse(s[2]["prevented"])

    def test_a_held_key_does_not_repeat_the_walk_or_the_open(self):
        s = self.run_keys([{"focus": "node:a"}, self.walk("ArrowRight", repeat=True), self.key("ArrowRight", repeat=True)])
        self.assertEqual(s[1]["focus"], "node:a")
        self.assertEqual(s[2]["open"], [])
        self.assertFalse(s[1]["prevented"] or s[2]["prevented"])

    def test_other_modifiers_are_left_to_the_browser(self):
        for extra in ({"ctrl": True}, {"meta": True}):
            with self.subTest(extra=extra):
                s = self.run_keys([{"focus": "node:a"}, self.walk("ArrowRight", **extra), self.key("ArrowRight", **extra)])
                self.assertEqual(s[2]["focus"], "node:a")
                self.assertEqual(s[2]["open"], [])
        s = self.run_keys([{"focus": "node:a"}, self.key("ArrowRight", alt=True), self.key("ArrowRight", shift=True)])
        self.assertEqual(s[2]["open"], [])
        self.assertFalse(s[1]["prevented"] or s[2]["prevented"])

    def test_alt_shift_arrows_outside_the_map_and_drawer_with_the_body_focused_still_start_the_walk(self):
        s = self.run_keys([{"focus": "node:c"}, {"focus": "body"}, self.walk("ArrowLeft")])
        self.assertEqual(s[2]["focus"], "node:a")

    def test_a_box_with_nothing_on_screen_is_skipped(self):
        boxes = [dict(b, hidden=b["id"] == "b") for b in self.BOXES]
        s = self.run_keys([{"focus": "node:a"}, self.walk("ArrowRight")], boxes)
        self.assertEqual(s[1]["focus"], "node:c")

    def test_the_drawer_key_guard_leaves_alt_shift_outside_the_drawer_alone(self):
        m = re.search(r"const act = DRAWER_KEYS\[ev\.code\];\n.*?\n(.*?)\n", self.js)
        self.assertIsNotNone(m)
        self.assertIn("(ev.shiftKey && !drawer.contains(ev.target))", m.group(1))

    # A read-first box above the bands and a docs box below them, both outside the map div
    ROWS = [dict(id="r", x=0, y=-100, w=100, h=40, where="first")] + BOXES + [dict(id="x", x=0, y=300, w=100, h=40, where="after")]

    def test_down_from_the_read_first_box_lands_on_the_first_band_box(self):
        s = self.run_keys([{"focus": "node:r"}, self.walk("ArrowDown")], self.ROWS)
        self.assertEqual(s[1]["focus"], "node:a")
        self.assertTrue(s[1]["prevented"])

    def test_the_walk_reaches_the_docs_box_from_the_lowest_band_row_and_back_up_to_read_first(self):
        s = self.run_keys([{"focus": "node:d"}, self.walk("ArrowDown"), self.walk("ArrowUp"), {"focus": "node:a"}, self.walk("ArrowUp")], self.ROWS)
        self.assertEqual([x["focus"] for x in s[1:3]], ["node:x", "node:d"])
        self.assertEqual(s[4]["focus"], "node:r")

    def test_enter_on_a_docs_box_opens_its_drawer(self):
        s = self.run_keys([{"focus": "node:x"}, self.key("Enter")], self.ROWS)
        self.assertEqual(s[1]["open"], ["x"])
        self.assertEqual(s[1]["focus"], "card:first")

    def test_right_opens_and_left_closes_a_read_first_box(self):
        s = self.run_keys([{"focus": "node:r"}, self.key("ArrowRight"), {"focus": "node:r"}, self.key("ArrowLeft")], self.ROWS)
        self.assertEqual(s[1]["open"], ["r"])
        self.assertEqual(s[3]["open"], [])
        self.assertEqual(s[3]["focus"], "node:r")

    def test_the_new_boxes_declare_their_keys_and_the_map_keeps_one_tab_stop(self):
        s = self.run_keys([{"focus": "node:x"}], self.ROWS)
        for i in "rx":
            self.assertIn("Enter", s[0]["keyshortcuts"][i])
            self.assertIn("Alt+Shift+arrows", s[0]["title"][i])
        self.assertEqual(sorted(i for i, t in s[0]["tabIndex"].items() if t == 0), ["x"])

    def test_a_focused_box_shows_a_solid_focus_outline(self):
        self.assertRegex(self.css, r"\.node:focus\{")


class DrawerWidth(unittest.TestCase):
    """The handle on the drawer's left edge, which the page script drives."""

    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.html = build.Page(json.load(fh), self.facts, self.src, self.dir).render()

    def test_the_handle_is_a_focusable_separator_for_the_drawer(self):
        tag = re.search(r'<div class="grip"[^>]*>', self.html).group(0)
        for part in ('id="grip"', 'role="separator"', 'aria-controls="drawer"', 'tabindex="0"'):
            self.assertIn(part, tag)

    def test_the_handle_follows_the_drawer_in_the_page(self):
        self.assertLess(self.html.index('id="drawer"'), self.html.index('id="grip"'))

    def test_the_drawer_width_is_a_property_the_script_can_set(self):
        self.assertIn("width:var(--dw,", self.html)


class CommandLine(unittest.TestCase):
    """facts, validate and build through the command line, against a real git repository."""

    def run_cli(self, *args):
        return subprocess.run([sys.executable, os.path.join(HERE, "pr_focus.py"), *args], capture_output=True, text=True)

    def test_facts_validate_and_build_in_a_git_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = os.path.join(tmp, "repo"), os.path.join(tmp, "out")
            shutil.copytree(os.path.join(FIXTURES, "layered-java"), repo)
            os.remove(os.path.join(repo, "content.json"))
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q", ".")
            git("commit", "-q", "--allow-empty", "-m", "Start")
            base = git("rev-parse", "HEAD")
            git("add", "-A")
            git("commit", "-q", "-m", "Add the shop")
            r = self.run_cli("facts", "--out", out, "--head", "HEAD", "--base", base, "--repo", repo, "--repo-url", "https://example.invalid/acme/shop")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("style layered", r.stdout)
            self.assertIn("4 code files in 4 bands", r.stdout)
            shutil.copy(os.path.join(FIXTURES, "layered-java", "content.json"), out)
            r = self.run_cli("validate", "--out", out)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "0 errors, 0 warnings"), r.stdout + r.stderr)
            r = self.run_cli("build", "--out", out)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(os.path.join(out, "page.html")) as fh:
                page = fh.read()
            self.assertIn("https://example.invalid/acme/shop/blob/", page)

    def test_a_repository_without_origin_says_what_to_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], cwd=tmp, check=True)
            r = self.run_cli("facts", "--out", os.path.join(tmp, "out"), "--head", "HEAD", "--base", "HEAD", "--repo", tmp)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("--repo-url", r.stderr)


class ChangeOfOnlyTests(unittest.TestCase):
    """A change whose only code is in test files maps them, through the command line against a real git repository."""

    FIXTURE = "src/test/java/com/acme/shop/support/OrderFixtures.java"
    TEST = "src/test/java/com/acme/shop/service/OrderServiceTest.java"
    DATA = "src/test/resources/orders.json"
    TESTS = {
        FIXTURE: "package com.acme.shop.support;\n\nimport com.acme.shop.model.Order;\n\npublic class OrderFixtures {\n"
                 "    public static Order anOrder() {\n        return new Order(\"1\");\n    }\n}\n",
        TEST: "package com.acme.shop.service;\n\nimport com.acme.shop.support.OrderFixtures;\nimport org.junit.jupiter.api.Test;\n\n"
              "class OrderServiceTest {\n    @Test\n    void cancelsAnOrder() {\n        OrderFixtures.anOrder();\n    }\n}\n",
    }

    def run_cli(self, *args):
        r = subprocess.run([sys.executable, os.path.join(HERE, "pr_focus.py"), *args], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def facts_of_change(self, change):
        """Runs facts on a commit that writes `change` on top of layered-java, and gives the output directory, stdout and facts."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        repo, out = os.path.join(tmp, "repo"), os.path.join(tmp, "out")
        shutil.copytree(os.path.join(FIXTURES, "layered-java"), repo)
        os.remove(os.path.join(repo, "content.json"))
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q", ".")
        git("add", "-A")
        git("commit", "-q", "-m", "Add the shop")
        base = git("rev-parse", "HEAD")
        for path, text in change.items():
            os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
            with open(os.path.join(repo, path), "w") as fh:
                fh.write(text)
        git("add", "-A")
        git("commit", "-q", "-m", "Change the shop")
        stdout = self.run_cli("facts", "--out", out, "--head", "HEAD", "--base", base, "--repo", repo, "--repo-url", "https://example.invalid/acme/shop")
        with open(os.path.join(out, "facts.json")) as fh:
            return out, stdout, json.load(fh)

    @staticmethod
    def rows(f):
        return {r["path"]: (r["kind"], r.get("test", False)) for r in f["files"]}

    def read_json(self, out, name):
        with open(os.path.join(out, name)) as fh:
            return json.load(fh)

    def test_facts_maps_the_changed_tests_and_the_tests_script_still_reads_them_as_tests(self):
        out, stdout, f = self.facts_of_change(dict(self.TESTS, **{self.DATA: "{}\n"}))
        self.assertEqual(self.rows(f), {self.FIXTURE: ("code", True), self.TEST: ("code", True), self.DATA: ("config", True)})
        self.assertIn("2 code files", stdout)
        self.assertIn("0 tests left out", stdout)
        self.assertEqual(sorted(p for b in f["bands"] for p in b["paths"]), sorted(self.TESTS))
        self.assertEqual([(e["a"], e["b"]) for e in f["edges"]], [(self.TEST, self.FIXTURE)])
        self.assertEqual({r["path"]: r.get("lines") for r in f["files"] if r["kind"] == "code"},
                         {p: len(text.splitlines()) for p, text in self.TESTS.items()})
        self.assertEqual(sorted(n["path"] for n in self.read_json(out, "content.skeleton.json")["nodes"]), sorted([*self.TESTS, self.DATA]))
        # To the tests script they are test files, not code that lacks a test
        self.assertEqual(f["tests"]["untested"], [])
        self.assertEqual(sorted(r["path"] for r in f["tests"]["files"]), sorted(self.TESTS))

    def merge_validate_build(self, out, *notes):
        """Writes the reader notes over the skeleton, runs merge, validate and build, and gives the page and its data."""
        content = self.read_json(out, "content.skeleton.json")
        content.update(title="Order test support", architecture=dict(style=content["architecture"]["style"], source=dict(unwritten=True)),
                       executive_summary=dict(heading="Testing cancellation", paragraphs=["A test builds an order.", "A helper supplies it."]),
                       stories_skipped="The change models no business process.", skim=dict(items=["Nothing else changed."]))
        next(n for n in content["nodes"] if n["path"] == notes[0][0])["important"] = True
        why = dict(no_choice="It describes the code.")
        os.makedirs(os.path.join(out, "notes"))
        with open(os.path.join(out, "content.json"), "w") as fh:
            json.dump(content, fh)
        with open(os.path.join(out, "notes", "reader-1.json"), "w") as fh:
            json.dump([dict(path=path, summary="Supports the cancellation test.", why=why,
                            looks=[dict(title="The code", text="It handles an order.", why=why, code=dict(block=block), **more)])
                       for path, block, more in notes], fh)
        self.assertIn(f"merged {len(notes)} files", self.run_cli("merge", "--out", out))
        self.assertEqual(self.run_cli("validate", "--out", out).strip().splitlines()[-1], "0 errors, 0 warnings")
        self.run_cli("build", "--out", out)
        with open(os.path.join(out, "page.html")) as fh:
            page = fh.read()
        return page, json.loads(re.search(r'<script type="application/json" id="route-data">(.*?)</script>', page, re.S).group(1))

    def test_merge_validate_and_build_give_the_changed_tests_boxes_without_callers_or_tested_by(self):
        out, _, _ = self.facts_of_change(self.TESTS)
        # One look names the symbol to find callers of and one leaves them to be inferred
        page, data = self.merge_validate_build(out, (self.FIXTURE, "static Order anOrder", dict(callers="anOrder")),
                                               (self.TEST, "void cancelsAnOrder", {}))
        self.assertEqual(sorted(n["title"] for n in data["nodes"].values()), ["OrderFixtures", "OrderServiceTest"])
        for n in data["nodes"].values():
            with self.subTest(box=n["title"]):
                self.assertEqual([(look["calls"], look["tests"]) for look in n["look"]], [([], None)])
        self.assertEqual(data["sites"], {})
        self.assertIn("Only tests changed, so the changed tests have boxes", page)
        self.assertNotIn("Tests are left out on purpose", page)

    def test_tests_beside_only_a_build_or_doc_file_are_still_mapped(self):
        for path, kind in (("pom.xml", "config"), ("docs/testing.md", "doc")):
            with self.subTest(path=path):
                out, _, f = self.facts_of_change(dict(self.TESTS, **{path: "text\n"}))
                self.assertEqual(self.rows(f), {self.FIXTURE: ("code", True), self.TEST: ("code", True), path: (kind, False)})
                self.assertEqual(sorted(p for b in f["bands"] for p in b["paths"]), sorted(self.TESTS))

    def test_tests_beside_changed_main_code_stay_left_out(self):
        main = "src/main/java/com/acme/shop/model/Order.java"
        with open(os.path.join(FIXTURES, "layered-java", main)) as fh:
            changed = fh.read() + "// changed\n"
        out, stdout, f = self.facts_of_change(dict(self.TESTS, **{main: changed}))
        self.assertEqual(self.rows(f), {self.FIXTURE: ("test", False), self.TEST: ("test", False), main: ("code", False)})
        self.assertIn("2 tests left out", stdout)
        self.assertEqual([p for b in f["bands"] for p in b["paths"]], [main])
        self.assertEqual([n["path"] for n in self.read_json(out, "content.skeleton.json")["nodes"]], [main])
        page, data = self.merge_validate_build(out, (main, "class Order", {}))
        self.assertEqual([n["title"] for n in data["nodes"].values()], ["Order"])
        self.assertIn("Tests are left out on purpose", page)
        self.assertNotIn("Only tests changed", page)

    def test_the_checks_leave_mapped_tests_out(self):
        files = [dict(path=self.FIXTURE, kind="code", status="A", test=True), dict(path="pom.xml", kind="config", status="M")]
        src = mock.Mock(cwd="repo", head="head")
        with mock.patch.object(checks, "locks", return_value={}) as locks, mock.patch.object(checks, "cycles", return_value={}) as cycles, \
                mock.patch.object(checks, "diagrams", return_value={}) as diagrams:
            checks.compute(src, files, [])
        self.assertEqual(locks.call_args.args[-1], {"pom.xml"})
        self.assertEqual((cycles.call_args.args[-2], diagrams.call_args.args[-1]), (set(), set()))


KOTLIN_FILE = ["class A {", "    fun isLive(): Boolean = x", "", "    /**", "     * doc", "     */", "    fun takeFor(r: R): D =",
               "        if (a) b(c)", "        else d(e)", "", "    fun next() {}", "}"]


class ExcerptEnds(unittest.TestCase):
    def test_a_function_with_an_expression_body_ends_where_the_expression_does(self):
        self.assertEqual(jvm.block(KOTLIN_FILE, 7), (4, 9))

    def test_a_one_line_expression_function_ends_on_its_line(self):
        self.assertEqual(jvm.block(KOTLIN_FILE, 2), (2, 2))

    def test_a_property_with_a_getter_ends_after_the_getter(self):
        lines = ["    val isDecline: Boolean", "        get() = x", "", "    override fun equals(o: Any?): Boolean {", "        return true", "    }"]
        self.assertEqual(jvm.block(lines, 1), (1, 2))
        self.assertEqual(jvm.block(lines, 4), (4, 6))

    def test_a_function_inside_a_companion_object_ends_before_the_closing_brace(self):
        lines = ["    companion object {", "        fun newClaim(a: A): C =", "            C(a)", "    }", "}"]
        self.assertEqual(jvm.block(lines, 2), (2, 3))

    def test_a_class_with_a_constructor_over_several_lines_ends_at_its_closing_brace(self):
        lines = ["class X(", "    val a: Int,", ") : Y {", "    fun f() = 1", "}"]
        self.assertEqual(jvm.block(lines, 1), (1, 5))

    def test_a_java_field_over_two_lines_ends_at_its_semicolon(self):
        self.assertEqual(jvm.block(["    private int x =", "        5;", "    int y;"], 1), (1, 2))

    def test_a_default_argument_does_not_turn_a_braced_function_into_an_expression(self):
        lines = ["fun f(a: Int = 5) {", "    println(a)", "}", "fun g() {}"]
        self.assertEqual(jvm.block(lines, 1), (1, 3))


class DeclarationsAfterFirst(unittest.TestCase):
    def test_a_range_that_runs_into_the_next_function_names_its_line(self):
        self.assertEqual(jvm.declarations_after_first(KOTLIN_FILE, 4, 11), [11])

    def test_a_range_that_ends_with_its_declaration_names_nothing(self):
        self.assertEqual(jvm.declarations_after_first(KOTLIN_FILE, 4, 9), [])

    def test_local_values_in_a_body_are_no_declarations(self):
        self.assertEqual(jvm.declarations_after_first(["        val a = 1", "        val b = 2"], 1, 2), [])

    def test_a_range_that_opens_on_a_body_statement_names_nothing(self):
        self.assertEqual(jvm.declarations_after_first(["        return x", "    fun next() {}"], 1, 2), [])


class RunIntoNextDeclarationWarning(unittest.TestCase):
    SERVICE = "src/main/java/com/acme/shop/service/OrderService.java"

    def check_look(self, root, lines):
        src = DirSource(root)
        f = facts.compute(src)
        with open(os.path.join(root, "content.json")) as fh:
            c = json.load(fh)
        c["nodes"][0]["looks"][0]["code"] = {"lines": lines}
        return validate.check(c, f, src, root)

    def test_a_look_that_ends_inside_the_next_method_is_warned_about(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "shop")
            shutil.copytree(os.path.join(FIXTURES, "layered-java"), root)
            with open(os.path.join(root, self.SERVICE)) as fh:
                text = fh.read().rstrip().removesuffix("}")
            with open(os.path.join(root, self.SERVICE), "w") as fh:
                fh.write(text + "\n    public Order reopenOrder(String id) {\n        return orderRepository.findById(id);\n    }\n}\n")
            errors, warnings = self.check_look(root, [16, 22])
        self.assertEqual(errors, [])
        self.assertTrue(any("run into the next declaration" in w for w in warnings), warnings)

    def check_two_methods(self, code):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "shop")
            shutil.copytree(os.path.join(FIXTURES, "layered-java"), root)
            with open(os.path.join(root, self.SERVICE)) as fh:
                text = fh.read().rstrip().removesuffix("}")
            with open(os.path.join(root, self.SERVICE), "w") as fh:
                fh.write(text + "\n    public Order reopenOrder(String id) {\n        return orderRepository.findById(id);\n    }\n}\n")
            src = DirSource(root)
            with open(os.path.join(root, "content.json")) as fh:
                c = json.load(fh)
            c["nodes"][0]["looks"][0]["code"] = code
            return validate.check(c, facts.compute(src), src, root)

    def test_a_block_with_to_over_two_methods_is_not_warned_about(self):
        errors, warnings = self.check_two_methods({"block": "public Order cancelOrder", "to": 22})
        self.assertEqual((errors, warnings), ([], []))

    def test_a_lines_selector_over_the_same_two_methods_is_warned_about(self):
        errors, warnings = self.check_two_methods({"lines": [16, 22]})
        self.assertEqual(errors, [])
        self.assertTrue(any("run into the next declaration" in w for w in warnings), warnings)

    def test_a_look_over_a_whole_class_is_not_warned_about(self):
        errors, warnings = self.check_look(os.path.join(FIXTURES, "layered-java"), [6, 19])
        self.assertEqual((errors, warnings), ([], []))


class OpensOnFunction(unittest.TestCase):
    def test_an_excerpt_that_opens_on_a_function_is_recognised(self):
        for text in ["    /** doc */\n    private fun recordX(a: A): Mono<Void> {",
                     "  @Bean\n  public Mono<Void> charge(Order o) {",
                     "fun <T> take(x: T) = x"]:
            with self.subTest(text=text):
                self.assertTrue(jvm.opens_on_function(text))

    def test_an_excerpt_that_opens_on_anything_else_is_not(self):
        for text in ["data class ChargingAttemptKey(val a: A)",
                     "public class Foo extends Bar {",
                     "companion object {",
                     "    val isDecline: Boolean",
                     "    // c\n    return foo(x)",
                     "enum class UnansweredCause {"]:
            with self.subTest(text=text):
                self.assertFalse(jvm.opens_on_function(text))


class CallersFalseOnFunctionWarning(unittest.TestCase):
    ROOT = os.path.join(FIXTURES, "layered-java")
    MESSAGE = "callers is false on an excerpt that opens on a function"

    def check_service_look(self, code=None, callers="absent"):
        class WithHistory(DirSource):
            def commits(self):
                return [(ExampleContent.SHA, "Look the order up first")]

            def commit_message(self, sha):
                return "Look the order up first so a wrong id leaves nothing half cancelled."

        src = WithHistory(self.ROOT)
        f = facts.compute(src, pr=dict(number=1, url="https://example.invalid/pr/1", body=ExampleContent.QUOTE))
        with open(os.path.join(HERE, "..", "examples", "layered-java.content.json")) as fh:
            c = json.load(fh)
        look = next(n for n in c["nodes"] if n["id"] == "service")["looks"][0]
        if code is not None:
            look["code"] = code
        if callers == "absent":
            del look["callers"]
        else:
            look["callers"] = callers
        return validate.check(c, f, src, self.ROOT)

    def test_callers_false_on_a_method_excerpt_is_warned_about(self):
        errors, warnings = self.check_service_look(callers=False)
        self.assertEqual(errors, [])
        self.assertTrue(any(self.MESSAGE in w for w in warnings), warnings)

    def test_the_same_method_excerpt_without_callers_is_not_warned_about(self):
        errors, warnings = self.check_service_look()
        self.assertEqual(errors, [])
        self.assertFalse(any(self.MESSAGE in w for w in warnings), warnings)

    def test_callers_false_on_an_excerpt_that_opens_on_the_class_line_is_not_warned_about(self):
        errors, warnings = self.check_service_look(code={"block": "public class OrderService"}, callers=False)
        self.assertEqual(errors, [])
        self.assertFalse(any(self.MESSAGE in w for w in warnings), warnings)


class NodeIds(unittest.TestCase):
    def test_every_fixture_gets_valid_unique_ids_in_its_skeleton(self):
        for name in sorted(os.listdir(FIXTURES)):
            with self.subTest(fixture=name):
                ids = [n["id"] for n in facts.skeleton(compute(name))["nodes"]]
                self.assertTrue(ids)
                self.assertEqual(len(ids), len(set(ids)))
                for i in ids:
                    self.assertRegex(i, r"^[a-z][a-z0-9]*$")

    def test_an_adr_gets_its_number_in_the_id(self):
        self.assertEqual(facts.short_id("doc/adr/0014-charge-x.md", "doc", set()), "adr14")

    def test_a_second_file_with_the_same_name_gets_a_number(self):
        self.assertEqual(facts.short_id("a/OrderController.kt", "code", {"ordercontroller"}), "ordercontroller2")

    def test_an_id_that_would_start_with_a_digit_starts_with_f(self):
        self.assertTrue(facts.short_id("doc/0001-x.md", "doc", set()).startswith("f"))


class DefaultTitles(unittest.TestCase):
    def test_code_shows_its_name_without_extension(self):
        self.assertEqual(facts.default_title("src/main/kotlin/dto.kt", "code"), "dto")

    def test_an_adr_shows_its_number(self):
        self.assertEqual(facts.default_title("doc/adr/0014-charge-x.md", "doc"), "ADR 14")

    def test_another_doc_shows_its_file_name(self):
        self.assertEqual(facts.default_title("doc/mongodb.md", "doc"), "mongodb.md")


class PageTitles(unittest.TestCase):
    SHA = "f82e7d0c6a1b2c3d4e5f60718293a4b5c6d7e8f9"

    def blob_prefix(self, repo):
        return f"https://github.com/example-org/{repo}/blob/{self.SHA}/"

    def test_default_title_names_the_repository_not_the_commit_of_a_blob_prefix(self):
        self.assertEqual(build.default_title(self.blob_prefix("shop"), 2434), "shop #2434")

    def test_default_title_drops_a_service_suffix(self):
        self.assertEqual(build.default_title(self.blob_prefix("widget-service"), 106), "widget #106")

    def test_default_title_without_a_number_says_focus(self):
        self.assertEqual(build.default_title(self.blob_prefix("widget-service"), None), "widget focus")

    def test_default_title_without_a_repository_url_names_the_pr(self):
        self.assertEqual(build.default_title("", 7), "PR #7")
        self.assertEqual(build.default_title(None, 7), "PR #7")


class SplitBandNames(unittest.TestCase):
    def placed(self, *pkgs):
        return {f"f{i}": dict(pkg=p) for i, p in enumerate(pkgs)}

    def test_bands_take_the_package_below_the_layer_and_number_equal_names(self):
        placed = self.placed("domain/service", "domain/model", "domain/model")
        self.assertEqual(layers.split_names("Domain", [["f0"], ["f1"], ["f2"]], placed),
                         ["Domain service", "Domain model, part 1", "Domain model, part 2"])

    def test_two_bands_that_take_no_package_are_told_apart_by_part_numbers(self):
        placed = self.placed("service", "service", "model", "service", "service", "model", "model", "model", "model")
        chunks = [["f0", "f1", "f2"], ["f3", "f4", "f5", "f6", "f7", "f8"]]
        self.assertEqual(layers.split_names("Domain", chunks, placed), ["Domain, part 1", "Domain, part 2"])

    def test_a_band_with_five_of_six_files_in_one_package_is_named_after_it(self):
        placed = self.placed("service", "service", "model", "service", "model", "model", "model", "model", "model")
        chunks = [["f0", "f1", "f2"], ["f3", "f4", "f5", "f6", "f7", "f8"]]
        self.assertEqual(layers.split_names("Domain", chunks, placed), ["Domain", "Domain model"])

    def test_an_empty_name_stays_as_it_is(self):
        placed = self.placed("a/b", "a/c")
        self.assertEqual(layers.split_names("", [["f0"], ["f1"]], placed), ["", ""])

    def test_one_chunk_keeps_the_layer_name(self):
        self.assertEqual(layers.split_names("Domain", [["f0"]], self.placed("domain/model")), ["Domain"])


class Sources(unittest.TestCase):
    def setUp(self):
        self.src = DirSource(os.path.join(FIXTURES, "layered-java"))
        self.sources = sources.compute(self.src, facts.compute(self.src))

    def test_the_kdoc_of_a_changed_declaration_is_read(self):
        service = next(f for f in self.sources["files"] if f["path"].endswith("OrderService.java"))
        cancel = next(d for d in service["declarations"] if d["name"] == "cancelOrder")
        self.assertIn("Reads the order before anything changes", cancel["kdoc"]["text"])

    def test_a_directory_without_history_has_no_commits_and_no_pr_body(self):
        self.assertEqual((self.sources["commits"], self.sources["pr_body"]), ([], ""))

    def test_a_text_names_the_adr_by_number_and_the_doc_by_path(self):
        files = ["doc/adr/0014-a.md", "doc/adr/0015-b.md", "doc/x.md", "doc/y.md"]
        self.assertEqual(sources.mentions("See ADR 14 and doc/x.md", files), ["doc/adr/0014-a.md", "doc/x.md"])

    def test_a_trailing_comment_after_a_string_with_slashes_is_found(self):
        self.assertEqual(jvm.trailing_comment('val a = "http://x" // why'), "// why")

    def test_a_line_without_a_comment_has_none(self):
        self.assertIsNone(jvm.trailing_comment("foo()"))

    def test_a_constructor_value_is_no_declaration_of_its_class(self):
        names_ = [d["name"] for d in jvm.declarations(["class X(", "    val a: Int", ") {", "}"])]
        self.assertEqual(names_, ["X"])

    def test_a_companion_object_is_named_so(self):
        names_ = [d["name"] for d in jvm.declarations(["class X {", "    companion object {", "        fun f() = 1", "    }", "}"])]
        self.assertIn("companion object", names_)

    def test_changed_lines_of_a_git_diff_come_from_its_hunk_headers(self):
        diff = "+++ b/a.kt\n@@ -1,2 +3,4 @@\n+x\n+++ b/b.kt\n@@ -0,0 +7 @@\n+y\n"
        g = object.__new__(source.GitSource)
        g.base, g.head, g.cwd = "base", "head", "."
        with mock.patch.object(source, "git", return_value=diff):
            self.assertEqual(g.changed_lines(), {"a.kt": {3, 4, 5, 6}, "b.kt": {7}})


class DiffMarks(unittest.TestCase):
    def parse(self, body, path="a.kt"):
        return facts.parse_diff(f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n{body}").get(path)

    def test_an_added_line_that_reads_like_a_file_header_does_not_drop_the_later_hunks(self):
        self.assertEqual(self.parse("@@ -1 +1,2 @@\n-a\n+x\n+++ i\n@@ -9 +10 @@\n-q\n+r\n")["added"], [[1, 2], [10, 10]])

    def test_a_removed_line_that_reads_like_a_file_header_keeps_a_new_file_apart(self):
        self.assertFalse(self.parse("@@ -1,2 +1,0 @@\n--- a\n-b\n")["new"])

    def test_an_added_range_is_marked_as_added(self):
        self.assertEqual(self.parse("@@ -4,0 +5,3 @@\n+x\n"), dict(new=False, added=[[5, 7]], removed=[]))

    def test_a_replaced_hunk_counts_as_added_and_not_as_removed(self):
        self.assertEqual(self.parse("@@ -4,2 +4,3 @@\n+x\n"), dict(new=False, added=[[4, 6]], removed=[]))

    def test_adjacent_hunks_merge_into_one_range(self):
        self.assertEqual(self.parse("@@ -3 +3 @@\n-o\n+x\n@@ -4 +4,2 @@\n-p\n+y\n+z\n")["added"], [[3, 5]])

    def test_hunks_with_a_gap_stay_apart(self):
        self.assertEqual(self.parse("@@ -3 +3 @@\n-o\n+x\n@@ -9 +9 @@\n-p\n+y\n")["added"], [[3, 3], [9, 9]])

    def test_a_pure_removal_is_a_point_after_the_line_above_it(self):
        self.assertEqual(self.parse("@@ -5,3 +4,0 @@\n-x\n"), dict(new=False, added=[], removed=[[4, 3]]))

    def test_a_one_line_removal_without_a_count_in_the_header_removes_one_line(self):
        self.assertEqual(self.parse("@@ -5 +4,0 @@\n-x\n")["removed"], [[4, 1]])

    def test_a_removal_at_the_top_of_a_file_comes_after_line_zero(self):
        self.assertEqual(self.parse("@@ -1,2 +0,0 @@\n-x\n")["removed"], [[0, 2]])

    def test_a_new_file_is_new_and_has_no_ranges(self):
        text = "diff --git a/n.kt b/n.kt\nnew file mode 100644\n--- /dev/null\n+++ b/n.kt\n@@ -0,0 +1,5 @@\n+x\n"
        self.assertEqual(facts.parse_diff(text)["n.kt"], dict(new=True, added=[], removed=[]))

    def test_a_deleted_file_has_no_entry(self):
        text = "diff --git a/d.kt b/d.kt\ndeleted file mode 100644\n--- a/d.kt\n+++ /dev/null\n@@ -1,5 +0,0 @@\n-x\n"
        self.assertEqual(facts.parse_diff(text), {})

    def test_a_file_after_a_new_file_is_not_marked_new(self):
        text = ("diff --git a/n.kt b/n.kt\n--- /dev/null\n+++ b/n.kt\n@@ -0,0 +1 @@\n+x\n"
                "diff --git a/m.kt b/m.kt\n--- a/m.kt\n+++ b/m.kt\n@@ -1 +1 @@\n+y\n")
        self.assertFalse(facts.parse_diff(text)["m.kt"]["new"])

    def test_marks_of_a_file_added_by_the_change_is_new_whatever_the_diff_says(self):
        self.assertTrue(facts.marks_of({}, dict(path="a.kt", status="A"))["new"])

    def test_marks_of_without_a_diff_is_new(self):
        self.assertTrue(facts.marks_of(None, dict(path="a.kt", status="M"))["new"])

    def test_marks_of_a_modified_file_is_its_parsed_entry(self):
        entry = dict(new=False, added=[[2, 3]], removed=[])
        self.assertEqual(facts.marks_of({"a.kt": entry}, dict(path="a.kt", status="M")), entry)

    def test_marks_of_a_modified_file_missing_from_the_diff_is_empty(self):
        self.assertEqual(facts.marks_of({}, dict(path="a.kt", status="M")), dict(new=False, added=[], removed=[]))

    def test_compute_marks_every_fixture_file_as_new(self):
        rows = compute("layered-java")["files"]
        self.assertTrue(rows and all(r["marks"]["new"] for r in rows))

    def test_compute_marks_a_modified_file_from_the_sources_diff(self):
        src = DirSource(os.path.join(FIXTURES, "layered-java"))
        row = src.changed()[0][1]
        diff = f"diff --git a/{row} b/{row}\n--- a/{row}\n+++ b/{row}\n@@ -1 +1 @@\n+y\n"
        with mock.patch.object(src, "diff_text", return_value=diff), \
                mock.patch.object(src, "changed", return_value=[("M", row)]):
            marks = {r["path"]: r.get("marks") for r in facts.compute(src)["files"]}
        self.assertEqual(marks[row], dict(new=False, added=[[1, 1]], removed=[]))

    def test_compute_gives_a_deleted_file_no_marks(self):
        src = DirSource(os.path.join(FIXTURES, "layered-java"))
        row = src.changed()[0][1]
        with mock.patch.object(src, "changed", return_value=[("D", row)]):
            files = facts.compute(src)["files"]
        self.assertNotIn("marks", files[0])


class ExcerptMarks(unittest.TestCase):
    def marks(self, added=(), removed=(), new=False):
        return dict(new=new, added=[list(a) for a in added], removed=[list(r) for r in removed])

    def test_a_new_file_is_marked_new_only(self):
        self.assertEqual(excerpts.marks_in(self.marks(new=True), 3, 9), {"new": True})

    def test_a_range_is_clipped_to_the_excerpt(self):
        self.assertEqual(excerpts.marks_in(self.marks(added=[(1, 20)]), 5, 8), {"chg": [[5, 8]]})

    def test_a_range_outside_the_excerpt_is_dropped(self):
        self.assertEqual(excerpts.marks_in(self.marks(added=[(1, 4), (9, 12)]), 5, 8), {})

    def test_a_range_touching_the_first_and_the_last_line_is_kept(self):
        self.assertEqual(excerpts.marks_in(self.marks(added=[(2, 5), (8, 9)]), 5, 8), {"chg": [[5, 5], [8, 8]]})

    def test_a_removal_point_just_above_the_excerpt_is_kept(self):
        self.assertEqual(excerpts.marks_in(self.marks(removed=[(4, 2)]), 5, 8), {"rm": [[4, 2]]})

    def test_a_removal_point_after_the_last_line_is_kept(self):
        self.assertEqual(excerpts.marks_in(self.marks(removed=[(8, 1)]), 5, 8), {"rm": [[8, 1]]})

    def test_a_removal_point_outside_the_excerpt_is_dropped(self):
        self.assertEqual(excerpts.marks_in(self.marks(removed=[(3, 1), (9, 1)]), 5, 8), {})

    def test_added_ranges_and_removal_points_come_together(self):
        self.assertEqual(excerpts.marks_in(self.marks(added=[(6, 7)], removed=[(8, 4)]), 5, 8), {"chg": [[6, 7]], "rm": [[8, 4]]})

    def test_falsy_marks_give_nothing(self):
        self.assertEqual(excerpts.marks_in(None, 1, 9), {})
        self.assertEqual(excerpts.marks_in({}, 1, 9), {})


class MarkdownSections(unittest.TestCase):
    LINES = ["# T", "", "## Decision", "a", "## Consequences", "b"]

    def test_a_heading_with_its_hashes_and_its_text_alone_give_the_same_section(self):
        self.assertEqual(excerpts.markdown_section(self.LINES, "Decision"), (3, 4))
        self.assertEqual(excerpts.markdown_section(self.LINES, "## Decision"), (3, 4))

    def test_a_last_heading_extends_the_section_to_the_end_of_that_heading(self):
        self.assertEqual(excerpts.markdown_section(self.LINES, "Decision", last="Consequences"), (3, 6))

    def test_a_heading_given_by_text_finds_it_at_any_level(self):
        lines = ["# T", "## Parent", "### Sub", "x", "## Next"]
        self.assertEqual(excerpts.markdown_section(lines, "Sub"), (3, 4))


class AroundNearFileEdges(unittest.TestCase):
    def around(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "x.txt"), "w") as fh:
                fh.write(text)
            ex = excerpts.resolve(DirSource(tmp), "x.txt", {"around": "^b$", "before": 5, "after": 9})
        return ex["start"], ex["end"]

    def test_before_and_after_past_the_ends_of_the_file_are_cut_to_the_file(self):
        self.assertEqual(self.around("a\nb\nc"), (1, 3))

    def test_a_file_that_ends_in_a_newline_has_no_line_after_its_last(self):
        self.assertEqual(self.around("a\nb\nc\n"), (1, 3))


class BuiltPageDetails(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)

    def page(self, content=None):
        return build.Page(content or self.content, self.facts, self.src, self.dir)

    def test_the_map_intro_sits_in_a_closed_how_to_read_the_map_disclosure(self):
        html = self.page().render()
        m = re.search(r'<details class="how">(.*?)</details>', html, re.S)
        self.assertTrue(m)
        self.assertEqual(html.count('<details class="how"'), 1)
        inner = m.group(1)
        self.assertTrue(inner.startswith("<summary>Reading the map</summary>"))
        self.assertIn(build.esc(build.INTRO["layered"]), inner)
        self.assertIn(build.esc(build.MAP_HOW), inner)
        for outside in ('<p class="rule-note">', 'class="legend"'):
            self.assertIn(outside, html)
            self.assertNotIn(outside, inner)
        self.assertIn("come from", self.page().arch_html())
        self.assertIn("come from", re.search(r'<p class="rule-note">(.*?)</p>', html, re.S).group(1))

    def test_the_page_declares_utf8_before_anything_else(self):
        self.assertTrue(self.page().render().startswith('<meta charset="utf-8">'))

    def test_a_node_without_a_title_shows_no_extension_in_its_button(self):
        names_ = re.findall(r'<span class="name">(.*?)</span>', self.page().render())
        self.assertEqual(len(names_), 4)
        self.assertEqual([n for n in names_ if ".java" in n], [])

    def test_every_important_node_is_in_the_payload(self):
        c = copy.deepcopy(self.content)
        c["nodes"][1]["important"] = True
        html = self.page(c).render()
        data = next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if t.strip().startswith("{"))
        self.assertEqual(json.loads(data)["imp"], ["service", "controller"])

    def test_prose_leaves_the_pages_fixed_text_and_sources_out(self):
        prose = self.page().prose()
        for fixed in (build.STORIES_HOW, build.MAP_HOW, *build.INTRO.values()):
            self.assertNotIn(fixed, prose)
        self.assertNotIn("Source:", prose)

    def test_a_reason_without_text_adds_no_quote_to_the_prose(self):
        c = copy.deepcopy(self.content)
        c["nodes"][0]["summary"] = "Cancels an order."
        c["nodes"][0]["looks"][0]["text"] = "Reads first."
        prose = self.page(c).prose()
        self.assertNotIn("a missing id fails with nothing to undo", prose)
        self.assertNotIn("Why.", prose)

    def test_a_reason_with_text_is_written_as_why_and_the_text(self):
        c = copy.deepcopy(self.content)
        c["nodes"][0]["why"]["text"] = "a missing id must leave nothing to undo"
        self.assertIn("Why. a missing id must leave nothing to undo", self.page(c).prose())

    def story_content(self, **story):
        c = copy.deepcopy(self.content)
        c["stories"] = [dict(where=[dict(step=1, text="Cancels.")], **story)]
        return c

    def test_a_story_spec_adds_its_title_description_and_notes_to_the_prose(self):
        c = self.story_content(spec="story.json")
        spec = dict(title="Cancel an order", description="The shopper asks and the order is refused when missing.",
                    actors=[], sentences=[dict(changed=True, note="The service reads the order first.")])
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "story.json"), "w") as fh:
                json.dump(spec, fh)
            prose = build.Page(c, self.facts, self.src, tmp).prose()
        self.assertIn("### Cancel an order", prose)
        self.assertIn("The shopper asks and the order is refused when missing.", prose)
        self.assertIn("- The service reads the order first.", prose)

    def test_an_svg_story_adds_nothing_but_its_where_steps_to_the_prose(self):
        c = self.story_content(svg="story.svg")
        prose = build.Page(c, self.facts, self.src, self.dir).prose()
        self.assertNotIn("###", prose)
        self.assertIn("1. Cancels.", prose)

    def test_the_boxes_of_one_package_are_read_together_at_the_place_of_its_first_box(self):
        page = self.page()
        page.nodes = {k: dict(path=f"{pkg}/{k}.java") for k, pkg in (("a1", "pkgA"), ("b1", "pkgB"), ("a2", "pkgA"))}
        page.num = {"a1": 1, "b1": 2, "a2": 3}
        self.assertEqual(page.box_order(["a1", "b1", "a2"]), ["a1", "a2", "b1"])

    def payload_of(self, path, marks):
        for f in self.facts["files"]:
            if f["path"] == path:
                f["marks"] = marks
        page = self.page()
        page.render()
        return page.payload()

    def test_an_excerpt_of_a_file_changed_in_part_carries_its_changed_lines_and_removal_points(self):
        path = self.content["nodes"][0]["path"]
        ex = excerpts.resolve(self.src, path, self.content["nodes"][0]["looks"][0]["code"])
        marks = dict(new=False, added=[[ex["start"], ex["start"]]], removed=[[ex["end"], 2]])
        code = self.payload_of(path, marks)["nodes"]["service"]["look"][0]["code"]
        self.assertEqual((code["chg"], code["rm"], "new" in code), ([[ex["start"], ex["start"]]], [[ex["end"], 2]], False))

    def test_an_excerpt_of_a_new_file_carries_new_and_no_ranges(self):
        code = self.payload_of(self.content["nodes"][1]["path"],
                               dict(new=True, added=[], removed=[]))["nodes"]["controller"]["look"][0]["code"]
        self.assertEqual((code["new"], "chg" in code, "rm" in code), (True, False, False))

    def test_a_call_site_in_a_changed_file_carries_its_marks(self):
        data = self.payload_of(self.content["nodes"][1]["path"], dict(new=True, added=[], removed=[]))
        site = next(s for s in data["sites"].values() if s["cls"] == "OrderController")
        self.assertTrue(site["new"])

    def test_a_call_site_in_a_file_the_change_leaves_alone_carries_no_marks(self):
        for f in self.facts["files"]:
            f.pop("marks", None)
        page = self.page()
        page.render()
        sites = page.payload()["sites"]
        self.assertTrue(sites and not any({"new", "chg", "rm"} & set(s) for s in sites.values()))

    def test_the_page_embeds_the_colours_of_the_change_marks(self):
        html = self.page().render()
        self.assertIn("--add-bg", html)
        self.assertIn("--rm-line", html)

    def test_an_unwritten_reason_names_what_it_is_about(self):
        c = copy.deepcopy(self.content)
        c["nodes"][0]["why"] = {"unwritten": True, "about": "reading first"}
        self.assertIn("Why. No reason is written down for reading first.", self.page(c).prose())


class ExampleContent(unittest.TestCase):
    QUOTE = "The shop cancels with DELETE /orders/{id}, like every other removal in its API."
    SHA = "1a2b3c4d5" + "0" * 31

    def test_the_shipped_example_validates_against_the_fixture(self):
        class WithHistory(DirSource):
            def commits(self):
                return [(ExampleContent.SHA, "Look the order up first")]

            def commit_message(self, sha):
                return "Look the order up first so a wrong id leaves nothing half cancelled."

        dir_ = os.path.join(FIXTURES, "layered-java")
        src = WithHistory(dir_)
        f = facts.compute(src, pr=dict(number=1, url="https://example.invalid/pr/1", body=self.QUOTE))
        with open(os.path.join(HERE, "..", "examples", "layered-java.content.json")) as fh:
            example = json.load(fh)
        self.assertEqual(validate.check(example, f, src, dir_), ([], []))


class SummaryOutput(unittest.TestCase):
    def test_the_summary_prints_one_line_per_band_and_the_edges_against_the_order(self):
        f = compute("layered-java")
        out = StringIO()
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(out):
            pr_focus.print_summary(f, tmp)
        text = out.getvalue()
        for band in ("Controller", "Service", "Repository", "Model"):
            self.assertEqual(len([l for l in text.splitlines() if l.startswith("  b") and f" {band} " in l]), 1, text)
        self.assertIn("against the band order: 0 edges", text)


class EarlierFacts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, data):
        with open(os.path.join(self.out, name), "w") as fh:
            json.dump(data, fh)

    def exists(self, name):
        return os.path.exists(os.path.join(self.out, name))

    def test_facts_for_a_new_head_are_kept_as_the_earlier_ones(self):
        self.write("facts.json", dict(head="A"))
        self.write("content.json", {})
        pr_focus.keep_earlier_facts(self.out, "B")
        self.assertEqual((self.exists("facts.json"), self.exists("facts.prev.json")), (False, True))

    def test_facts_for_the_same_head_stay(self):
        self.write("facts.json", dict(head="A"))
        self.write("content.json", {})
        pr_focus.keep_earlier_facts(self.out, "A")
        self.assertEqual((self.exists("facts.json"), self.exists("facts.prev.json")), (True, False))

    def test_earlier_facts_already_kept_are_not_overwritten(self):
        self.write("facts.json", dict(head="B"))
        self.write("facts.prev.json", dict(head="A"))
        self.write("content.json", {})
        pr_focus.keep_earlier_facts(self.out, "C")
        with open(os.path.join(self.out, "facts.prev.json")) as fh:
            self.assertEqual(json.load(fh)["head"], "A")

    def test_without_a_content_file_nothing_moves(self):
        self.write("facts.json", dict(head="A"))
        pr_focus.keep_earlier_facts(self.out, "B")
        self.assertEqual((self.exists("facts.json"), self.exists("facts.prev.json")), (True, False))


class ReadAgainSinceEarlierHead(unittest.TestCase):
    PATH = "src/main/java/com/acme/shop/service/OrderService.java"

    def test_changed_boxes_changed_excerpts_and_new_files_are_listed(self):
        dir_ = os.path.join(FIXTURES, "layered-java")
        with open(os.path.join(dir_, "content.json")) as fh:
            content = json.load(fh)
        content["nodes"] = [n for n in content["nodes"] if n["id"] != "controller"]
        with tempfile.TemporaryDirectory() as tmp:
            old_root = os.path.join(tmp, "old")
            shutil.copytree(dir_, old_root)
            file = os.path.join(old_root, self.PATH)
            with open(file) as fh:
                text = fh.read()
            with open(file, "w") as fh:
                fh.write(text.replace("return orderRepository.findById(id);", "return null;"))
            new, old = DirSource(dir_), DirSource(old_root)
            new.changed_between = lambda earlier: {self.PATH}
            facts_now = facts.compute(new)
            facts_before = copy.deepcopy(facts_now)
            facts_before["head"] = "old"
            facts_before["files"] = [f for f in facts_before["files"] if not f["path"].endswith("OrderController.java")]
            again = validate.since(content, facts_before, facts_now, old, new)
        self.assertIn(f"service: {self.PATH} changed", again)
        self.assertTrue(any(x.startswith("service look[0]: the code of lines") for x in again), again)
        self.assertTrue(any(x.startswith("new file ") and x.endswith("OrderController.java") for x in again), again)


class StoryWhereNamesChangedClass(unittest.TestCase):
    def since_for(self, nodes, stories, changed):
        src = mock.Mock()
        src.changed_between.return_value = set(changed)
        return validate.since(dict(nodes=nodes, stories=stories), dict(head="old", files=[]), dict(files=[]), None, src)

    def test_story_whose_where_names_a_changed_file_is_listed(self):
        out = self.since_for([dict(id="foo", path="a/Foo.kt")], [dict(where=[dict(text="`Foo.bar` does it")])], {"a/Foo.kt"})
        self.assertIn("stories[0]: its where names Foo, which changed", out)

    def test_story_whose_where_names_an_unchanged_file_is_not_listed(self):
        out = self.since_for([dict(id="foo", path="a/Foo.kt")], [dict(where=[dict(text="`Foo.bar` does it")])], {"b/Other.kt"})
        self.assertFalse(any(x.startswith("stories[") for x in out), out)

    def test_a_name_that_only_starts_like_a_changed_class_is_not_listed(self):
        out = self.since_for([dict(id="foo", path="a/Foo.kt")], [dict(where=[dict(text="`Foobar` does it")])], {"a/Foo.kt"})
        self.assertFalse(any(x.startswith("stories[") for x in out), out)

    def test_a_node_title_is_the_name_a_story_has_to_use(self):
        out = self.since_for([dict(id="adr14", title="ADR 14", path="docs/adr/0014-use-kotlin.md")],
                             [dict(where=[dict(text="`ADR 14`")])], {"docs/adr/0014-use-kotlin.md"})
        self.assertIn("stories[0]: its where names ADR 14, which changed", out)


class BuildClearsEarlierFacts(unittest.TestCase):
    def test_a_successful_build_deletes_facts_prev(self):
        dir_ = os.path.join(FIXTURES, "layered-java")
        src = DirSource(dir_)
        f = facts.compute(src)
        f["source"] = dict(kind="dir", root=dir_)
        with tempfile.TemporaryDirectory() as out:
            with open(os.path.join(out, "facts.json"), "w") as fh:
                json.dump(f, fh)
            with open(os.path.join(out, "facts.prev.json"), "w") as fh:
                json.dump(f, fh)
            shutil.copy(os.path.join(dir_, "content.json"), out)
            r = subprocess.run([sys.executable, os.path.join(HERE, "pr_focus.py"), "build", "--out", out], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse(os.path.exists(os.path.join(out, "facts.prev.json")))

    def test_the_page_can_be_written_elsewhere_than_next_to_the_prose(self):
        dir_ = os.path.join(FIXTURES, "layered-java")
        f = facts.compute(DirSource(dir_))
        f["source"] = dict(kind="dir", root=dir_)
        with tempfile.TemporaryDirectory() as tmp:
            out, page = os.path.join(tmp, "out"), os.path.join(tmp, "elsewhere", "x.html")
            os.makedirs(out)
            with open(os.path.join(out, "facts.json"), "w") as fh:
                json.dump(f, fh)
            shutil.copy(os.path.join(dir_, "content.json"), out)
            r = subprocess.run([sys.executable, os.path.join(HERE, "pr_focus.py"), "build", "--out", out, "--page", page], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(os.path.exists(page))
            self.assertTrue(os.path.exists(os.path.join(out, "prose.md")))
            self.assertTrue(os.path.exists(os.path.join(out, "page.html")))

    def test_the_page_checks_and_the_page_copy_sit_next_to_the_page(self):
        dir_ = os.path.join(FIXTURES, "layered-java")
        f = facts.compute(DirSource(dir_))
        f["source"] = dict(kind="dir", root=dir_)
        with tempfile.TemporaryDirectory() as tmp:
            out, page = os.path.join(tmp, "out"), os.path.join(tmp, "elsewhere", "x.html")
            os.makedirs(out)
            with open(os.path.join(out, "facts.json"), "w") as fh:
                json.dump(f, fh)
            shutil.copy(os.path.join(dir_, "content.json"), out)
            r = subprocess.run([sys.executable, os.path.join(HERE, "pr_focus.py"), "build", "--out", out, "--page", page], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            for target in (os.path.join(out, "page.html"), os.path.join(out, "page-checks.js"), page):
                self.assertTrue(os.path.exists(target), target)


class ArrowSideSlots(unittest.TestCase):
    """Where arrows end along one box side, from sideSlots in the ports block of page.js run under node."""

    ASSETS = os.path.join(os.path.dirname(HERE), "assets")

    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        if not cls.node:
            return
        with open(os.path.join(cls.ASSETS, "page.js")) as fh:
            js = fh.read()
        a, b = js.find("// ports:begin"), js.find("// ports:end")
        assert 0 <= a < b, "ports markers missing in page.js"
        cls.ports = js[a:b]

    def setUp(self):
        if not self.node:
            self.skipTest("node is not on PATH, sideSlots runs only under node")

    def run_js(self, calls):
        """Each call is (items, w), items a string of i for incoming and o for outgoing. Returns the slots and PITCH."""
        driver = (
            self.ports
            + "\nconst calls = JSON.parse(process.argv[1]);"
            + "\nconsole.log(JSON.stringify({pitch: PITCH, out: calls.map(([s, w]) =>"
            + " sideSlots([...s].map(c => ({in: c === 'i'})), w))}));"
        )
        res = subprocess.run([self.node, "-e", driver, json.dumps(calls)], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.pitch = data["pitch"]
        return data["out"]

    def slots(self, items, w):
        return self.run_js([[items, w]])[0]

    def test_items_that_fit_each_get_their_own_slot_in_item_order(self):
        slots = self.slots("ioioio", 270)
        self.assertEqual([s["at"] for s in slots], [[0], [1], [2], [3], [4], [5]])
        self.assertFalse(any(s["merged"] for s in slots))

    def test_slots_stay_inside_the_side_strictly_increasing_and_a_pitch_apart(self):
        for w in (270, 120):
            slots = self.slots("iiiioo", w)
            xs = [s["x"] for s in slots]
            self.assertEqual(len(slots), 6, w)
            self.assertTrue(all(0 <= x <= w for x in xs), (w, xs))
            self.assertTrue(all(b > a for a, b in zip(xs, xs[1:])), (w, xs))
            self.assertTrue(all(b - a >= self.pitch for a, b in zip(xs, xs[1:])), (w, xs))

    def test_a_single_item_is_centred_on_the_side(self):
        slots = self.slots("i", 100)
        self.assertEqual([(s["x"], s["at"], s["merged"]) for s in slots], [(50, [0], False)])

    def test_incoming_items_that_do_not_fit_share_one_merged_slot(self):
        slots = self.slots("i" * 30, 270)
        self.assertEqual(len(slots), 1)
        self.assertTrue(slots[0]["merged"])
        self.assertEqual(slots[0]["at"], list(range(30)))

    def test_outgoing_items_keep_their_own_slots_when_incoming_ones_merge(self):
        items = "o" + "i" * 20 + "oo"
        slots = self.slots(items, 270)
        merged = [s for s in slots if s["merged"]]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["at"], list(range(1, 21)))
        own = sorted(s["at"][0] for s in slots if not s["merged"])
        self.assertEqual(own, [0, 21, 22])

    def test_the_merged_slot_sits_at_the_first_incoming_item_in_order(self):
        slots = self.slots("oo" + "i" * 20 + "o", 270)
        self.assertEqual([s["merged"] for s in slots], [False, False, True, False])
        self.assertEqual(slots[2]["at"][0], 2)

    def test_a_single_incoming_item_is_never_merged_however_crowded_the_side_is(self):
        slots = self.slots("o" * 12 + "i" + "o" * 12, 60)
        self.assertFalse(any(s["merged"] for s in slots))
        self.assertEqual(len(slots), 25)

    def test_outgoing_only_crowds_never_merge(self):
        slots = self.slots("o" * 40, 60)
        self.assertFalse(any(s["merged"] for s in slots))
        self.assertEqual(len(slots), 40)

    def test_slot_order_follows_item_order_so_arrows_do_not_cross(self):
        for items in ("ioioio", "oiiiioo", "i" * 25 + "oo", "o" + "io" * 15, "oo" + "i" * 22 + "o" * 3 + "i"):
            for w in (60, 270):
                slots = self.slots(items, w)
                firsts = [s["at"][0] for s in slots]
                xs = [s["x"] for s in slots]
                self.assertEqual(firsts, sorted(firsts), (items, w))
                self.assertTrue(all(b > a for a, b in zip(xs, xs[1:])), (items, w, xs))
                every = sorted(i for s in slots for i in s["at"])
                self.assertEqual(every, list(range(len(items))), (items, w))

    def test_a_narrow_box_merges_sooner_than_a_wide_one(self):
        items = "i" * 6
        narrow, wide = self.run_js([[items, 60], [items, 270]])
        self.assertEqual(len(wide), 6)
        self.assertFalse(any(s["merged"] for s in wide))
        self.assertEqual(len(narrow), 1)
        self.assertTrue(narrow[0]["merged"])

    def test_a_narrow_box_fits_fewer_slots_than_a_wide_one(self):
        items = "io" * 7
        narrow, wide = self.run_js([[items, 60], [items, 270]])
        self.assertEqual(len(wide), 14)
        self.assertLess(len(narrow), len(wide))

    def test_the_page_check_for_arrowhead_spacing_is_still_there(self):
        with open(os.path.join(self.ASSETS, "page-checks.js")) as fh:
            checks = fh.read()
        self.assertIn("arrowheads on one box are at least a head width and a gap apart", checks)

    def test_the_page_css_clips_horizontal_overflow_on_the_html_rule(self):
        with open(os.path.join(self.ASSETS, "page.css")) as fh:
            css = fh.read()
        html_rule = re.search(r"^html\{([^}]*)\}", css, re.M)
        self.assertIsNotNone(html_rule)
        self.assertIn("overflow-x:clip", html_rule.group(1))

    def test_the_drawer_check_asks_for_previous_or_next_only_when_there_is_another_box(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        with open(os.path.join(self.ASSETS, "page-checks.js")) as fh:
            expression = re.search(r"check\('the drawer has a summary, looks, chips, and previous or next', (.*)\);$", fh.read(), re.M).group(1)
        # A drawer that has everything but previous and next, on a page of one box and of two
        js = ("const drawer = {querySelector: s => s === '.sum' ? {} : null, querySelectorAll: () => [1]}, linked = true;"
              f"process.stdout.write(JSON.stringify([['a'], ['a', 'b']].map(ids => {expression})));")
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [True, False])

    def test_the_page_check_for_phone_width_is_still_there(self):
        with open(os.path.join(self.ASSETS, "page-checks.js")) as fh:
            checks = fh.read()
        self.assertIn(r"the page is laid out at the phone\'s width", checks)


def changed_file(path, lines=0, kind="code", status="A", marks=None):
    return dict(path=path, kind=kind, status=status, lines=lines, marks=marks or dict(new=True, added=[], removed=[]))


def facts_of(bands, extra=()):
    """Facts with one band per argument, each a list of (path, changed lines) of added files."""
    files = [changed_file(p, n) for band in bands for p, n in band] + list(extra)
    return dict(files=files, bands=[dict(id=f"b{i}", paths=[p for p, _ in band]) for i, band in enumerate(bands, 1)])


def no_mentions(**named):
    return dict(files=[dict(path=p, mentions=m) for p, m in named.items()])


class DispatchPlan(unittest.TestCase):
    def readers(self, plan):
        return [e for e in plan["entries"] if e["role"] == "reader"]

    def roles(self, plan):
        return [e["role"] for e in plan["entries"]]

    def test_bands_stay_whole_in_at_most_three_balanced_code_groups_and_one_short_group_in_band_order(self):
        f = facts_of([[("a", 100)], [("s1", 39), ("s2", 10)], [("b", 60)], [("c", 50), ("c2", 5)], [("d", 45)], [("e", 40)], [("s3", 1)]])
        got = self.readers(dispatch.compute(f, no_mentions()))
        self.assertEqual([e["bands"] for e in got], [["b1"], ["b3", "b6"], ["b4", "b5"], ["b2", "b7"]])
        self.assertEqual([e["changed_lines"] for e in got], [100, 100, 100, 50])
        self.assertEqual([e["id"] for e in got], ["reader-1", "reader-2", "reader-3", "reader-4"])
        self.assertEqual(got[2]["files"], ["c", "c2", "d"])

    def test_no_group_is_empty(self):
        for bands, expected in (([[("a", 100)]], [["b1"]]), ([[("a", 1)]], [["b1"]]), ([[("a", 50)], [("b", 50)]], [["b1"], ["b2"]]), ([], [])):
            got = self.readers(dispatch.compute(facts_of(bands), no_mentions()))
            self.assertEqual([e["bands"] for e in got], expected, bands)

    def test_each_entry_takes_model_effort_and_brief_from_the_table(self):
        f = facts_of([[("a", 40)], [("s", 39)]])
        plan = dispatch.compute(f, no_mentions(a=["doc/x.md"]))
        got = {e["id"]: (e["model"], e["effort"], e["brief"]) for e in plan["entries"]}
        want = {i: (m, e, os.path.join(dispatch.REFERENCES, b)) for i, (m, e, b) in
                {i: dispatch.TABLE[rule] for i, rule in (("reader-1", "reader"), ("reader-2", "short_reader"), ("docs", "docs"),
                                                         ("stories", "stories"), ("verifier", "verifier"))}.items()}
        self.assertEqual(got, want)
        for _, _, brief in got.values():
            self.assertTrue(os.path.isfile(brief), brief)

    def test_mode_is_main_below_eight_changed_files_that_are_neither_tests_nor_deleted(self):
        extra = [changed_file("T", 90, kind="test"), changed_file("gone", status="D")]
        for n, mode in ((7, "main"), (8, "subagents")):
            f = facts_of([[(f"f{i}", 5) for i in range(n)]], extra)
            self.assertEqual(dispatch.compute(f, no_mentions())["mode"], mode, n)

    def test_changed_lines_count_added_ranges_removed_lines_and_all_of_a_new_file(self):
        edited = changed_file("a", status="M", lines=900, marks=dict(new=False, added=[[3, 5], [9, 9]], removed=[[12, 7], [20, 1]]))
        self.assertEqual(dispatch.changed_lines(edited), 12)
        self.assertEqual(dispatch.changed_lines(changed_file("b", lines=31)), 31)

    def test_facts_give_added_non_test_files_their_line_count(self):
        f = compute("hexagonal-kotlin")
        src = DirSource(os.path.join(FIXTURES, "hexagonal-kotlin"))
        for x in f["files"]:
            self.assertEqual(x.get("lines"), None if x["kind"] == "test" else len(src.lines(x["path"])), x["path"])

    def test_docs_entry_holds_changed_docs_and_config_and_the_docs_the_files_name(self):
        f = facts_of([[("a", 5)]], [changed_file("README.md", 3, kind="doc"), changed_file("app.yml", 2, kind="config")])
        plan = dispatch.compute(f, no_mentions(a=["doc/adr/1-x.md", "README.md"]))
        docs = next(e for e in plan["entries"] if e["role"] == "docs")
        self.assertEqual(docs["files"], ["README.md", "app.yml", "doc/adr/1-x.md"])
        self.assertEqual(docs["mentions"], ["README.md", "doc/adr/1-x.md"])
        self.assertEqual(self.readers(plan)[0]["mentions"], ["README.md", "doc/adr/1-x.md"])
        self.assertEqual(self.roles(dispatch.compute(facts_of([[("a", 5)]]), no_mentions())), ["reader", "stories", "verifier"])

    def test_every_reader_gets_the_docs_the_change_adds_on_a_rerun_too(self):
        extra = [changed_file("doc/adr/2-new.md", 3, kind="doc"), changed_file("OLD.md", status="M", kind="doc"),
                 changed_file("new.yml", 2, kind="config")]
        f = facts_of([[("a", 50)], [("b", 50)]], extra)
        named = no_mentions(a=["doc/x.md", "doc/adr/2-new.md"])
        got = self.readers(dispatch.compute(f, named))
        self.assertEqual([e["mentions"] for e in got], [["doc/adr/2-new.md", "doc/x.md"], ["doc/adr/2-new.md"]])
        rerun = self.readers(dispatch.compute(f, named, again=({"b"}, [])))
        self.assertEqual([(e["files"], e["mentions"]) for e in rerun], [(["b"], ["doc/adr/2-new.md"])])

    def plan_with_tests(self, found):
        f = dict(facts_of([[("a", 5)]]), tests=dict(candidates=1, files=[], endpoints=[], transactional=[{"path": "a"}], untested=[]))
        with mock.patch.object(deps, "find", return_value=found) as find:
            plan = dispatch.compute(f, no_mentions())
        self.assertEqual(find.call_args_list, [mock.call("oversight/tests-rules.md")])
        return next(e for e in plan["entries"] if e["role"] == "tests")

    def test_the_tests_entry_carries_the_rules_file_it_resolves_to(self):
        self.assertEqual(self.plan_with_tests("/skills/oversight/tests-rules.md")["rules"], "/skills/oversight/tests-rules.md")

    def test_the_tests_entry_has_no_rules_when_no_file_is_found(self):
        self.assertIsNone(self.plan_with_tests(None)["rules"])

    def test_the_other_entries_carry_no_rules(self):
        with mock.patch.object(deps, "find", return_value="/x"):
            plan = dispatch.compute(facts_of([[("a", 5)]]), no_mentions())
        self.assertTrue(all("rules" not in e for e in plan["entries"]))

    def test_stories_entry_is_left_out_when_stories_are_skipped(self):
        plan = dispatch.compute(facts_of([[("a", 5)]]), no_mentions(), stories_skipped=True)
        self.assertEqual(self.roles(plan), ["reader", "verifier"])

    def test_a_rerun_reads_only_the_named_files_and_redraws_only_a_named_story(self):
        f = facts_of([[("a", 50), ("b", 50)], [("c", 50)]])
        plan = dispatch.compute(f, no_mentions(c=["doc/x.md"]), again=({"b"}, []))
        self.assertEqual(self.roles(plan), ["reader", "verifier"])
        self.assertEqual((plan["entries"][0]["files"], plan["entries"][0]["bands"]), (["b"], ["b1"]))
        self.assertEqual(self.roles(dispatch.compute(f, no_mentions(), again=(set(), [0]), stories_skipped=True)), ["stories", "verifier"])


class Escalation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = tmp.name
        f = facts_of([[("a", 50)], [("b", 50)]])
        dispatch.write(self.out, "facts.json", f)
        dispatch.write(self.out, "sources.json", no_mentions(a=["doc/x.md"]))

    def dispatch_round(self):
        return dispatch.save(self.out, lambda facts: None)

    def note(self, entry_id, *files):
        dispatch.write(os.path.join(self.out, "notes"), entry_id + ".json", list(files))

    def test_only_a_reader_with_an_unwritten_reason_on_an_important_file_runs_again(self):
        self.dispatch_round()
        dispatch.write(self.out, "content.json", dict(nodes=[dict(path="a", important=True), dict(path="b")]))
        self.note("reader-1", dict(path="a", unwritten=["why a retry"]))
        self.note("reader-2", dict(path="b", unwritten=["why a cache"]))
        self.note("docs", dict(path="a", unwritten=["why"]))
        got = dispatch.escalate(self.out)
        self.assertEqual([(e["id"], e["model"], e["effort"]) for e in got["entries"]], [("reader-1", *dispatch.TABLE["escalated"][:2])])
        self.assertEqual(got["entries"][0]["files"], ["a"])
        self.assertEqual(dispatch.escalate(self.out)["entries"], [])

    def test_an_important_file_with_nothing_unwritten_or_no_notes_escalates_nothing(self):
        self.dispatch_round()
        dispatch.write(self.out, "content.json", dict(nodes=[dict(path="a", important=True), dict(path="b", important=True)]))
        self.note("reader-1", dict(path="a", unwritten=[]))
        self.assertEqual(dispatch.escalate(self.out)["entries"], [])

    def test_file_level_unwritten_retries_a_reader_with_resolved_claims(self):
        self.dispatch_round()
        dispatch.write(self.out, "content.json", dict(nodes=[
            dict(path="a", important=True, why=dict(no_choice="Describes the file."),
                 looks=[dict(why=dict(no_choice="Describes the code."))]),
        ]))
        self.note("reader-1", dict(path="a", unwritten=["why a retry"]))
        self.assertEqual([e["id"] for e in dispatch.escalate(self.out)["entries"]], ["reader-1"])

    def test_an_escalation_with_nothing_to_run_does_not_use_up_the_round(self):
        self.dispatch_round()
        self.note("reader-1", dict(path="a", unwritten=["why"]))
        dispatch.write(self.out, "content.json", dict(nodes=[dict(path="a")]))
        self.assertEqual(dispatch.escalate(self.out)["entries"], [])
        self.assertFalse(os.path.exists(os.path.join(self.out, "escalate.json")))
        dispatch.write(self.out, "content.json", dict(nodes=[dict(path="a", important=True)]))
        self.assertEqual([e["id"] for e in dispatch.escalate(self.out)["entries"]], ["reader-1"])

    def test_a_broken_notes_file_is_passed_over_when_escalating(self):
        self.dispatch_round()
        dispatch.write(self.out, "content.json", dict(nodes=[dict(path="a", important=True), dict(path="b", important=True)]))
        with open(os.path.join(self.out, "notes", "reader-1.json"), "w") as fh:
            fh.write("[")
        self.note("reader-2", dict(path="b", unwritten=["why"]))
        self.assertEqual([e["id"] for e in dispatch.escalate(self.out)["entries"]], ["reader-2"])

    def test_a_new_dispatch_empties_the_notes_and_allows_escalating_again(self):
        self.dispatch_round()
        dispatch.write(self.out, "content.json", dict(nodes=[dict(path="a", important=True)]))
        self.note("reader-1", dict(path="a", unwritten=["why"]))
        dispatch.escalate(self.out)
        os.remove(os.path.join(self.out, "content.json"))
        self.dispatch_round()
        self.assertEqual(os.listdir(os.path.join(self.out, "notes")), [])
        self.assertFalse(os.path.exists(os.path.join(self.out, "escalate.json")))
        dispatch.write(self.out, "content.json", dict(nodes=[dict(path="a", important=True)]))
        self.note("reader-1", dict(path="a", unwritten=["why"]))
        self.assertEqual(len(dispatch.escalate(self.out)["entries"]), 1)


SERVICE = "src/main/java/com/acme/shop/service/OrderService.java"
SERVICE_QUOTE = "Reads the order before anything changes, so a missing id fails with nothing to undo."


class MergeNotes(unittest.TestCase):
    ADR = "doc/adr/0001-read-first.md"

    def setUp(self):
        self.src = DirSource(os.path.join(FIXTURES, "layered-java"))
        real_lines, real_exists = self.src.lines, self.src.exists
        self.src.lines = lambda p: ["The order is read before it is cancelled."] if p == self.ADR else real_lines(p)
        self.src.exists = lambda p: p == self.ADR or real_exists(p)
        self.facts = facts.compute(DirSource(os.path.join(FIXTURES, "layered-java")))
        self.skeleton = facts.skeleton(self.facts)
        self.paths = [n["path"] for n in self.skeleton["nodes"]]

    def merge(self, notes, content=None):
        return merge.merge(content or copy.deepcopy(self.skeleton), self.skeleton, notes, self.src, None, self.facts["repo_url"])

    def node(self, content, path=SERVICE):
        return next(n for n in content["nodes"] if n["path"] == path)

    def candidate(self, source="kdoc", quote=SERVICE_QUOTE, path=SERVICE, claim="summary", node=SERVICE, **more):
        return dict(node=node, source=source, path=path, quote=quote, **{"for": claim}, **more)

    def file(self, path=SERVICE, **more):
        return dict(dict(path=path, summary="Cancels.", why=dict(no_choice="describes")), **more)

    def summary_why(self, *candidates, **file):
        out, report = self.merge({"reader-1": [self.file(why_candidates=list(candidates), **file)]})
        return self.node(out)["why"], report

    def test_the_best_source_in_the_order_wins(self):
        self.assertEqual(ct.SOURCE_ORDER, ("adr", "doc", "rule", "kdoc", "comment", "pr-body", "commit"))
        ranked = sorted(reversed(ct.SOURCE_ORDER), key=lambda k: merge.rank(dict(source=k, linked=True)))
        self.assertEqual(tuple(ranked), ct.SOURCE_ORDER)
        why, _ = self.summary_why(self.candidate("comment"), self.candidate("kdoc"))
        self.assertEqual(why["source"], "kdoc")

    def test_an_unlinked_adr_or_doc_ranks_after_a_code_comment(self):
        quote = "read before it is cancelled"
        for kind in ("adr", "doc"):
            adr = self.candidate(kind, quote, self.ADR)
            self.assertEqual(self.summary_why(adr, self.candidate("comment"))[0]["source"], "comment", kind)
            self.assertEqual(self.summary_why(adr)[0]["source"], kind)
            self.assertEqual(self.summary_why(dict(adr, linked=True), self.candidate("kdoc"))[0]["source"], kind)

    def test_a_linked_adr_from_the_docs_reader_beats_the_band_readers_kdoc_and_the_band_reader_keeps_its_prose(self):
        adr = self.candidate("adr", "read before it is cancelled", self.ADR, linked=True)
        out, _ = self.merge({"docs": [self.file(summary="From the docs reader.", why_candidates=[adr])],
                             "reader-1": [self.file(summary="From the band reader.", why_candidates=[self.candidate()])]})
        node = self.node(out)
        self.assertEqual((node["summary"], node["why"]["source"]), ("From the band reader.", "adr"))
        self.assertNotIn("linked", node["why"])
        self.assertNotIn("node", node["why"])

    def test_only_candidates_of_the_same_node_and_claim_compete(self):
        other = self.paths[0] if self.paths[0] != SERVICE else self.paths[1]
        elsewhere = self.candidate("adr", "read before it is cancelled", self.ADR, node=other, linked=True)
        for_look = self.candidate("rule", claim="l1")
        looks = [dict(id="l1", title="First", text="t", code=dict(whole=True)),
                 dict(id="l2", title="Second", text="t", why=dict(no_choice="describes"), code=dict(whole=True))]
        out, _ = self.merge({"docs": [self.file(other, why_candidates=[])],
                             "reader-1": [self.file(looks=looks, why_candidates=[elsewhere, for_look, self.candidate("comment")])]})
        node = self.node(out)
        self.assertEqual(node["why"]["source"], "comment")
        self.assertEqual([l["why"].get("source") for l in node["looks"]], ["rule", None])
        self.assertEqual(node["looks"][1]["why"], dict(no_choice="describes"))
        self.assertEqual([sorted(l) for l in node["looks"]], [["code", "text", "title", "why"]] * 2)

    def test_a_candidate_whose_quote_does_not_hold_is_passed_over(self):
        why, report = self.summary_why(self.candidate("kdoc", "Never written."), self.candidate("comment"))
        self.assertEqual(why["source"], "comment")
        self.assertEqual(len(report["rejected"]), 1)
        self.assertIn("does not contain the quote", report["rejected"][0])

    def test_a_quote_copied_with_its_comment_marks_is_accepted_without_them(self):
        for marked in (f"// {SERVICE_QUOTE}", f" * {SERVICE_QUOTE}", "// Reads the order before anything changes,\n// so a missing id fails with nothing to undo."):
            why, report = self.summary_why(self.candidate(quote=marked))
            self.assertEqual((why.get("source"), why.get("quote"), report["rejected"]), ("kdoc", SERVICE_QUOTE, []), marked)

    def test_a_quote_that_holds_as_written_is_not_respelled(self):
        spaced = SERVICE_QUOTE.replace(" ", "  ", 1)
        self.assertEqual(self.summary_why(self.candidate(quote=spaced))[0]["quote"], spaced)

    def test_a_marked_quote_that_is_wrong_either_way_is_rejected_once_with_the_error_for_it_as_written(self):
        why, report = self.summary_why(self.candidate(quote="// Never written."))
        self.assertEqual(why, dict(unwritten=True))
        self.assertEqual(len(report["rejected"]), 1)
        self.assertIn("'// Never written.'", report["rejected"][0])

    def merged_code(self, code):
        look = dict(title="T", text="t", why=dict(no_choice="describes"), code=code)
        return self.node(self.merge({"reader-1": [self.file(looks=[look])]})[0])["looks"][0]["code"]

    def test_a_selector_holding_the_line_itself_is_escaped(self):
        line = "public Order cancelOrder(String id)"
        self.assertTrue(any(line in l for l in self.src.lines(SERVICE)), "the fixture still holds the line")
        for key in ("block", "around"):
            self.assertEqual(self.merged_code({key: line}), {key: re.escape(line)}, key)

    def test_an_escaped_selector_looks_in_the_codes_own_path_and_escapes_to_with_it(self):
        other, real_lines = "Other.java", self.src.lines
        self.src.lines = lambda p: ["void a(int x) {", "    b(x);", "}"] if p == other else real_lines(p)
        got = self.merged_code(dict(path=other, block="void a(int x)", to="b(x)"))
        self.assertEqual(got, dict(path=other, block=re.escape("void a(int x)"), to=re.escape("b(x)")))

    def test_a_selector_that_resolves_as_written_or_not_at_all_is_left_alone(self):
        for code in (dict(block=r"public Order cancelOrder\("), dict(around="cancel.rder"), dict(block="no(such line"),
                     dict(around="nowhere(at all)"), dict(whole=True)):
            self.assertEqual(self.merged_code(dict(code)), code)

    def test_candidates_that_all_fail_give_unwritten_and_not_the_readers_no_choice(self):
        why, report = self.summary_why(self.candidate("kdoc", "Never written."))
        self.assertEqual(why, dict(unwritten=True))
        self.assertEqual(len(report["rejected"]), 1)
        why, _ = self.summary_why(self.candidate("kdoc", "Never written."), why=dict(unwritten=True, about="the order"))
        self.assertEqual(why, dict(unwritten=True, about="the order"))

    def test_with_no_candidate_the_readers_own_form_stays(self):
        for own in (dict(no_choice="describes"), dict(unwritten=True, about="the retry")):
            self.assertEqual(self.summary_why(why=own)[0], own)
        self.assertEqual(self.summary_why(why=None)[0], dict(unwritten=True))

    def test_a_skipped_file_moves_to_skipped_and_out_of_reading(self):
        skeleton_id = self.node(self.skeleton)["id"]
        content = copy.deepcopy(self.skeleton)
        content["read_first"] = [skeleton_id]
        out, report = self.merge({"reader-1": [dict(path=SERVICE, skip="generated")]}, content)
        self.assertNotIn(SERVICE, [n["path"] for n in out["nodes"]])
        self.assertEqual(out["skipped"], [dict(path=SERVICE, reason="generated")])
        self.assertNotIn(skeleton_id, out["reading"] + out["read_first"])
        self.assertEqual(report["skipped"], [SERVICE])
        again, _ = self.merge({"reader-1": [self.file()]}, out)
        self.assertEqual(again["skipped"], [])
        self.assertIn(skeleton_id, again["reading"])

    def test_the_main_sessions_fields_survive_a_second_merge(self):
        notes = {"reader-1": [self.file(p) for p in self.paths]}
        first, _ = self.merge(notes)
        self.node(first)["important"] = True
        first["title"] = "Cancelling"
        first["executive_summary"] = dict(heading="H", paragraphs=["a", "b"])
        first["reading"] = list(reversed(first["reading"]))
        second, _ = self.merge(notes, first)
        self.assertTrue(self.node(second)["important"])
        for key in ("title", "executive_summary", "reading"):
            self.assertEqual(second[key], first[key], key)

    def test_the_report_names_missing_files_and_what_the_readers_flagged(self):
        _, report = self.merge({"docs": [self.file(read_first=True, decision="Read first.", unwritten=["the retry"])]})
        self.assertEqual(report["missing"], self.paths, "a file described without looks still owes them")
        looks = [dict(title="T", text="t", code=dict(whole=True))]
        done = self.merge({"reader-1": [self.file(looks=looks)]})[1]
        self.assertEqual(done["missing"], [p for p in self.paths if p != SERVICE])
        self.assertEqual(report["read_first"], [SERVICE])
        self.assertEqual(report["decisions"], [f"{SERVICE}: Read first."])
        self.assertEqual(report["unwritten"], [f"{SERVICE}: the retry"])

    def test_notes_whose_looks_or_candidates_are_not_lists_of_objects_are_broken(self):
        bad = [{key: value} for key in ("looks", "why_candidates") for value in ("text", {"a": 1}, ["text"], [{}, None])]
        with tempfile.TemporaryDirectory() as d:
            for i, fields in enumerate(bad):
                dispatch.write(d, f"bad{i}.json", [dict(path="x", **fields)])
            dispatch.write(d, "good.json", [dict(path="x", looks=[], why_candidates=[{}]), dict(path="y")])
            notes, broken = merge.read_notes(d)
        self.assertEqual(list(notes), ["good"])
        self.assertEqual(sorted(os.path.basename(b.split(": ")[0]) for b in broken), [f"bad{i}.json" for i in range(len(bad))])

    def test_broken_notes_are_reported_and_the_others_still_read(self):
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("a.json", "{not json"), ("b.json", '{"path": "x"}'), ("c.json", '[{"summary": "s"}]'), ("d.json", '[{"path": "x"}]')):
                with open(os.path.join(d, name), "w") as fh:
                    fh.write(text)
            notes, broken = merge.read_notes(d)
        self.assertEqual(list(notes), ["d"])
        self.assertEqual([os.path.basename(b.split(": ")[0]) for b in broken], ["a.json", "b.json", "c.json"])


class DispatchAndMergeCommands(unittest.TestCase):
    """facts, dispatch, merge and a rerun through the command line, against a real git repository."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.out = os.path.join(tmp.name, "repo"), os.path.join(tmp.name, "out")
        shutil.copytree(os.path.join(FIXTURES, "layered-java"), self.repo)
        os.remove(os.path.join(self.repo, "content.json"))
        self.git("init", "-q", ".")
        self.git("commit", "-q", "--allow-empty", "-m", "Start")
        self.base = self.git("rev-parse", "HEAD")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Add the shop")

    def git(self, *a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def cli(self, *args, code=0):
        r = subprocess.run([sys.executable, os.path.join(HERE, "pr_focus.py"), *args, "--out", self.out], capture_output=True, text=True)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def facts(self):
        self.cli("facts", "--head", "HEAD", "--base", self.base, "--repo", self.repo, "--repo-url", "https://example.invalid/acme/shop")

    def read(self, name):
        return dispatch.load(self.out, name)

    def write_notes(self, entry_id, files):
        dispatch.write(os.path.join(self.out, "notes"), entry_id + ".json", files)

    def notes_for(self, path):
        why = dict(no_choice="It describes the class.")
        return dict(path=path, summary="Does one thing.", why=why,
                    looks=[dict(id="l1", title="The class", text="What it holds.", code=dict(whole=True), why=why)])

    def add_order(self, directory):
        path = f"{directory}/Order.java"
        os.makedirs(os.path.join(self.repo, directory), exist_ok=True)
        with open(os.path.join(self.repo, path), "w") as fh:
            fh.write("class Order {}\n")
        self.git("add", path)
        return path

    def add_test_naming_every_class(self):
        path = "src/test/java/com/acme/shop/ShopTest.java"
        os.makedirs(os.path.dirname(os.path.join(self.repo, path)), exist_ok=True)
        with open(os.path.join(self.repo, path), "w") as fh:
            fh.write("class ShopTest { OrderService service; OrderController controller; OrderRepository repository; Order order; }\n")
        self.git("add", path)
        self.git("commit", "-qm", "Add a test that names every class")

    def merge_readers(self, skipped=()):
        plan = json.loads(self.cli("dispatch"))
        for e in plan["entries"]:
            if e["role"] == "reader":
                self.write_notes(e["id"], [dict(path=p, skip="generated") if p in skipped else self.notes_for(p)
                                           for p in e["files"]])
        self.cli("merge")

    def finish_content(self, important_path):
        content = self.read("content.json")
        content.update(title="Orders", executive_summary=dict(heading="H", paragraphs=["a", "b"]), skim=dict(items=["x"]),
                       stories_skipped="none")
        content["architecture"]["source"] = dict(unwritten=True)
        node = next(n for n in content["nodes"] if n["path"] == important_path)
        node["important"] = True
        content["read_first"] = [node["id"]]
        content["reading"].remove(node["id"])
        content["reading"].insert(0, node["id"])
        dispatch.write(self.out, "content.json", content)
        return node["id"]

    def test_refresh_reserves_the_id_of_a_retained_box(self):
        old = self.add_order("z")
        self.git("commit", "-qm", "Add the first order")
        self.facts()
        self.merge_readers()
        old_id = self.finish_content(old)

        new = self.add_order("a")
        self.git("commit", "-qm", "Add the second order")
        self.facts()
        self.merge_readers()

        self.assertIn("0 errors", self.cli("validate"))
        content = self.read("content.json")
        by_path = {n["path"]: n["id"] for n in content["nodes"]}
        self.assertEqual(by_path[old], old_id)
        self.assertNotEqual(by_path[new], old_id)
        self.assertEqual(content["read_first"], [old_id])

    def test_refresh_removes_boxes_and_skips_for_files_no_longer_in_the_diff(self):
        removed = self.add_order("z")
        skipped = self.add_order("y")
        self.git("commit", "-qm", "Add two orders")
        self.facts()
        self.merge_readers(skipped=[skipped])
        old_id = self.finish_content(removed)
        content = self.read("content.json")
        next(n for n in content["nodes"] if n["path"] == SERVICE)["important"] = True
        dispatch.write(self.out, "content.json", content)

        self.git("rm", removed, skipped)
        self.git("commit", "-qm", "Remove the two orders")
        self.facts()
        self.merge_readers()

        self.assertIn("0 errors", self.cli("validate"))
        content = self.read("content.json")
        self.assertNotIn(old_id, content["reading"] + content["read_first"])
        self.assertEqual(content["skipped"], [])

    def test_refresh_rejects_prose_links_to_a_removed_box(self):
        old = self.add_order("old")
        self.git("commit", "-qm", "Add the old order")
        self.facts()
        self.merge_readers()
        self.finish_content(SERVICE)
        content = self.read("content.json")
        old_id = next(n["id"] for n in content["nodes"] if n["path"] == old)
        content["executive_summary"]["paragraphs"][0] = f"See [[{old_id}|the old order model]]."
        dispatch.write(self.out, "content.json", content)
        self.assertIn("0 errors", self.cli("validate"))

        self.git("rm", old)
        new = self.add_order("new")
        self.git("commit", "-qm", "Replace the order")
        self.facts()
        self.merge_readers()

        content = self.read("content.json")
        self.assertNotEqual(next(n["id"] for n in content["nodes"] if n["path"] == new), old_id)
        self.assertIn(f"[[{old_id}]] is not a node", self.cli("validate", code=1))

    def test_escalation_retries_a_reason_whose_only_quote_merge_rejected(self):
        self.facts()
        plan = json.loads(self.cli("dispatch"))
        reader = next(e for e in plan["entries"] if e["role"] == "reader" and SERVICE in e["files"])
        note = self.notes_for(SERVICE)
        for claim in ("summary", "l1"):
            with self.subTest(claim=claim):
                note["why_candidates"] = [dict(node=SERVICE, source="kdoc", path=SERVICE, quote="Never written.",
                                               **{"for": claim})]
                note["unwritten"] = []
                self.write_notes(reader["id"], [note])
                self.assertIn("quote not found", self.cli("merge"))
                self.finish_content(SERVICE)
                node = next(n for n in self.read("content.json")["nodes"] if n["path"] == SERVICE)
                self.assertEqual((node if claim == "summary" else node["looks"][0])["why"], dict(unwritten=True))
                retry = json.loads(self.cli("dispatch", "--escalate"))
                self.assertEqual([e["id"] for e in retry["entries"]], [reader["id"]])
                os.remove(os.path.join(self.out, "escalate.json"))

    def test_merged_notes_validate_and_a_rerun_dispatches_only_the_changed_file_and_its_story(self):
        self.add_test_naming_every_class()
        self.facts()
        plan = json.loads(self.cli("dispatch"))
        self.assertEqual((plan, plan["mode"]), (self.read("dispatch.json"), "main"))
        readers = [e for e in plan["entries"] if e["role"] == "reader"]
        for e in readers:
            self.write_notes(e["id"], [self.notes_for(p) for p in e["files"]])
        self.assertIn("merged 4 files, 0 skipped", self.cli("merge"))
        content = self.read("content.json")
        self.assertNotIn("TODO", json.dumps(content["nodes"]))

        content.update(title="Cancelling", executive_summary=dict(heading="H", paragraphs=["a", "b"]), skim=dict(items=["x"]),
                       stories_skipped="none")
        content["architecture"]["source"] = dict(unwritten=True)
        next(n for n in content["nodes"] if n["path"] == SERVICE)["important"] = True
        dispatch.write(self.out, "content.json", content)
        self.assertIn("0 errors", self.cli("validate"))
        self.assertEqual(json.loads(self.cli("dispatch", "--escalate"))["entries"], [])

        content["stories"] = [dict(where=[dict(step=1, text="`OrderService.cancelOrder` cancels")])]
        dispatch.write(self.out, "content.json", content)
        with open(os.path.join(self.repo, SERVICE), "a") as fh:
            fh.write("// later\n")
        self.git("commit", "-q", "-am", "Touch the service")
        self.facts()
        plan = json.loads(self.cli("dispatch"))
        self.assertEqual([e["role"] for e in plan["entries"]], ["reader", "stories", "verifier"])
        self.assertEqual(plan["entries"][0]["files"], [SERVICE])

    def a_notes_entry(self, **over):
        return dict(dict(id="t1", path=SERVICE, title="Mocked rollback", text="Five mocks hide the rollback."), **over)

    def test_the_valid_entries_of_tests_json_land_in_the_content_and_a_malformed_one_is_reported(self):
        self.facts()
        self.cli("dispatch")
        self.write_notes("tests", [self.a_notes_entry(), self.a_notes_entry(id="t2", text="")])
        out = self.cli("merge", code=1)
        self.assertEqual([t["id"] for t in self.read("content.json")["tests"]], ["t1"])
        self.assertIn("tests.json: entry 1 is malformed", out)

    def test_a_merge_without_tests_json_keeps_the_tests_an_earlier_merge_wrote(self):
        self.facts()
        self.cli("dispatch")
        self.write_notes("tests", [self.a_notes_entry()])
        self.cli("merge")
        os.remove(os.path.join(self.out, "notes", "tests.json"))
        self.cli("merge")
        self.assertEqual([t["id"] for t in self.read("content.json")["tests"]], ["t1"])

    def test_merge_exits_nonzero_and_names_a_broken_notes_file(self):
        self.facts()
        self.cli("dispatch")
        with open(os.path.join(self.out, "notes", "reader-1.json"), "w") as fh:
            fh.write("[")
        out = self.cli("merge", code=1)
        self.assertIn("notes not read:", out)
        self.assertIn("reader-1.json", out)
        self.assertIn("still TODO:", out)


class MentionsOfAChangedDoc(unittest.TestCase):
    def test_an_existing_doc_or_config_names_only_what_its_changed_lines_name_and_a_new_one_all_it_names(self):
        with tempfile.TemporaryDirectory() as repo:
            def git(*a):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, check=True,
                                      capture_output=True, text=True).stdout.strip()

            def put(path, *lines):
                os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
                with open(os.path.join(repo, path), "w") as fh:
                    fh.write("".join(l + "\n" for l in lines))

            git("init", "-q", ".")
            for n in (1, 2):
                put(f"doc/adr/000{n}-x.md", f"# Decision {n}")
            put("CHANGELOG.md", "See ADR 1.")
            put("app.yml", "# ADR 1")
            put("OLD.md", "See ADR 1.", "b", "c")
            git("add", "-A")
            git("commit", "-q", "-m", "Start")
            base = git("rev-parse", "HEAD")
            put("CHANGELOG.md", "See ADR 1.", "See ADR 2.")
            put("app.yml", "# ADR 1", "a: 1")
            put("NEW.md", "See ADR 1.")
            git("mv", "OLD.md", "MOVED.md")
            git("add", "-A")
            git("commit", "-q", "-m", "Change")
            src = source.GitSource("HEAD", base, remote_url="https://example.invalid/a/b", cwd=repo)
            got = {f["path"]: f.get("mentions") for f in sources.compute(src, facts.compute(src))["files"]}
        self.assertEqual(got, {"CHANGELOG.md": ["doc/adr/0002-x.md"], "NEW.md": ["doc/adr/0001-x.md"], "app.yml": None,
                               "MOVED.md": None})


class NoSecondPlaceForModelsOrSourceOrder(unittest.TestCase):
    """dispatch.py alone names models and efforts, and why-rule.md lists the sources in the order merge.py ranks them."""

    ROOT = os.path.dirname(HERE)

    def documents(self):
        refs = os.path.join(self.ROOT, "references")
        return [os.path.join(self.ROOT, "SKILL.md")] + sorted(os.path.join(refs, f) for f in os.listdir(refs) if f.endswith(".md"))

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_no_skill_document_names_a_model_or_assigns_an_effort(self):
        model = r"\b(sonnet|haiku|opus|fable)\b"
        level = r"[`'\"]?(low|medium|high|xhigh|max)\b"
        effort = rf"\beffort\b[`'\"]?\s*(?:[:=]|of|is)?\s*{level}|\b(low|medium|high|xhigh|max)[- ]effort\b"
        found = [(os.path.basename(p), m.group(0)) for p in self.documents()
                 for m in re.finditer(f"{model}|{effort}", self.read(p), re.I)]
        self.assertEqual(found, [])

    def test_why_rule_lists_the_sources_in_the_order_they_are_ranked(self):
        text = self.read(os.path.join(self.ROOT, "references", "why-rule.md"))
        section = text.split("## Choosing the source", 1)[1].split("\n## ", 1)[0]
        listed = " ".join(re.findall(r"^\d+\. (.*)$", section, re.M))
        words = {"adr": r"\bADR\b", "doc": r"\bdoc\b", "rule": r"\brule\b", "kdoc": r"\bKDoc\b", "comment": r"\bcode comment\b",
                 "pr-body": r"\bpull request description\b", "commit": r"\bcommit message\b"}
        at = {kind: re.search(words[kind], listed) for kind in ct.SOURCE_ORDER}
        self.assertEqual([k for k, m in at.items() if m is None], [])
        self.assertEqual(sorted(at, key=lambda k: at[k].start()), list(ct.SOURCE_ORDER))


PYTHON = os.path.join(FIXTURES, "python-package")


def written(case, files):
    """A temporary change that adds these files."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    for path, text in files.items():
        full = os.path.join(tmp.name, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
    return DirSource(tmp.name)


def arrows(src):
    return {(e["a"], e["b"]) for e in facts.compute(src)["edges"]}


def cut(src, path, pattern):
    return excerpts.resolve(src, path, {"block": pattern})["text"].split("\n")


class PythonMap(unittest.TestCase):
    def setUp(self):
        self.facts = compute("python-package")

    def test_an_import_a_loaded_script_and_a_run_script_are_arrows(self):
        self.assertEqual({(e["a"], e["b"]) for e in self.facts["edges"]},
                         {("shop/orders.py", "shop/store.py"),                # plain import
                          ("shop/cli.py", "shop/orders.py"),
                          ("shop/cli.py", "tools/refresh-status.py"),         # spec_from_file_location
                          ("shop/cli.py", "tools/publish-report.py")})        # subprocess

    def test_a_test_file_is_left_out_of_the_map(self):
        mapped = [p for b in self.facts["bands"] for p in b["paths"]]
        self.assertNotIn("shop/orders_test.py", mapped)
        self.assertEqual([f["kind"] for f in self.facts["files"] if f["path"] == "shop/orders_test.py"], ["test"])
        self.assertFalse([e for e in self.facts["edges"] if "orders_test" in e["a"] + e["b"]])

    def test_a_band_is_a_directory(self):
        self.assertEqual(sorted((b["pkg"], tuple(bases(b["paths"]))) for b in self.facts["bands"]),
                         [("shop", ("cli.py", "orders.py", "store.py")),
                          ("tools", ("publish-report.py", "refresh-status.py"))])

    def test_a_readable_change_has_no_note(self):
        self.assertNotIn("notes", self.facts)

    def test_a_loader_with_a_path_the_scan_cannot_read_is_noted_in_the_facts_and_on_the_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "p")
            shutil.copytree(PYTHON, root)
            with open(os.path.join(root, "shop", "plugins.py"), "w") as fh:
                fh.write("import importlib.util\nimport sys\n\nimportlib.util.spec_from_file_location('p', sys.argv[1])\n")
            src = DirSource(root)
            f = facts.compute(src)
            self.assertEqual(len(f["notes"]), 1)
            self.assertIn("shop/plugins.py", f["notes"][0])
            self.assertNotIn("shop/cli.py", f["notes"][0])
            with open(os.path.join(root, "content.json")) as fh:
                content = json.load(fh)
            content["skipped"] = [dict(path="shop/plugins.py", reason="not part of the walkthrough")]
            self.assertIn(ct.esc(f["notes"][0]), build.Page(content, f, src, root).render())

    def test_a_file_with_a_syntax_error_does_not_stop_the_facts_or_the_sources(self):
        src = written(self, {"p/broken.py": "def f(:\n    pass\n", "p/ok.py": "def g():\n    return 1\n"})
        f = facts.compute(src)
        self.assertEqual(bases(p for b in f["bands"] for p in b["paths"]), ["broken.py", "ok.py"])
        got = {e["path"]: e["declarations"] for e in sources.compute(src, f)["files"]}
        self.assertEqual(got["p/broken.py"], [])
        self.assertEqual([d["name"] for d in got["p/ok.py"]], ["g"])
        self.assertEqual(excerpts.resolve(src, "p/broken.py", {"block": "def f"})["end"], 2)


class PythonTestNames(unittest.TestCase):
    def test_each_shared_test_name_marks_a_test(self):
        for name in ("test_orders.py", "orders_test.py", "test-orders.py", "refresh-status-fixtures.py", "conftest.py"):
            for path in (name, f"shop/{name}"):
                self.assertTrue(lang.is_test(path), path)

    def test_names_that_only_resemble_a_test_name_are_main_code(self):
        for path in ("shop/contest.py", "shop/latest.py", "shop/testing.py", "shop/fixtures.py", "shop/my_conftest.py"):
            self.assertFalse(lang.is_test(path), path)


class PythonExcerptsAndSources(unittest.TestCase):
    def setUp(self):
        self.src = DirSource(PYTHON)

    def block(self, pattern):
        ex = excerpts.resolve(self.src, "shop/orders.py", {"block": pattern})
        return ex["text"].split("\n")

    def test_a_block_runs_from_its_comment_to_its_last_statement_past_braces_in_comments_and_dicts(self):
        got = self.block("def cancel_order")
        self.assertTrue(got[0].startswith("# A cancelled order"), got[0])
        self.assertEqual(got[-1], "    return cancelled")

    def test_a_function_returning_a_dict_literal_is_one_block(self):
        got = self.block("def describe")
        self.assertEqual((got[0], len(got)), ("def describe(order):", 2))

    def test_sources_give_a_docstring_as_the_doc_comment_and_a_hash_comment_as_a_comment(self):
        got = sources.compute(self.src, facts.compute(self.src))
        entry = next(e for e in got["files"] if e["path"] == "shop/orders.py")
        cancel = next(d for d in entry["declarations"] if d["name"] == "cancel_order")
        self.assertEqual(cancel["kdoc"]["text"], "Reads the order before anything changes, so a missing id fails with nothing to undo.")
        self.assertEqual(cancel["kdoc"]["line"], 7)
        self.assertEqual(cancel["comments"], [[11, "{ the stored order stays untouched, so a failed save leaves it as it was"]])

    def test_a_hash_inside_a_docstring_is_not_a_comment(self):
        src = written(self, {"p/a.py": 'def f():\n    """Doc.\n\n    Counts # of items\n    """\n    return 1\n'})
        got = sources.compute(src, facts.compute(src))["files"][0]["declarations"][0]
        self.assertNotIn("comments", got)

    def test_a_block_starts_at_a_decorator_that_spans_lines(self):
        src = written(self, {"p/a.py": 'X = 1\n\n@route(\n    "/orders",\n)\ndef f():\n    return 1\n'})
        got = cut(src, "p/a.py", "def f")
        self.assertEqual((got[0], got[-1]), ("@route(", "    return 1"))


class CallerNameAmbiguity(unittest.TestCase):
    def test_a_python_name_does_not_hide_a_jvm_caller(self):
        path = "shop/OrderRepository.java"
        files = {path: "package shop;\nclass OrderRepository {\n    void save() {}\n}\n",
                 "shop/OrderService.kt": "package shop\nclass OrderService {\n    fun place(db: OrderRepository) {\n        db.save()\n    }\n}\n"}
        for extra in ({}, {"shop/orders.py": "def save():\n    pass\n"}):
            with self.subTest(extra=extra.keys()):
                callers = Callers(written(self, {**files, **extra}))
                keys = callers.for_excerpt(path, "save", 3, 3)
                self.assertEqual([(callers.sites[k]["name"], callers.sites[k]["lines"]) for k in keys], [("place", [4])])


class PythonCallers(unittest.TestCase):
    def callers_of(self, src, path, name):
        s, e = lang.syntax(path).block(src.lines(path), excerpts.find(src.lines(path), f"def {name}"))
        calls = Callers(src)
        return [calls.sites[k] for k in calls.for_excerpt(path, name, s, e)]

    def test_a_call_from_another_file_is_found_and_the_test_file_is_not(self):
        got = self.callers_of(DirSource(PYTHON), "shop/orders.py", "cancel_order")
        self.assertEqual([(c["path"], c["name"], c["lines"]) for c in got], [("shop/cli.py", "main", [20])])

    def test_a_function_in_a_file_at_the_repository_root_has_callers(self):
        src = written(self, {"a.py": "def f():\n    return 1\n", "b.py": "import a\n\n\ndef g():\n    return a.f()\n"})
        self.assertEqual([c["path"] for c in self.callers_of(src, "a.py", "f")], ["b.py"])

    def test_a_caller_excerpt_holds_the_call_past_an_unindented_multiline_string(self):
        src = written(self, {"p/a.py": "def f():\n    return 1\n",
                             "p/b.py": 'import a\n\n\ndef g():\n    q = """\nselect 1\n"""\n    a.f()\n    return q\n'})
        got = self.callers_of(src, "p/a.py", "f")[0]
        self.assertIn("a.f()", got["text"])

    def test_a_call_named_only_in_a_docstring_or_multiline_string_is_not_a_caller(self):
        src = written(self, {"p/a.py": "def f():\n    return 1\n",
                             "p/b.py": 'import a\n\n\ndef doc():\n    """Use it like\n    a.f()\n    """\n\n\n'
                                       'def text():\n    return """\na.f()\n"""\n\n\ndef real():\n    return a.f()\n'})
        self.assertEqual([c["name"] for c in self.callers_of(src, "p/a.py", "f")], ["real"])


class PythonScriptPaths(unittest.TestCase):
    def runs(self, argument, *targets):
        """The files p/a.py gets an arrow to when it hands `argument` to subprocess."""
        files = {"p/a.py": f"import os\nimport subprocess\n\nsubprocess.run({argument})\n"}
        files.update({t: "X = 1\n" for t in targets})
        return {b for a, b in arrows(written(self, files)) if a == "p/a.py"}

    def test_a_bare_name_of_a_file_elsewhere_is_no_arrow_unless_it_is_joined_onto_a_directory(self):
        self.assertEqual(self.runs('["x.py"]', "tools/x.py"), set())
        self.assertEqual(self.runs('[os.path.join(UNKNOWN, "x.py")]', "tools/x.py"), {"tools/x.py"})

    def test_the_trailing_literals_of_a_helper_call_or_tuple_match_by_their_joined_path(self):
        for argument in ('f(r, "scripts", "x.py")', '(r, "scripts", "x.py")'):
            with self.subTest(argument):
                self.assertEqual(self.runs(argument, "tools/scripts/x.py", "other/x.py"), {"tools/scripts/x.py"})

    def test_a_list_or_tuple_of_several_scripts_names_each(self):
        for argument in ('["b.py", "c.py"]', '("b.py", "c.py")'):
            with self.subTest(argument):
                self.assertEqual(self.runs(argument, "p/b.py", "p/c.py"), {"p/b.py", "p/c.py"})

    def test_an_f_string_path_and_a_module_run_with_m_are_arrows(self):
        self.assertEqual(self.runs('[f"{HERE}/b.py"]', "p/b.py"), {"p/b.py"})
        self.assertEqual(self.runs('["python3", "-m", "pkg.mod"]', "pkg/mod.py"), {"pkg/mod.py"})
        self.assertEqual(self.runs('[PYTHON, "-m", "pkg.mod"]', "pkg/mod.py"), {"pkg/mod.py"})

    def test_a_tuple_or_exec_call_runs_the_sibling_script_it_names_after_the_interpreter(self):
        for statement in ('subprocess.run(("python3", "helper.py"))', 'os.execl(sys.executable, "python3", "helper.py")'):
            with self.subTest(statement):
                src = written(self, {"p/a.py": f"import os\nimport subprocess\nimport sys\n\n{statement}\n", "p/helper.py": "X = 1\n"})
                self.assertEqual(arrows(src), {("p/a.py", "p/helper.py")})

    def test_the_arguments_of_a_call_that_joins_no_path_are_not_joined(self):
        self.assertEqual(self.runs('shutil.copy("lib", "helper.py")', "lib/helper.py"), set())

    def test_an_m_flag_names_a_module_only_after_a_python_interpreter(self):
        self.assertEqual(self.runs('["git", "commit", "-m", "release"]', "p/release.py"), set())
        self.assertEqual(self.runs('[sys.executable, "-m", "release"]', "p/release.py"), {"p/release.py"})

    def test_an_f_string_under_a_directory_it_does_not_spell_reaches_a_script_elsewhere(self):
        src = written(self, {"tools/main.py": 'import subprocess\n\nsubprocess.run([f"{SHARED}/gen.py"])\n', "shared/gen.py": "X = 1\n"})
        self.assertEqual(arrows(src), {("tools/main.py", "shared/gen.py")})

    def test_a_file_that_opens_with_a_byte_order_mark_is_read(self):
        src = written(self, {"p/a.py": "﻿import b\n", "p/b.py": "X = 1\n"})
        self.assertEqual(arrows(src), {("p/a.py", "p/b.py")})

    def test_a_relative_import_from_above_the_repository_root_is_no_arrow(self):
        src = written(self, {"p/a.py": "from .... import b\n", "b.py": "X = 1\n", "p/b.py": "X = 1\n"})
        self.assertEqual(arrows(src), set())


class PythonContent(unittest.TestCase):
    def setUp(self):
        self.src = DirSource(PYTHON)
        self.facts = facts.compute(self.src)
        with open(os.path.join(PYTHON, "content.json")) as fh:
            self.content = json.load(fh)

    def test_the_content_has_no_errors_and_no_warnings(self):
        self.assertEqual(validate.check(self.content, self.facts, self.src, PYTHON), ([], []))

    def test_a_quote_the_python_file_does_not_hold_is_an_error(self):
        self.content["nodes"][0]["why"]["quote"] = "A sentence the author never wrote."
        errors, _ = validate.check(self.content, self.facts, self.src, PYTHON)
        self.assertTrue(any("does not contain the quote" in e for e in errors), errors)

    def test_the_page_builds_with_both_quotes_the_callers_and_file_wording(self):
        html = build.Page(self.content, self.facts, self.src, PYTHON).render()
        for expected in ("Reads the order before anything changes", "the stored order stays untouched", "Called from",
                         "shop/cli.py#L19-L22", "Files by band"):
            self.assertIn(expected, html)
        self.assertNotIn("Classes by layer", html)

    def test_the_table_of_a_change_without_jvm_code_is_of_files(self):
        html = build.Page(self.content, self.facts, self.src, PYTHON).render()
        self.assertIn("File table", html)
        self.assertNotIn("Class table", html)


TS = os.path.join(FIXTURES, "ts-app")


class TypeScriptMap(unittest.TestCase):
    def setUp(self):
        self.facts = compute("ts-app")

    def test_imports_re_exports_and_a_dynamic_import_are_arrows_and_commented_or_quoted_ones_are_not(self):
        self.assertEqual({(e["a"], e["b"]) for e in self.facts["edges"]},
                         {("src/cli.mjs", "src/orders/orders.ts"),             # without extension
                          ("src/cli.mjs", "src/lib/format.mjs"),               # dynamic import
                          ("src/orders/orders.ts", "src/lib/store.ts"),        # tsconfig alias, multi-line braces
                          ("src/lib/index.ts", "src/lib/store.ts"),            # export * from
                          ("src/lib/index.ts", "src/lib/format.mjs"),          # export {} from
                          ("src/ui/OrderView.tsx", "src/lib/index.ts"),        # directory import
                          ("src/ui/OrderView.tsx", "src/orders/orders.ts")})   # .js naming a .ts file

    def test_an_arrow_names_what_is_imported_and_goes_through_no_port(self):
        edge = next(e for e in self.facts["edges"] if e["a"] == "src/orders/orders.ts")
        self.assertEqual((edge["names"], edge["via"]), (["Order", "find", "save"], None))
        self.assertEqual({e["via"] for e in self.facts["edges"]}, {None})

    def test_test_files_are_left_out_of_the_map(self):
        tests = ["src/lib/__tests__/store.ts", "src/orders/orders.test.ts", "src/ui/OrderView.spec.tsx"]
        self.assertEqual(sorted(f["path"] for f in self.facts["files"] if f["kind"] == "test"), tests)
        self.assertFalse(set(tests) & {p for b in self.facts["bands"] for p in b["paths"]})
        self.assertFalse(set(tests) & {p for e in self.facts["edges"] for p in (e["a"], e["b"])})

    def test_package_and_tsconfig_files_are_config(self):
        self.assertEqual(sorted(f["path"] for f in self.facts["files"] if f["kind"] == "config"), ["package.json", "tsconfig.json"])

    def test_a_band_is_a_directory(self):
        self.assertEqual(sorted((b["pkg"], tuple(bases(b["paths"]))) for b in self.facts["bands"]),
                         [("src", ("cli.mjs",)), ("src/lib", ("format.mjs", "index.ts", "store.ts")),
                          ("src/orders", ("orders.ts",)), ("src/ui", ("OrderView.tsx",))])

    def test_a_readable_change_has_no_note(self):
        self.assertNotIn("notes", self.facts)


class TypeScriptEdges(unittest.TestCase):
    def assert_imports(self, statement, target="p/b.ts", path="p/a.ts"):
        src = written(self, {path: statement + "\n", target: "export const b = 1\n"})
        self.assertEqual(arrows(src), {(path, target)}, statement)

    def assert_no_arrow(self, text, path="p/a.ts"):
        self.assertEqual(arrows(written(self, {path: text, "p/b.ts": "export const b = 1\n"})), set(), text)

    def test_each_way_of_naming_a_repository_file_is_an_arrow(self):
        for statement in ('import "./b"', 'import b from "./b"', 'import * as b from "./b.js"', 'import type { b } from "./b.ts"',
                          'export * as all from "./b"', 'const b = require("./b")', 'const b = () => import("./b")'):
            with self.subTest(statement):
                self.assert_imports(statement)

    def test_each_javascript_and_module_extension_resolves(self):
        for extension in ("tsx", "mts", "cts", "js", "jsx", "mjs", "cjs"):
            with self.subTest(extension):
                self.assert_imports('import { b } from "./b"', f"p/b.{extension}")

    def test_a_require_in_a_commonjs_file_is_an_arrow(self):
        self.assert_imports('const { b } = require("./b.cjs")', "p/b.cjs", "p/a.cjs")

    def test_a_package_import_and_a_require_method_are_not_arrows(self):
        self.assert_no_arrow('import b from "b"\nloader.require("./b")\n')

    def test_an_import_in_a_comment_string_or_template_is_not_an_arrow(self):
        for text in ('// import "./b"\n', '/*\n import "./b"\n*/\n', "const s = 'import \"./b\"'\n",
                     'const s = `\nimport b from "./b"\n`\n', "const s = `${1} require('./b')`\n"):
            with self.subTest(text):
                self.assert_no_arrow(text)

    def test_a_comment_inside_import_braces_keeps_the_arrow(self):
        self.assert_imports('import {\n  b, // the one value\n} from "./b"')

    def test_a_comment_inside_a_dynamic_import_keeps_the_arrow(self):
        self.assert_imports('const b = () => import(/* webpackChunkName: "b" */ "./b")')

    def test_an_import_after_a_regex_holding_a_quote_or_backtick_is_still_an_arrow(self):
        self.assert_imports('const tick = (s) => { return /`/.test(s) }\nimport { b } from "./b"')

    def test_a_type_import_resolves_to_a_declaration_file(self):
        self.assert_imports("import type {X} from './types'", "p/types.d.ts")

    def test_a_tsconfig_base_url_without_paths_resolves_a_bare_specifier(self):
        src = written(self, {"tsconfig.json": '{"compilerOptions": {"baseUrl": "src"}}\n',
                             "src/app/a.ts": "import { b } from 'lib/b'\n", "src/lib/b.ts": "export const b = 1\n"})
        self.assertEqual(arrows(src), {("src/app/a.ts", "src/lib/b.ts")})

    def test_a_byte_order_mark_hides_no_first_line_import_or_declaration(self):
        src = written(self, {"p/a.ts": "﻿import { b } from './b'\n", "p/b.ts": "﻿export const b = 1\n"})
        self.assertEqual(arrows(src), {("p/a.ts", "p/b.ts")})
        self.assertEqual([d["name"] for d in typescript.declarations(src.lines("p/b.ts"))], ["b"])

    def test_a_relative_import_of_no_file_is_noted(self):
        f = facts.compute(written(self, {"p/a.ts": 'import "./gone"\n'}))
        self.assertIn("p/a.ts", f["notes"][0])


class TypeScriptTestNames(unittest.TestCase):
    def test_each_test_name_marks_a_test(self):
        for name in ("a.test.ts", "a.spec.tsx", "a.test.mjs", "a.spec.cjs", "a.test.mts", "a.test.jsx", "__tests__/a.ts"):
            for path in (name, f"src/{name}"):
                self.assertTrue(lang.is_test(path), path)

    def test_names_that_only_resemble_a_test_name_are_main_code(self):
        for path in ("src/contest.ts", "src/spec.ts", "src/test.ts", "src/a.testing.ts", "src/my__tests__/a.ts"):
            self.assertFalse(lang.is_test(path), path)

    def test_each_extension_has_the_typescript_adapter(self):
        for extension in ("ts", "tsx", "mts", "cts", "js", "jsx", "mjs", "cjs"):
            self.assertIs(lang.adapter(f"p/a.{extension}"), typescript, extension)


class TypeScriptExcerptsAndSources(unittest.TestCase):
    def setUp(self):
        self.src = DirSource(TS)

    def assert_whole_block(self, text, path="p/a.ts"):
        """The function f that opens the text is cut as a whole, and not the declaration after it."""
        src = written(self, {path: text + "\nexport const after = 1\n"})
        self.assertEqual(cut(src, path, "function f"), text.split("\n"))

    def test_a_block_runs_from_its_jsdoc_to_its_closing_brace_past_braces_in_strings_and_templates(self):
        got = cut(self.src, "src/orders/orders.ts", "function cancelOrder")
        self.assertEqual(got[0], "// A cancelled order looks like {id: \"1\", status: \"cancelled\"}")
        self.assertEqual(got[-1], "}")
        self.assertEqual(got[-2], "  return cancelled")

    def test_an_arrow_const_without_a_semicolon_is_one_line(self):
        got = cut(self.src, "src/orders/orders.ts", "const isCancelled")
        self.assertEqual(got, ["export const isCancelled = (order: Order) => /^cancel{1,2}ed$/.test(order.status)"])

    def test_a_class_method_is_cut_alone(self):
        got = cut(self.src, "src/orders/orders.ts", r"^  cancel\(")
        self.assertEqual((got[0], got[-1], len(got)), ("  cancel(id: string) {", "  }", 4))

    def test_a_brace_in_a_string_or_comment_does_not_end_a_block(self):
        self.assert_whole_block('function f() {\n  const a = "}"\n  const b = \'{\'\n  /* } */\n  return a + b // }\n}')

    def test_braces_in_a_template_with_nested_expressions_do_not_end_a_block(self):
        self.assert_whole_block('function f(x) {\n  return `} ${x ? `{${x}` : { y: "}" }.y} {`\n}')

    def test_a_url_in_a_string_or_template_is_not_a_comment(self):
        self.assert_whole_block('function f(x) {\n  if (x) { go("http://a.example") }\n  return `https://a.example/${x}`\n}')

    def test_a_brace_in_a_regex_after_an_operator_does_not_end_a_block(self):
        self.assert_whole_block('function f(s) {\n  const r = /[/}]\\}/g\n  return r.test(s)\n}')

    def test_a_brace_in_a_regex_after_return_does_not_end_a_block(self):
        self.assert_whole_block('function f(s) {\n  return /\\}/.test(s)\n}')

    def test_a_jsx_apostrophe_and_closing_tags_do_not_move_a_block_end(self):
        self.assert_whole_block("function f({ name }) {\n  return (\n    <p>\n      Don't stop {name}\n    </p>\n  )\n}", "p/a.tsx")

    def test_a_jsx_apostrophe_before_quoted_strings_on_its_line_does_not_move_a_block_end(self):
        self.assert_whole_block("function f({ id }) {\n  return <p>Today's order {id ? 'ready' : 'gone'}</p>\n}", "p/a.tsx")

    def test_a_self_closing_tag_after_a_braced_attribute_does_not_move_a_block_end(self):
        self.assert_whole_block("function f({ id, open }) {\n  return <div>{open && <Row id={id} />}</div>\n}", "p/a.tsx")

    def test_jsx_closing_tags_leave_braces_balanced_so_the_next_declaration_is_found(self):
        text = ("function f({ error }) {\n  return <div><label>Name</label>{error && <Hint />}</div>\n}\n"
                "export const after = 1")
        self.assertEqual([d["name"] for d in typescript.declarations(text.split("\n"))], ["f", "after"])

    def test_functions_without_semicolons_end_before_the_next_statement(self):
        self.assert_whole_block("function f(a) {\n  const b = a\n    .map(x => x)\n    .filter(Boolean)\n  return b\n}")
        src = written(self, {"p/a.ts": "export const g = (a) => a\n  .trim()\nexport const h = 2\n"})
        self.assertEqual(cut(src, "p/a.ts", "const g"), ["export const g = (a) => a", "  .trim()"])

    def test_sources_give_jsdoc_as_the_doc_comment_and_a_line_comment_as_a_comment(self):
        got = sources.compute(self.src, facts.compute(self.src))
        entry = next(e for e in got["files"] if e["path"] == "src/orders/orders.ts")
        declared = {d["name"]: d for d in entry["declarations"]}
        self.assertTrue({"cancelOrder", "isCancelled", "OrderDesk", "cancel", "total"} <= set(declared), sorted(declared))
        cancel = declared["cancelOrder"]
        self.assertEqual(cancel["kdoc"]["text"], "Reads the order before anything changes, so a missing id fails with nothing to undo.")
        self.assertIn("the stored order stays untouched, so a failed save leaves it as it was",
                      " ".join(text for _, text in cancel["comments"]))

    def test_a_url_in_a_string_is_not_given_as_a_comment(self):
        src = written(self, {"p/a.ts": 'export function f() {\n  return `http://a.example/${1}` + "//b"\n}\n'})
        got = sources.compute(src, facts.compute(src))["files"][0]["declarations"][0]
        self.assertNotIn("comments", got)


class TypeScriptCallers(unittest.TestCase):
    def callers_of(self, src, path, pattern, name):
        s, e = lang.syntax(path).block(src.lines(path), excerpts.find(src.lines(path), pattern))
        calls = Callers(src)
        return [calls.sites[k] for k in calls.for_excerpt(path, name, s, e)]

    def found(self, src, path, pattern, name):
        return [(c["path"], c["name"], c["lines"]) for c in self.callers_of(src, path, pattern, name)]

    def test_a_call_from_a_class_method_is_found_and_the_test_file_is_not(self):
        got = self.found(DirSource(TS), "src/orders/orders.ts", "function cancelOrder", "cancelOrder")
        self.assertEqual(got, [("src/orders/orders.ts", "cancel", [36])])

    def test_a_method_call_is_followed_to_the_function_in_another_file(self):
        src = DirSource(TS)
        got = self.found(src, "src/orders/orders.ts", r"^  cancel\(", "cancel")
        self.assertEqual([(p, n) for p, n, _ in got], [("src/cli.mjs", "main")])

    def test_an_imported_arrow_const_has_its_arrow_const_caller(self):
        src = written(self, {"p/a.ts": "export const f = () => 1\n",
                             "p/b.ts": 'import { f } from "./a"\n\nexport const g = async () => {\n  return f()\n}\n'})
        self.assertEqual(self.found(src, "p/a.ts", "const f", "f"), [("p/b.ts", "g", [4])])

    def test_a_multiline_import_is_not_a_call(self):
        src = written(self, {"p/a.ts": "export function f() {\n  return 1\n}\n",
                             "p/b.ts": 'import {\n  f,\n} from "./a"\n\nexport function g() {\n  return f()\n}\n'})
        self.assertEqual(self.found(src, "p/a.ts", "function f", "f"), [("p/b.ts", "g", [6])])

    def test_a_call_named_only_in_template_literal_text_is_not_a_caller(self):
        src = written(self, {"p/a.ts": "export function f() {\n  return 1\n}\n",
                             "p/b.ts": "import { f } from './a'\n\nexport function doc() {\n  return `\n  call f() first\n  `\n}\n\n"
                                       "export function real() {\n  return `${f()}`\n}\n"})
        self.assertEqual(self.found(src, "p/a.ts", "function f", "f"), [("p/b.ts", "real", [10])])

    def test_a_long_unclosed_parameter_list_is_matched_quickly(self):
        started = time.perf_counter()
        typescript.fun("", "const x = (" + "a" * 16000 + "(")
        self.assertLess(time.perf_counter() - started, 1)


class TypeScriptContent(unittest.TestCase):
    def setUp(self):
        self.src = DirSource(TS)
        self.facts = facts.compute(self.src)
        with open(os.path.join(TS, "content.json")) as fh:
            self.content = json.load(fh)

    def test_the_content_has_no_errors_and_no_warnings(self):
        self.assertEqual(validate.check(self.content, self.facts, self.src, TS), ([], []))

    def test_a_quote_the_typescript_file_does_not_hold_is_an_error(self):
        self.content["nodes"][0]["why"]["quote"] = "A sentence the author never wrote."
        errors, _ = validate.check(self.content, self.facts, self.src, TS)
        self.assertTrue(any("does not contain the quote" in e for e in errors), errors)

    def test_the_page_builds_with_both_quotes_the_callers_and_file_wording(self):
        html = build.Page(self.content, self.facts, self.src, TS).render()
        for expected in ("Reads the order before anything changes", "the stored order stays untouched", "Called from",
                         "src/orders/orders.ts#L", "Files by band"):
            self.assertIn(expected, html)
        self.assertNotIn("Classes by layer", html)


class LanguageRegistry(unittest.TestCase):
    def test_each_jvm_extension_has_the_jvm_adapter(self):
        self.assertIs(lang.adapter("a/Order.kt"), jvm)
        self.assertIs(lang.adapter("a/Order.java"), jvm)

    def test_a_python_file_has_the_python_adapter(self):
        self.assertIs(lang.adapter("a/main.py"), python)
        self.assertIs(lang.syntax("a/refresh-status.py"), python)

    def test_other_files_have_no_adapter(self):
        for path in ("README.md", "app.yml", "a/main.php", "Makefile"):
            self.assertIsNone(lang.adapter(path), path)

    def test_a_kotlin_script_is_highlighted_as_kotlin_without_an_adapter(self):
        self.assertEqual(lang.lang("build.gradle.kts"), "kotlin")
        self.assertIsNone(lang.adapter("build.gradle.kts"))

    def test_a_file_no_adapter_owns_is_cut_as_the_jvm_files_are(self):
        self.assertIs(lang.syntax("README.md"), jvm)
        self.assertIs(lang.syntax("build.gradle.kts"), jvm)

    def test_a_file_in_a_shared_test_directory_is_a_test(self):
        for directory in ("test", "tests", "testFixtures", "integrationTest", "itest", "it", "androidTest"):
            for path in (f"{directory}/data.json", f"module/src/{directory}/kotlin/Order.kt"):
                self.assertTrue(lang.is_test(path), path)
        self.assertFalse(lang.is_test("module/src/main/kotlin/Order.kt"))

    def test_a_jvm_class_name_suffix_marks_a_test(self):
        for suffix in ("Test", "Tests", "IT", "ITest", "Spec", "IntegrationTest"):
            for extension in ("kt", "java"):
                path = f"a/Order{suffix}.{extension}"
                self.assertTrue(lang.is_test(path), path)
        self.assertFalse(lang.is_test("a/OrderSpec.md"))

    def test_the_page_can_highlight_every_code_file(self):
        extensions = [e for a in lang.ADAPTERS for e in a.EXTENSIONS] + [".kts"]
        for extension in extensions:
            self.assertIn(lang.lang("a/Order" + extension), lang.HIGHLIGHT, extension)


SHELL_AND_CLOJURE = os.path.join(FIXTURES, "shell-and-clojure")
UNREAD = ["bin/deploy.sh", "bin/lib/release.sh", "src/shop/orders.clj"]


def kinds(f):
    return {x["path"]: x["kind"] for x in f["files"]}


def mapped(f):
    return sorted(p for b in f["bands"] for p in b["paths"])


class GenericMap(unittest.TestCase):
    def setUp(self):
        self.facts = compute("shell-and-clojure")

    def test_each_source_file_is_code_and_gradlew_is_config(self):
        self.assertEqual(kinds(self.facts), {**{p: "code" for p in UNREAD}, "gradlew": "config"})

    def test_files_are_banded_by_directory(self):
        self.assertEqual(sorted(b["paths"] for b in self.facts["bands"]), [[p] for p in UNREAD])
        self.assertEqual(sorted(b["pkg"] for b in self.facts["bands"]), ["bin", "bin/lib", "src/shop"])

    def test_there_are_no_arrows_although_one_script_sources_another(self):
        self.assertEqual(self.facts["edges"], [])

    def test_the_note_names_the_languages_and_the_files(self):
        self.assertEqual(self.facts["notes"], [f"Arrows and callers are not computed for Clojure, shell files: {', '.join(UNREAD)}."])

    def test_the_note_names_only_changed_files(self):
        f = compute("shell-and-clojure", changed={"orders.clj"})
        self.assertEqual(f["notes"], ["Arrows and callers are not computed for Clojure files: src/shop/orders.clj."])

    def test_every_generic_extension_is_a_box_with_a_highlighted_language(self):
        files = {f"a/main{e}": "x\n" for e in (".sh", ".clj", ".fs", ".go", ".rs", ".rb", ".swift")}
        f = facts.compute(written(self, files))
        self.assertEqual(mapped(f), sorted(files))
        self.assertLessEqual({x["lang"] for x in f["files"]}, lang.HIGHLIGHT - {"plaintext"})

    def test_build_files_are_config_whatever_their_extension(self):
        names = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "pom.xml", "gradlew", "mvnw", "Makefile",
                 "package.json")
        f = facts.compute(written(self, {f"module/{n}": "x\n" for n in names}))
        self.assertEqual(set(kinds(f).values()), {"config"})
        self.assertEqual(mapped(f), [])
        self.assertNotIn("notes", f)

    def test_go_tests_and_bats_files_are_tests(self):
        f = facts.compute(written(self, {"pay/pay_test.go": "package pay\n", "bin/deploy.bats": "@test \"x\" {\n}\n", "a/Order.java": "\n"}))
        self.assertEqual(kinds(f), {"pay/pay_test.go": "test", "bin/deploy.bats": "test", "a/Order.java": "code"})
        self.assertEqual(mapped(f), ["a/Order.java"])
        self.assertNotIn("notes", f)

    def test_beside_jvm_python_or_typescript_code_a_shell_script_is_config(self):
        for other in ("a/Order.kt", "a/Order.java", "a/order.py", "a/order.ts"):
            with self.subTest(other=other):
                f = facts.compute(written(self, {other: "\n", "bin/deploy.sh": "echo\n", "cmd/main.go": "package main\n"}))
                self.assertEqual(kinds(f)["bin/deploy.sh"], "config")
                self.assertEqual(mapped(f), sorted([other, "cmd/main.go"]))
                self.assertEqual(f["notes"], ["Arrows and callers are not computed for Go files: cmd/main.go."])

    def test_unchanged_main_code_in_the_repository_makes_a_changed_script_config(self):
        src = written(self, {"a/order.py": "\n", "bin/deploy.sh": "echo\n"})
        f = facts.compute(Partial(src.root, {"deploy.sh"}))
        self.assertEqual(kinds(f), {"bin/deploy.sh": "config"})
        self.assertEqual(mapped(f), [])

    def test_only_test_code_or_build_files_beside_a_script_leave_it_code(self):
        f = facts.compute(written(self, {"tests/test_order.py": "\n", "build.gradle.kts": "\n", "bin/deploy.sh": "echo\n"}))
        self.assertEqual(kinds(f)["bin/deploy.sh"], "code")

    def test_an_adr_named_in_a_script_comment_is_a_source(self):
        src = written(self, {"bin/deploy.sh": "# See ADR 3\necho\n", "doc/adr/0003-publish-first.md": "# Publish first\n"})
        self.assertIn("doc/adr/0003-publish-first.md", sources.compute(src, facts.compute(src))["mentions"])


class ExtensionlessScripts(unittest.TestCase):
    SCRIPTS = {"bin/deploy": ("#!/usr/bin/env bash", "bash"), "bin/start": ("#!/bin/sh", "bash"),
               "bin/release": ("#!/usr/bin/env ruby", "ruby")}

    def files(self):
        return {path: f"{shebang}\necho\n" for path, (shebang, _) in self.SCRIPTS.items()}

    def test_a_shebang_makes_a_script_code_in_its_language_and_names_it_in_the_note(self):
        f = facts.compute(written(self, self.files()))
        self.assertEqual({x["path"]: (x["kind"], x["lang"]) for x in f["files"]},
                         {path: ("code", name) for path, (_, name) in self.SCRIPTS.items()})
        self.assertEqual(mapped(f), sorted(self.SCRIPTS))
        self.assertEqual(f["notes"], [f"Arrows and callers are not computed for Ruby, shell files: {', '.join(sorted(self.SCRIPTS))}."])

    def test_beside_python_main_code_a_shell_script_is_config_and_a_ruby_one_stays_code(self):
        f = facts.compute(written(self, {**self.files(), "a/order.py": "\n"}))
        self.assertEqual(kinds(f), {"a/order.py": "code", "bin/deploy": "config", "bin/start": "config", "bin/release": "code"})
        self.assertEqual({x["path"]: x["lang"] for x in f["files"] if x["path"] in self.SCRIPTS},
                         {path: name for path, (_, name) in self.SCRIPTS.items()})
        self.assertEqual(f["notes"], ["Arrows and callers are not computed for Ruby files: bin/release."])

    def test_without_a_known_shebang_or_as_a_build_file_it_stays_config(self):
        f = facts.compute(written(self, {"LICENSE": "Copyright\n", "bin/empty": "", "bin/tool": "#!/usr/bin/env perl\n",
                                         "gradlew": "#!/bin/sh\n", "mvnw": "#!/bin/sh\n"}))
        self.assertEqual(set(kinds(f).values()), {"config"})
        self.assertEqual(mapped(f), [])
        self.assertNotIn("notes", f)

    def test_a_changed_binary_or_non_utf8_file_without_an_extension_stays_config(self):
        blobs = {"bin/tool": b"\x7fELF\x02\x00\xff\xfe\n", "NOTICE": b"Copyright \xa9\n"}
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.mkdir(os.path.join(root, "bin"))
        for path, data in blobs.items():
            with open(os.path.join(root, path), "wb") as fh:
                fh.write(data)

        def git(*args):
            return source.git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                               "-c", "core.hooksPath=/dev/null", *args], root).strip()

        def from_git():
            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "base")
            base = git("rev-parse", "HEAD")
            git("add", ".")
            git("commit", "-q", "-m", "binaries")
            return source.GitSource("HEAD", base, "https://example.invalid/repo", root)

        for name, make in (("directory", lambda: DirSource(root)), ("git", from_git)):
            with self.subTest(name):
                self.assertEqual(kinds(facts.compute(make())), {path: "config" for path in blobs})

    def test_an_excerpt_of_a_bash_script_is_highlighted_and_not_cut_by_a_commented_brace(self):
        src = written(self, {"bin/deploy": "#!/usr/bin/env bash\npublish() {\n  # }\n  echo one\n}\necho after\n"})
        ex = excerpts.resolve(src, "bin/deploy", {"block": r"^publish\(\)"})
        self.assertEqual((ex["lang"], ex["start"], ex["end"]), ("bash", 2, 5))

    def test_the_sources_of_a_script_include_what_its_comments_name(self):
        src = written(self, {"bin/deploy": "#!/bin/sh\n# See ADR 3\necho\n", "doc/adr/0003-publish-first.md": "# Publish first\n"})
        entry = next(x for x in sources.compute(src, facts.compute(src))["files"] if x["path"] == "bin/deploy")
        self.assertEqual(entry["declarations"], [])
        self.assertEqual(entry["mentions"], ["doc/adr/0003-publish-first.md"])


class GenericBlock(unittest.TestCase):
    def test_a_brace_in_a_comment_does_not_cut_a_shell_function(self):
        lines = ["publish() {", "  # }", "  echo one", "}", "echo after"]
        self.assertEqual(lang.generic.block(lines, 1), (1, 4))

    def test_a_block_ends_where_its_definition_does(self):
        cases = {
            "ruby def ending in end": ["def publish(order)", "  if order", "    order.each { |o| send(o) }", "  end", "end"],
            "rust fn with lifetimes": ["fn pick<'a>(x: &'a str) -> &'a str {", "    x", "}"],
            "shell brace on its own line": ["publish()", "{", "  echo one", "}"],
            "shell escaped brace in an expansion": ["trim() {", '  echo "${x%\\}}"', "}"],
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assertEqual(lang.generic.block(body + ["", "after() {", "}"], 1), (1, len(body)))

    def test_a_rust_loop_label_and_its_break_are_not_read_as_quotes(self):
        lines = ["fn find(xs: &[i32]) {", "    'outer: for x in xs {", "        break 'outer;", "    }", "}"]
        self.assertEqual(lang.generic.block(lines, 1), (1, 5))

    def test_a_shell_single_quoted_string_is_not_read_as_a_rust_lifetime(self):
        lines = ["log() { echo 'it failed'; }", "after() { echo 'done'; }"]
        self.assertEqual(lang.generic.block(lines, 1), (1, 1))

    def test_a_ruby_definition_on_one_line_does_not_run_to_the_next_end(self):
        for definition in ("def a; 1; end", 'def full = "x"', 'def self.full?(name) = "x"'):
            with self.subTest(definition):
                lines = [definition, "def after", "  2", "end"]
                self.assertEqual(lang.generic.block(lines, 1), (1, 1))


class GenericNamesAndNotes(unittest.TestCase):
    def test_ruby_specs_and_swift_tests_are_tests_and_the_swift_manifest_is_config(self):
        expected = {"lib/order_spec.rb": "test", "spec/order.rb": "test", "Tests/ShopTests/Order.swift": "test",
                    "Package.swift": "config", "Sources/Shop/Order.swift": "code"}
        self.assertEqual(kinds(facts.compute(written(self, {p: "x\n" for p in expected}))), expected)

    def test_bash_and_zsh_files_behave_as_sh_files(self):
        scripts = {f"bin/run{e}": "echo\n" for e in (".sh", ".bash", ".zsh")}
        alone = facts.compute(written(self, scripts))
        self.assertEqual({x["path"]: (x["kind"], x["lang"]) for x in alone["files"]}, {p: ("code", "bash") for p in scripts})
        beside = facts.compute(written(self, {**scripts, "a/order.py": "\n"}))
        self.assertEqual(kinds(beside), {"a/order.py": "code", **{p: "config" for p in scripts}})

    def test_the_note_shows_ten_paths_and_counts_the_rest(self):
        paths = [f"a/f{i:02}.go" for i in range(13)]
        f = facts.compute(written(self, {p: "x\n" for p in paths}))
        self.assertEqual(f["notes"], [f"Arrows and callers are not computed for Go files: {', '.join(paths[:10])} and 3 more."])

    def test_a_quote_matches_across_clojure_comment_marks(self):
        lines = ["(ns shop)", ";; A claim is taken", ";; before the call."]
        self.assertEqual(ct.find_quote(lines, "A claim is taken before the call."), 2)


class GenericPage(unittest.TestCase):
    def setUp(self):
        self.src = DirSource(SHELL_AND_CLOJURE)
        self.facts = facts.compute(self.src)
        with open(os.path.join(SHELL_AND_CLOJURE, "content.json")) as fh:
            self.content = json.load(fh)

    def page(self):
        html = build.Page(self.content, self.facts, self.src, SHELL_AND_CLOJURE).render()
        data = next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if t.strip().startswith("{"))
        return html, json.loads(data)

    def test_the_content_has_no_errors_and_no_warnings(self):
        self.assertEqual(validate.check(self.content, self.facts, self.src, SHELL_AND_CLOJURE), ([], []))

    def test_the_page_shows_the_note_and_loads_the_grammars(self):
        html, _ = self.page()
        self.assertIn(f'<p class="rule-note">{self.facts["notes"][0]}</p>', html)
        self.assertIn("Files by band", html)
        self.assertIn("languages/bash.min.js", html)
        self.assertIn("languages/clojure.min.js", html)

    def test_a_shell_excerpt_has_no_callers_whether_named_or_inferred(self):
        for named in (True, False):
            with self.subTest(named=named):
                if not named:
                    del self.content["nodes"][1]["looks"][0]["callers"]
                _, data = self.page()
                look = data["nodes"]["release"]["look"][0]
                self.assertTrue(look["code"]["text"].startswith("publish_release() {"))
                self.assertTrue(look["code"]["text"].endswith("}"))
                self.assertEqual(look["calls"], [])
                self.assertEqual(data["sites"], {})


class RecordedState(unittest.TestCase):
    HEAD_A = "a" * 40
    HEAD_B = "b" * 40

    def setUp(self):
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, "state")
        env = mock.patch.dict(os.environ, {"PR_FOCUS_STATE_DIR": self.state})
        env.start()
        self.addCleanup(env.stop)

    def build(self, head, pr=True):
        f = dict(facts.compute(self.src), head=head, repo_url="https://github.com/acme/widgets")
        if pr:
            f["pr"] = {"number": 106, "title": "Charge under a claim", "url": "https://github.com/acme/widgets/pull/106"}
        out = os.path.join(self.tmp.name, "out")
        shutil.rmtree(out, ignore_errors=True)
        shutil.copytree(self.dir, out, ignore=shutil.ignore_patterns("src"))
        with mock.patch.object(pr_focus, "load", return_value=(f, self.content, self.src)), \
                mock.patch.object(pr_focus.V, "check", return_value=([], [])), redirect_stdout(StringIO()):
            self.assertEqual(pr_focus.cmd_build(type("A", (), {"out": out, "page": None})()), 0)

    def recorded(self):
        with open(os.path.join(self.state, "acme", "widgets", "106.json")) as fh:
            return json.load(fh)

    def test_a_pr_build_records_repo_pr_full_head_and_build_time(self):
        self.build(self.HEAD_A)
        state = self.recorded()
        self.assertEqual(sorted(state), ["builtAt", "head", "pr", "repo"])
        self.assertEqual((state["repo"], state["pr"], state["head"]), ("acme/widgets", 106, self.HEAD_A))
        self.assertRegex(state["builtAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_a_fork_checkout_records_under_the_repo_of_the_pr(self):
        f = dict(facts.compute(self.src), head=self.HEAD_A, repo_url="https://github.com/someone/widgets",
                 pr={"number": 106, "repo": "acme/widgets"})
        pr_focus.write_state(f)
        self.assertEqual(self.recorded()["repo"], "acme/widgets")
        self.assertFalse(os.path.exists(os.path.join(self.state, "someone")))

    def test_a_build_without_a_pr_records_nothing(self):
        self.build(self.HEAD_A, pr=False)
        self.assertFalse(os.path.exists(self.state))

    def test_a_second_build_at_a_new_head_replaces_the_head(self):
        self.build(self.HEAD_A)
        self.build(self.HEAD_B)
        self.assertEqual(self.recorded()["head"], self.HEAD_B)
        self.assertEqual(os.listdir(os.path.join(self.state, "acme", "widgets")), ["106.json"])



TOOLS = ["pull_request_review_write", "add_comment_to_pending_review", "pull_request_read"]


class GitHubCapabilities(unittest.TestCase):
    """What the page declares and carries for posting the notes to the pull request on GitHub."""

    def setUp(self):
        with_pr_read(self)
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)

    def notes(self, pr, servers=None):
        html = build.Page(self.content, dict(self.facts, pr=pr), self.src, self.dir, github_servers=servers).render()
        data = next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if t.strip().startswith("{"))
        return json.loads(data)["notes"]

    def built(self, pr, **args):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            shutil.copytree(self.dir, out, ignore=shutil.ignore_patterns("src"))
            with mock.patch.object(pr_focus, "load", return_value=(dict(self.facts, pr=pr), self.content, self.src)), \
                    mock.patch.object(pr_focus.V, "check", return_value=([], [])), redirect_stdout(StringIO()):
                self.assertEqual(pr_focus.cmd_build(type("A", (), dict({"out": out, "page": None}, **args))()), 0)
            with open(os.path.join(out, "capabilities.json")) as fh:
                return json.load(fh)

    def test_capabilities_name_each_connector_with_exactly_the_three_review_tools(self):
        self.assertEqual(build.capabilities(["Mine", "Other"]), {"comments": {"customAnchors": True}, "user": {},
                         "mcp": {"servers": [{"server": "Mine", "tools": TOOLS}, {"server": "Other", "tools": TOOLS}]}})

    def test_capabilities_without_a_connector_are_comments_only(self):
        self.assertEqual(build.capabilities([]), {"comments": {"customAnchors": True}, "user": {}})

    def test_the_page_of_a_pull_request_carries_no_connector_unless_one_is_named(self):
        pr = {"number": 106, "repo": "acme/widgets"}
        github = self.notes(pr)["github"]
        self.assertEqual(github["servers"], [])
        self.assertIn("ranges", github)

    def test_named_connectors_are_carried_by_the_page_and_declared(self):
        pr = {"number": 106, "repo": "acme/widgets"}
        self.assertEqual(self.notes(pr, ["Mine"])["github"]["servers"], ["Mine"])
        self.assertEqual(self.built(pr, github_connector=["Mine"]), build.capabilities(["Mine"]))

    def test_a_build_without_a_named_connector_declares_no_mcp(self):
        declared = self.built({"number": 106, "repo": "acme/widgets"})
        self.assertEqual(declared, {"comments": {"customAnchors": True}, "user": {}})
        self.assertNotIn("mcp", declared)

    def test_a_page_without_a_pull_request_number_or_repository_has_no_github_data_and_no_declaration(self):
        for pr in ({}, {"number": 106}, {"repo": "acme/widgets"}):
            with self.subTest(pr=pr):
                self.assertNotIn("github", self.notes(pr))
                self.assertEqual(self.built(pr), {"comments": {"customAnchors": True}, "user": {}})

    def test_the_page_carries_the_commentable_ranges_of_the_diff(self):
        with mock.patch.object(facts, "commentable_ranges", return_value={"a.kt": [[1, 4]]}):
            self.assertEqual(self.notes({"number": 106, "repo": "acme/widgets"})["github"]["ranges"], {"a.kt": [[1, 4]]})

    def test_a_fixture_that_adds_every_file_can_comment_on_every_line_of_each(self):
        ranges = self.notes({"number": 106, "repo": "acme/widgets"})["github"]["ranges"]
        path = next(f["path"] for f in self.facts["files"])
        self.assertEqual(ranges[path], [[1, len(self.src.text(path).splitlines())]])


class Diffs:
    """A source whose diff is given, to read the lines a review comment may sit on."""

    def __init__(self, text, files=(), texts=None):
        self.text_, self.files, self.texts, self.contexts = text, files, texts or {}, []

    def diff_text(self, context=0):
        self.contexts.append(context)
        return self.text_

    def text(self, path):
        return self.texts[path]


class CommentableRanges(unittest.TestCase):
    def ranges(self, text, files=(), texts=None):
        return facts.commentable_ranges(Diffs(text, files, texts), list(files))

    @staticmethod
    def diff(path, hunks, old=None):
        return f"diff --git a/{old or path} b/{path}\n--- a/{old or path}\n+++ b/{path}\n{hunks}\n"

    def test_a_changed_line_is_commentable_with_the_three_lines_of_context_around_it(self):
        text = self.diff("a.kt", "@@ -7,7 +7,7 @@\n c7\n c8\n c9\n-old\n+new\n c11\n c12\n c13")
        self.assertEqual(self.ranges(text), {"a.kt": [[7, 13]]})

    def test_the_diff_is_read_with_three_lines_of_context(self):
        src = Diffs(self.diff("a.kt", "@@ -1 +1 @@\n-a\n+b"))
        facts.commentable_ranges(src, [])
        self.assertEqual(src.contexts, [3])

    def test_git_diffs_with_the_context_it_is_asked_for_and_none_by_default(self):
        g = object.__new__(source.GitSource)
        g.base, g.head, g.cwd = "base", "head", "."
        with mock.patch.object(source, "git", return_value="") as git:
            g.diff_text(context=3)
            g.diff_text()
        self.assertEqual([c.args[0][-3] for c in git.call_args_list], ["-U3", "-U0"])

    def test_hunks_that_touch_merge_into_one_range_and_hunks_with_a_gap_stay_apart(self):
        touching = "@@ -7,7 +7,7 @@\n c7\n c8\n c9\n-old\n+new\n c11\n c12\n c13\n@@ -14,3 +14,3 @@\n-a\n+b\n c15\n c16"
        apart = "@@ -7,7 +7,7 @@\n c7\n c8\n c9\n-old\n+new\n c11\n c12\n c13\n@@ -20,3 +20,3 @@\n-a\n+b\n c21\n c22"
        self.assertEqual(self.ranges(self.diff("a.kt", touching)), {"a.kt": [[7, 16]]})
        self.assertEqual(self.ranges(self.diff("a.kt", apart)), {"a.kt": [[7, 13], [20, 22]]})

    def test_a_file_the_change_adds_is_commentable_in_full(self):
        text = "diff --git a/n.kt b/n.kt\nnew file mode 100644\n--- /dev/null\n+++ b/n.kt\n@@ -0,0 +1,4 @@\n+a\n+b\n+c\n+d\n"
        self.assertEqual(self.ranges(text), {"n.kt": [[1, 4]]})

    def test_deleted_lines_leave_only_their_context_commentable(self):
        text = self.diff("a.kt", "@@ -5,9 +5,6 @@\n c5\n c6\n c7\n-d8\n-d9\n-d10\n c11\n c12\n c13")
        self.assertEqual(self.ranges(text), {"a.kt": [[5, 10]]})

    def test_a_deleted_file_is_not_commentable(self):
        text = "diff --git a/d.kt b/d.kt\ndeleted file mode 100644\n--- a/d.kt\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-x\n-y\n"
        self.assertEqual(self.ranges(text), {})

    def test_a_renamed_file_is_commentable_under_its_new_path(self):
        text = self.diff("new.kt", "@@ -1,4 +1,4 @@\n a\n-b\n+B\n c\n d", old="old.kt")
        self.assertEqual(self.ranges(text), {"new.kt": [[1, 4]]})

    def test_a_file_with_nothing_to_show_is_left_out(self):
        text = ("diff --git a/old.kt b/new.kt\nsimilarity index 100%\nrename from old.kt\nrename to new.kt\n"
                "diff --git a/b.bin b/b.bin\nBinary files a/b.bin and b/b.bin differ\n")
        self.assertEqual(self.ranges(text), {})

    def test_a_missing_newline_marker_does_not_hide_the_next_hunk(self):
        text = self.diff("a.kt", "@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file\n@@ -9 +9 @@\n-c\n+d")
        self.assertEqual(self.ranges(text), {"a.kt": [[1, 1], [9, 9]]})

    def test_an_added_line_that_reads_like_a_file_header_keeps_the_later_hunks(self):
        text = self.diff("a.kt", "@@ -1,2 +1,3 @@\n a\n+++ x\n b\n@@ -9 +10 @@\n-q\n+r")
        self.assertEqual(self.ranges(text), {"a.kt": [[1, 3], [10, 10]]})

    def test_without_a_diff_every_added_file_is_commentable_over_its_lines(self):
        files = [{"path": "a.kt", "status": "A"}, {"path": "b.kt", "status": "M"}, {"path": "e.kt", "status": "A"}]
        self.assertEqual(self.ranges(None, files, {"a.kt": "x\ny\nz\n", "e.kt": ""}), {"a.kt": [[1, 3]]})


class GitHubTrayCase(unittest.TestCase):
    """The notes tray run in node (notes_harness.js) for a pull request, with a stubbed GitHub connector."""
    PR = {"number": 106, "title": "Charge under a claim", "repo": "acme/widgets"}
    KEY = "pr-focus-post-to"
    WRITES = ("pull_request_review_write", "add_comment_to_pending_review")

    def setUp(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        with_pr_read(self)
        self.dir = os.path.join(FIXTURES, "layered-java")
        self.src = DirSource(self.dir)
        self.facts = facts.compute(self.src)
        self.head = self.facts["head"]
        with open(os.path.join(self.dir, "content.json")) as fh:
            self.content = json.load(fh)
        self.pages = {}

    def page(self, ranges, servers=None, extra=("src/A.java",)):
        """`extra` are files the page lists as changed on top of the fixture's own, so that a seeded note's file can be in or out of the change."""
        key = (json.dumps(ranges), tuple(servers or ()), tuple(extra))
        notes_data = build.Page.notes_data

        def with_extra(page):
            data = notes_data(page)
            if "github" in data:
                data["github"]["changed"] += list(extra)
            return data
        if key not in self.pages:
            with mock.patch.object(facts, "commentable_ranges", return_value=ranges), mock.patch.object(build.Page, "notes_data", with_extra):
                self.pages[key] = build.Page(self.content, dict(self.facts, pr=self.PR), self.src, self.dir, github_servers=servers).render()
        return self.pages[key]

    CONNECTORS = ("GitHub", "GitHub MCP")

    def run_tray(self, ranges=None, servers=CONNECTORS, extra=("src/A.java",), **scenario):
        """Three notes of src/A.java at lines 3, 5 to 9 and 12 are seeded. By default every line of the file is in the diff."""
        html = self.page({"src/A.java": [[1, 20]]} if ranges is None else ranges, servers, extra)
        r = subprocess.run(["node", os.path.join(HERE, "notes_harness.js")], input=json.dumps({"html": html, "scenario": scenario}),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def mcp(self, sha=None, **server):
        return {"servers": {"GitHub": dict({"sha": self.head if sha is None else sha}, **server)}}

    def posting(self, **scenario):
        return self.run_tray(mcp=self.mcp(), can="writers_only", clicks=[".tr-send"], **scenario)

    @staticmethod
    def writes(out):
        return [(c["tool"], c["input"].get("method")) for c in out["calls"]["mcp"] if c["tool"] in GitHubTrayCase.WRITES]

    def one_note(self):
        return {f"pr-focus-notes:{self.head}": json.dumps([dict(id=1, node="n", path="src/A.java", lang="java", a=3, b=3, body="Rename this.", quote=["int a = 1;"])])}

    def fails(self, tool, nth=None, **error):
        return self.mcp(fails={tool: {"error": error, "nth": nth}})


class GitHubTray(GitHubTrayCase):
    # 1. the label names the destination
    def test_the_button_names_the_pull_request_and_the_count_when_posting_to_github(self):
        self.assertEqual(self.run_tray(mcp=self.mcp(), can="writers_only")["final"]["mode"], "Post 3 notes to PR 106 on GitHub")

    def test_the_button_reads_note_in_the_singular_for_one_note(self):
        out = self.run_tray(mcp=self.mcp(), can="writers_only", store=self.one_note())
        self.assertEqual(out["final"]["mode"], "Post 1 note to PR 106 on GitHub")

    def test_this_page_keeps_its_own_labels(self):
        stored = {self.KEY: "page"}
        self.assertEqual(self.run_tray(mcp=self.mcp(), can="available", store=stored)["final"]["mode"], "Send 3 notes to Claude")
        self.assertEqual(self.run_tray(mcp=self.mcp(), can="writers_only", store=stored)["final"]["mode"], "Post 3 comments")

    # 2. the default and the stored choice
    def test_the_owner_posts_to_this_page_by_default(self):
        out = self.run_tray(mcp=self.mcp(), can="available")["final"]
        self.assertEqual((out["page"]["checked"], out["github"]["checked"], out["mode"]), ("true", "false", "Send 3 notes to Claude"))

    def test_a_viewer_who_is_not_the_owner_posts_to_github_by_default_when_it_is_available(self):
        out = self.run_tray(mcp=self.mcp(), can="writers_only")["final"]
        self.assertEqual((out["page"]["checked"], out["github"]["checked"]), ("false", "true"))

    def test_a_stored_page_choice_wins_over_the_default_of_a_non_owner(self):
        out = self.run_tray(mcp=self.mcp(), can="writers_only", store={self.KEY: "page"})["final"]
        self.assertEqual((out["page"]["checked"], out["github"]["checked"], out["mode"]), ("true", "false", "Post 3 comments"))

    def test_a_stored_github_choice_wins_over_the_default_of_the_owner(self):
        out = self.run_tray(mcp=self.mcp(), can="available", store={self.KEY: "github"})["final"]
        self.assertEqual((out["github"]["checked"], out["mode"]), ("true", "Post 3 notes to PR 106 on GitHub"))

    def test_a_github_choice_stays_when_no_connector_answers_and_the_button_copies_a_gh_command(self):
        out = self.run_tray(mcp=None, can="writers_only", store={self.KEY: "github"})["final"]
        self.assertEqual((out["page"]["checked"], out["github"]["checked"], out["mode"]), ("false", "true", "Copy gh command for 3 notes"))

    def test_an_owner_with_a_github_choice_and_no_connector_is_offered_to_ask_claude_to_post(self):
        out = self.run_tray(mcp=None, can="available", store={self.KEY: "github"})["final"]
        self.assertEqual((out["page"]["checked"], out["github"]["checked"], out["mode"]), ("false", "true", "Ask Claude to post 3 notes to PR 106"))

    def test_clicking_a_destination_selects_and_stores_it(self):
        out = self.run_tray(mcp=self.mcp(), can="available", clicks=[".tr-github"])
        self.assertEqual((out["final"]["github"]["checked"], out["store"][self.KEY]), ("true", "github"))
        out = self.run_tray(mcp=self.mcp(), can="writers_only", clicks=[".tr-page"])
        self.assertEqual((out["final"]["page"]["checked"], out["store"][self.KEY], out["final"]["mode"]), ("true", "page", "Post 3 comments"))

    # 3. the lines a review comment may sit on
    def comments(self, out):
        return [c["input"] for c in out["calls"]["mcp"] if c["tool"] == "add_comment_to_pending_review"]

    def test_a_note_in_the_diff_posts_as_a_line_comment_on_the_head_side(self):
        a = self.comments(self.posting(ranges={"src/A.java": [[1, 20]]}))
        self.assertEqual(a[0], {"owner": "acme", "repo": "widgets", "pullNumber": 106, "path": "src/A.java", "body": "Rename this.",
                                "subjectType": "LINE", "line": 3, "side": "RIGHT"})

    def test_a_note_over_several_lines_posts_with_its_start(self):
        a = self.comments(self.posting())[1]
        self.assertEqual((a["subjectType"], a["startLine"], a["startSide"], a["line"], a["side"]), ("LINE", 5, "RIGHT", 9, "RIGHT"))

    def test_a_note_outside_the_diff_posts_as_a_file_comment_quoting_its_lines(self):
        a = self.comments(self.posting(ranges={"src/A.java": [[1, 9]]}))
        self.assertEqual(a[2]["subjectType"], "FILE")
        self.assertEqual(a[2]["body"], "Missing null check.\n\nLines 12 to 12 of `src/A.java`:\n```java\nreturn a.b();\n```")
        self.assertFalse({"line", "side", "startLine", "startSide"} & set(a[2]))
        self.assertEqual([c["subjectType"] for c in a[:2]], ["LINE", "LINE"])

    def test_a_note_that_spans_a_gap_between_ranges_posts_as_a_file_comment(self):
        a = self.comments(self.posting(ranges={"src/A.java": [[1, 6], [8, 20]]}))
        self.assertEqual([c["subjectType"] for c in a], ["LINE", "FILE", "LINE"])

    def test_a_note_in_a_file_the_diff_does_not_show_posts_as_a_file_comment(self):
        self.assertEqual({c["subjectType"] for c in self.comments(self.posting(ranges={}))}, {"FILE"})

    def test_the_tray_says_how_many_notes_go_as_file_comments(self):
        out = self.run_tray(ranges={"src/A.java": [[1, 9]]}, mcp=self.mcp(), can="writers_only")["final"]
        self.assertEqual((out["filesHidden"], out["files"]), (False, "1 of 3 notes is outside the diff and goes in as a file comment."))
        out = self.run_tray(ranges={}, mcp=self.mcp(), can="writers_only")["final"]
        self.assertEqual(out["files"], "3 of 3 notes are outside the diff and go in as file comments.")

    def test_the_tray_says_nothing_about_file_comments_when_every_note_is_in_the_diff(self):
        self.assertTrue(self.run_tray(mcp=self.mcp(), can="writers_only")["final"]["filesHidden"])

    def test_the_tray_says_nothing_about_file_comments_when_posting_to_this_page(self):
        self.assertTrue(self.run_tray(ranges={}, mcp=self.mcp(), can="available")["final"]["filesHidden"])

    # 4. the calls
    def test_one_pending_review_is_created_on_the_page_head_then_each_note_is_added_then_submitted_as_a_comment(self):
        out = self.posting()
        self.assertEqual(self.writes(out), [("pull_request_review_write", "create")] + [("add_comment_to_pending_review", None)] * 3
                         + [("pull_request_review_write", "submit_pending")])
        calls = [c for c in out["calls"]["mcp"] if c["tool"] in self.WRITES]
        self.assertEqual(calls[0]["input"], {"owner": "acme", "repo": "widgets", "pullNumber": 106, "method": "create", "commitID": self.head})
        self.assertEqual(calls[4]["input"]["event"], "COMMENT")
        self.assertEqual([c["input"]["body"] for c in calls[1:4]], ["Rename this.", "Why a loop?", "Missing null check."])
        self.assertEqual({c["server"] for c in calls}, {"GitHub"})

    def test_a_posted_review_is_linked_and_its_notes_leave_the_tray_and_storage(self):
        full = self.posting()
        final = full["final"]
        self.assertEqual(final["status"], "Posted 3 notes. ")
        self.assertEqual(final["links"], [{"href": "https://github.com/acme/widgets/pull/106#pullrequestreview-9", "target": "_blank",
                                           "rel": "noopener", "text": "View review on GitHub"}])
        self.assertEqual(final["listed"], 0)
        self.assertNotIn(f"pr-focus-notes:{self.head}", full["store"])

    def test_a_review_without_a_url_links_to_the_pull_request_by_its_id_or_plain(self):
        for review, href in (({"id": 77}, "https://github.com/acme/widgets/pull/106#pullrequestreview-77"), ({}, "https://github.com/acme/widgets/pull/106")):
            with self.subTest(review=review):
                out = self.run_tray(mcp=self.mcp(review=review), can="writers_only", clicks=[".tr-send"])
                self.assertEqual([l["href"] for l in out["final"]["links"]], [href])

    # 5. failures and retry
    def test_when_the_second_note_fails_the_unsent_notes_stay_and_the_button_offers_the_remaining(self):
        mcp = self.fails("add_comment_to_pending_review", nth=2, code="rate_limited", message="slow down", retryable=True)
        out = self.run_tray(mcp=mcp, can="writers_only", clicks=[".tr-send"])["final"]
        self.assertEqual((out["listed"], out["mode"]), (2, "Post the remaining 2"))
        self.assertEqual(out["status"], "Could not post to GitHub. slow down GitHub has 1 note in the pending review. Your other notes are kept. You can retry.")

    def test_a_retry_adds_to_the_same_pending_review_and_then_submits_it(self):
        mcp = self.fails("add_comment_to_pending_review", nth=2, code="rate_limited", message="slow down", retryable=True)
        out = self.run_tray(mcp=mcp, can="writers_only", clicks=[".tr-send", ".tr-send"])
        self.assertEqual(self.writes(out), [("pull_request_review_write", "create")] + [("add_comment_to_pending_review", None)] * 4
                         + [("pull_request_review_write", "submit_pending")])
        added = [c["input"]["body"] for c in out["calls"]["mcp"] if c["tool"] == "add_comment_to_pending_review"]
        self.assertEqual(added, ["Rename this.", "Why a loop?", "Why a loop?", "Missing null check."])
        self.assertEqual((out["final"]["status"], out["final"]["listed"]), ("Posted 3 notes. ", 0))

    def test_a_failure_without_the_retryable_flag_does_not_offer_a_retry(self):
        out = self.run_tray(mcp=self.fails("add_comment_to_pending_review", nth=1, code="validation", message="bad line"),
                            can="writers_only", clicks=[".tr-send"])["final"]
        self.assertNotIn("You can retry", out["status"])
        self.assertIn("bad line", out["status"])

    def test_when_the_review_cannot_be_created_nothing_is_sent_and_every_note_is_kept(self):
        out = self.run_tray(mcp=self.fails("pull_request_review_write", nth=1, code="boom", message="no review", retryable=True),
                            can="writers_only", clicks=[".tr-send"])
        self.assertEqual(self.writes(out), [("pull_request_review_write", "create")])
        self.assertEqual((out["final"]["listed"], out["final"]["mode"]), (3, "Post 3 notes to PR 106 on GitHub"))
        self.assertEqual(out["final"]["status"], "Could not post to GitHub. no review Your notes are kept. You can retry.")

    def test_a_refusal_by_the_user_is_reported_as_a_refusal(self):
        out = self.run_tray(mcp=self.fails("pull_request_review_write", nth=1, code="consent_denied", message="x"), can="writers_only", clicks=[".tr-send"])
        self.assertEqual(out["final"]["status"], "Posting to GitHub was refused. Your notes are kept.")

    def test_when_the_submit_fails_the_pending_review_is_submitted_by_the_next_click_without_adding_again(self):
        mcp = self.fails("pull_request_review_write", nth=2, code="boom", message="no submit")
        out = self.run_tray(mcp=mcp, can="writers_only", clicks=[".tr-send"])
        self.assertEqual((out["final"]["mode"], out["final"]["sendDisabled"], out["final"]["listed"]), ("Submit review to PR 106 on GitHub", False, 0))
        self.assertIn("GitHub has 3 notes in the pending review.", out["final"]["status"])
        out = self.run_tray(mcp=mcp, can="writers_only", clicks=[".tr-send", ".tr-send"])
        self.assertEqual(self.writes(out), [("pull_request_review_write", "create")] + [("add_comment_to_pending_review", None)] * 3
                         + [("pull_request_review_write", "submit_pending")] * 2)
        self.assertEqual(out["final"]["status"], "Posted 3 notes. ")

    # 6. no connector answers: the tray offers the gh command (see GhCommand for its content)
    def assert_falls_back(self, out):
        final = out["final"]
        self.assertEqual((final["github"]["disabled"], final["github"]["checked"], final["page"]["checked"], final["ghHidden"]), (False, "true", "false", False))
        self.assertEqual(final["mode"], "Copy gh command for 3 notes")
        self.assertEqual(self.writes(out), [])

    def test_without_a_connector_grant_the_button_copies_a_gh_command(self):
        self.assert_falls_back(self.run_tray(mcp=None, can="writers_only"))

    def test_when_every_declared_connector_rejects_the_button_copies_a_gh_command(self):
        out = self.run_tray(mcp={"servers": {}}, can="writers_only")
        self.assert_falls_back(out)
        self.assertEqual([c["server"] for c in out["calls"]["mcp"]], ["GitHub", "GitHub MCP"])

    def test_when_the_viewer_declines_the_connector_consent_the_button_copies_a_gh_command(self):
        self.assert_falls_back(self.run_tray(mcpDeclined=True, can="writers_only"))

    def test_with_no_declared_connector_the_button_copies_a_gh_command_without_probing(self):
        out = self.run_tray(servers=[], mcp=self.mcp(), can="writers_only")
        self.assert_falls_back(out)
        self.assertEqual(out["calls"]["mcp"], [])

    def test_the_github_option_stays_selectable_without_a_connector(self):
        out = self.run_tray(mcp=None, can="writers_only", clicks=[".tr-github"])
        self.assertEqual((out["final"]["github"]["checked"], out["final"]["mode"], out["store"][self.KEY]), ("true", "Copy gh command for 3 notes", "github"))

    def test_the_github_option_stays_selectable_for_an_owner_without_a_connector_and_asks_claude_to_post(self):
        out = self.run_tray(mcp=None, can="available", clicks=[".tr-github"])
        self.assertEqual((out["final"]["github"]["checked"], out["final"]["mode"], out["store"][self.KEY]), ("true", "Ask Claude to post 3 notes to PR 106", "github"))

    def test_the_gh_line_is_hidden_when_a_connector_answers_and_when_this_page_is_the_destination(self):
        self.assertTrue(self.run_tray(mcp=self.mcp(), can="writers_only")["final"]["ghHidden"])
        self.assertTrue(self.run_tray(mcp=None, can="available")["final"]["ghHidden"])

    def test_the_gh_line_is_hidden_when_there_are_no_notes(self):
        self.assertTrue(self.run_tray(mcp=None, can="writers_only", noNotes=True)["final"]["ghHidden"])

    def test_the_button_reads_note_in_the_singular_for_one_note_in_the_fallback(self):
        self.assertEqual(self.run_tray(mcp=None, can="writers_only", store=self.one_note())["final"]["mode"], "Copy gh command for 1 note")

    def test_the_tray_does_not_warn_of_an_outdated_head_when_no_connector_answered(self):
        self.assertTrue(self.run_tray(mcp=None, can="writers_only")["final"]["outdatedHidden"])

    def test_the_second_declared_connector_is_used_when_the_first_is_not_connected(self):
        out = self.run_tray(mcp={"servers": {"GitHub MCP": {"sha": self.head}}}, can="writers_only", clicks=[".tr-send"])
        self.assertEqual(out["calls"]["mcp"][0]["server"], "GitHub")
        writes = [c["server"] for c in out["calls"]["mcp"] if c["tool"] in self.WRITES]
        self.assertEqual(set(writes), {"GitHub MCP"})
        self.assertEqual(out["final"]["status"], "Posted 3 notes. ")

    def test_named_connectors_are_the_ones_tried(self):
        out = self.run_tray(servers=["Mine"], mcp={"servers": {"Mine": {"sha": self.head}, "GitHub": {"sha": self.head}}}, can="writers_only", clicks=[".tr-send"])
        self.assertEqual({c["server"] for c in out["calls"]["mcp"]}, {"Mine"})

    # 7. an outdated page
    def test_the_tray_warns_when_the_pull_request_head_differs_from_the_page(self):
        out = self.run_tray(mcp=self.mcp(sha="f" * 40), can="writers_only")
        self.assertFalse(out["final"]["outdatedHidden"])

    def test_the_tray_does_not_warn_when_the_head_is_the_same(self):
        self.assertTrue(self.run_tray(mcp=self.mcp(), can="writers_only")["final"]["outdatedHidden"])

    def test_the_tray_does_not_warn_when_this_page_is_the_destination(self):
        self.assertTrue(self.run_tray(mcp=self.mcp(sha="f" * 40), can="writers_only", store={self.KEY: "page"})["final"]["outdatedHidden"])

    def test_posting_to_an_outdated_pull_request_still_goes_to_the_head_of_the_page(self):
        out = self.run_tray(mcp=self.mcp(sha="f" * 40), can="writers_only", clicks=[".tr-send"])
        create = next(c for c in out["calls"]["mcp"] if c["input"].get("method") == "create")
        self.assertEqual(create["input"]["commitID"], self.head)
        self.assertEqual(out["final"]["status"], "Posted 3 notes. ")

    # 8. the connector's answer is never markup
    def test_a_review_url_that_is_not_https_is_not_linked(self):
        for url in ("javascript:alert(1)", "http://evil.example/x", "<img src=x onerror=alert(1)>"):
            with self.subTest(url=url):
                out = self.run_tray(mcp=self.mcp(review={"html_url": url, "id": 5}), can="writers_only", clicks=[".tr-send"])
                self.assertEqual([l["href"] for l in out["final"]["links"]], ["https://github.com/acme/widgets/pull/106#pullrequestreview-5"])
                self.assertFalse([m for m in out["markup"] if url in m])

    def test_an_error_message_from_the_connector_is_shown_as_text_and_not_as_markup(self):
        evil = "<img src=x onerror=alert(1)>"
        out = self.run_tray(mcp=self.fails("pull_request_review_write", nth=1, code="boom", message=evil), can="writers_only", clicks=[".tr-send"])
        self.assertIn(evil, out["final"]["status"])
        self.assertFalse([m for m in out["markup"] if "onerror" in m])


    # 7. the owner without a connector asks Claude to post the same review
    def ask(self, notes=None, **scenario):
        store = {self.KEY: "github"}
        if notes is not None:
            store[f"pr-focus-notes:{self.head}"] = json.dumps(notes)
        return self.run_tray(mcp=None, can="available", store=store, clicks=[".tr-send"], **scenario)

    @staticmethod
    def big_notes():
        """Notes whose review JSON is far over one message."""
        return [dict(id=i, node="n", path="src/A.java", lang="java", a=3, b=3, body=f"{i} " + "x" * 900, quote=["int a = 1;"]) for i in range(1, 9)]

    def assert_ask_kept_the_notes(self, out, count, code):
        self.assertEqual((out["final"]["listed"], out["final"]["copyHidden"]), (count, False))
        self.assertIn(f"pr-focus-notes:{self.head}", out["store"])
        self.assertEqual(out["final"]["status"], f"Not sent ({code}). Your notes are kept. Retry, or copy the gh command.")
        self.assertEqual(out["banner"]["state"], "failed")

    @staticmethod
    def review_of(message):
        return json.loads(message.split("--input -:\n", 1)[1])

    def test_the_owner_asking_claude_to_post_sends_one_message_with_the_gh_commands_review_and_copies_nothing(self):
        out = self.ask()
        self.assertEqual(len(out["calls"]["sends"]), 1)
        message = out["calls"]["sends"][0]["text"]
        self.assertNotIn("part 1 of", message)
        copied = GhCommand.parse(self.run_tray(mcp=None, can="writers_only", clicks=[".tr-send"])["read"]["clipboard"][0])[3]
        self.assertEqual(self.review_of(message), copied)
        self.assertEqual(self.review_of(message)["commit_id"], self.head)
        self.assertEqual(out["read"]["clipboard"], [])
        self.assertEqual(self.writes(out), [])

    def test_the_notes_leave_the_tray_after_the_ask_and_the_gh_line_stays_hidden(self):
        full = self.ask()
        self.assertEqual((full["final"]["listed"], full["final"]["ghHidden"]), (0, True))
        self.assertNotIn(f"pr-focus-notes:{self.head}", full["store"])

    def test_the_ask_banner_says_sent_with_the_time_and_never_done(self):
        banner = self.ask()["banner"]
        self.assertEqual(banner["state"], "sent")
        self.assertRegex(banner["text"], r"^Asked Claude to post 3 notes to PR 106\. Sent at \d{1,2}:\d{2}[^.]*\.$")
        self.assertNotIn("done", banner["text"].lower())

    def test_a_failed_ask_keeps_the_notes_shows_failed_and_copies_nothing(self):
        out = self.ask(sendFails=True)
        self.assertEqual((out["final"]["listed"], out["final"]["copyHidden"]), (3, False))
        self.assertIn(f"pr-focus-notes:{self.head}", out["store"])
        self.assertEqual((out["banner"]["state"], out["banner"]["text"]), ("failed", "Could not reach Claude. Your notes are kept."))
        self.assertTrue(out["final"]["status"].startswith("Not sent"))
        self.assertEqual(out["read"]["clipboard"], [])

    def test_a_batch_over_the_message_limit_goes_as_parts_that_together_hold_every_note_once(self):
        notes = self.big_notes()
        out = self.ask(notes)
        messages = [m["text"] for m in out["calls"]["sends"]]
        n = len(messages)
        self.assertGreater(n, 1)
        for i, m in enumerate(messages, 1):
            self.assertIn(f"(part {i} of {n}: collect every part, then post once after the last)", m)
            self.assertLessEqual(len(m.encode("utf-8")), 3600)
        bodies = [c["body"] for m in messages for c in self.review_of(m)["comments"]]
        self.assertEqual(bodies, [x["body"] for x in notes])
        self.assertEqual(out["banner"]["state"], "sent")
        self.assertEqual(out["final"]["listed"], 0)

    def test_the_ask_is_anchored_on_the_row_of_its_first_note(self):
        notes = [dict(id=i, node="n", path="src/A.java", lang="java", a=line, b=line, body="Why?", quote=["x"]) for i, line in ((1, 12), (2, 3))]
        sends = self.ask(notes)["calls"]["sends"]
        self.assertEqual(sends, [{"anchor": {"path": "dom:11", "x": 0, "y": 0}, "text": mock.ANY}])

    def test_later_parts_of_the_ask_go_to_the_thread_the_first_part_opened(self):
        sends = self.ask(self.big_notes())["calls"]["sends"]
        self.assertGreater(len(sends), 2)
        self.assertEqual(sends[0], {"anchor": {"path": "dom:2", "x": 0, "y": 0}, "text": mock.ANY})
        self.assertEqual(sends[1:], [{"threadId": "thread-1", "text": mock.ANY}] * (len(sends) - 1))

    def test_an_ask_that_cannot_be_anchored_sends_nothing_keeps_the_notes_and_names_the_code(self):
        out = self.ask(anchorFails="detached")
        self.assertEqual(out["calls"]["sends"], [])
        self.assert_ask_kept_the_notes(out, 3, "detached")

    def test_a_later_part_that_fails_keeps_every_note_and_names_the_code(self):
        out = self.ask(self.big_notes(), sendFailsAt={"2": "rate_limited"})
        self.assertEqual(len(out["calls"]["sends"]), 2)
        self.assert_ask_kept_the_notes(out, 8, "rate_limited")

    def test_a_batch_under_the_limit_is_not_split(self):
        self.assertEqual(len(self.ask()["calls"]["sends"]), 1)

    def test_a_viewer_who_is_not_the_owner_or_cannot_reach_claude_still_copies_and_sends_nothing(self):
        for scenario in ({"can": "writers_only"}, {"can": "off"}, {"noComments": True}, {"can": "off", "protocol": "file:"}):
            with self.subTest(scenario=scenario):
                out = self.run_tray(mcp=None, store={self.KEY: "github"}, clicks=[".tr-send"], **scenario)
                self.assertEqual(len(out["read"]["clipboard"]), 1)
                self.assertEqual(out["calls"]["sends"], [])
                self.assertEqual((out["final"]["listed"], out["final"]["mode"]), (3, "Copy gh command for 3 notes"))
                self.assertIsNone(out["banner"]["state"])


class SharedEditor(GitHubTrayCase):
    """An editor of the artifact whom the runtime's `user` says is not the owner."""
    NOT_OWNER = {"notOwner": True}

    def test_in_the_github_tray_without_a_connector_the_button_copies_the_gh_command_and_sends_nothing(self):
        out = self.run_tray(mcp=None, can="available", store={self.KEY: "github"}, clicks=[".tr-send"], **self.NOT_OWNER)
        self.assertEqual(out["initial"]["mode"], "Copy gh command for 3 notes")
        self.assertEqual(len(out["read"]["clipboard"]), 1)
        GhCommand.parse(out["read"]["clipboard"][0])
        self.assertEqual(out["calls"]["sends"], [])
        self.assertIsNone(out["banner"]["state"])

    def test_the_default_destination_is_github_when_no_choice_is_stored(self):
        out = self.run_tray(mcp=None, can="available", **self.NOT_OWNER)["final"]
        self.assertEqual((out["page"]["checked"], out["github"]["checked"], out["mode"]), ("false", "true", "Copy gh command for 3 notes"))

    def test_the_default_destination_is_github_with_a_connector_too(self):
        out = self.run_tray(mcp=self.mcp(), can="available", **self.NOT_OWNER)["final"]
        self.assertEqual((out["page"]["checked"], out["github"]["checked"], out["mode"]), ("false", "true", "Post 3 notes to PR 106 on GitHub"))

    def test_the_read_click_copies_the_command_and_sends_nothing(self):
        out = self.run_tray(mcp=None, can="available", readClick=True, **self.NOT_OWNER)
        self.assertEqual(out["read"]["clipboard"], ["/pr-read acme/widgets#106"])
        self.assertEqual(out["calls"]["sends"], [])
        self.assertIsNone(out["banner"]["state"])

    def test_the_read_click_says_that_only_the_owner_records_the_read(self):
        out = self.run_tray(mcp=None, can="available", readClick=True, **self.NOT_OWNER)
        self.assertEqual(
            out["read"]["status"],
            "Copied /pr-read acme/widgets#106, since only the page owner\u2019s click records the read. "
            "Paste it into a session with Claude, which asks once before it records the read.")

    def test_the_notes_of_this_page_still_go_to_claude_one_by_one(self):
        out = self.run_tray(mcp=None, can="available", store={self.KEY: "page"}, clicks=[".tr-send"], **self.NOT_OWNER)
        self.assertEqual(out["initial"]["mode"], "Send 3 notes to Claude")
        self.assertEqual(len(out["calls"]["sends"]), 3)
        self.assertTrue(out["calls"]["sends"][0]["text"].startswith("Reviewer line note 1 of 3"))


class EditorWhoseOwnerIsUnknown(GitHubTrayCase):
    """A view that serves no `user`, or whose `user` throws, cannot tell the owner from another editor, so it acts as the owner and the session checks the comment's author."""
    UNKNOWN = ({"noUser": True}, {"userThrows": True})

    def test_the_default_destination_is_this_page(self):
        for scenario in self.UNKNOWN:
            with self.subTest(scenario=scenario):
                out = self.run_tray(mcp=None, can="available", **scenario)["final"]
                self.assertEqual((out["page"]["checked"], out["github"]["checked"], out["mode"]), ("true", "false", "Send 3 notes to Claude"))

    def test_in_the_github_tray_without_a_connector_the_button_asks_claude_to_post(self):
        for scenario in self.UNKNOWN:
            with self.subTest(scenario=scenario):
                out = self.run_tray(mcp=None, can="available", store={self.KEY: "github"}, clicks=[".tr-send"], **scenario)
                self.assertEqual(out["initial"]["mode"], "Ask Claude to post 3 notes to PR 106")
                self.assertEqual(len(out["calls"]["sends"]), 1)
                self.assertIn("--input -:", out["calls"]["sends"][0]["text"])
                self.assertEqual(out["read"]["clipboard"], [])

    def test_the_read_click_sends_the_read_and_copies_nothing(self):
        for scenario in self.UNKNOWN:
            with self.subTest(scenario=scenario):
                out = self.run_tray(mcp=None, can="available", readClick=True, **scenario)
                self.assertEqual(out["calls"]["sends"], [{"anchor": {"path": "el:read-btn", "x": 0, "y": 0}, "text": f"I have read #106 at {self.head[:9]}"}])
                self.assertEqual(out["read"]["clipboard"], [])


class ReadClickFallbackReason(GitHubTrayCase):
    COMMAND = "/pr-read acme/widgets#106"
    PASTE = "Paste it into a session with Claude, which asks once before it records the read."

    def test_the_status_names_that_the_view_cannot_send_to_claude(self):
        out = self.run_tray(mcp=None, can="off", readClick=True)
        self.assertEqual(out["read"]["status"], f"Copied {self.COMMAND}, since this view can't send to Claude (off). {self.PASTE}")

    def test_the_status_names_that_sending_failed(self):
        out = self.run_tray(mcp=None, can="available", readClick=True, sendFails=True)
        self.assertEqual(out["read"]["clipboard"], [self.COMMAND])
        self.assertEqual(out["read"]["status"], f"Copied {self.COMMAND}, since Claude could not be reached. {self.PASTE}")

    def test_the_status_names_the_code_of_the_rejection(self):
        out = self.run_tray(mcp=None, can="available", readClick=True, sendFails="claude_unavailable")
        self.assertEqual(out["read"]["clipboard"], [self.COMMAND])
        self.assertEqual(out["read"]["status"], f"Copied {self.COMMAND}, since Claude could not be reached (claude_unavailable). {self.PASTE}")

    def test_the_status_without_a_clipboard_names_the_code_of_the_rejection(self):
        out = self.run_tray(mcp=None, can="available", readClick=True, clipboard="fail", sendFails="claude_unavailable")
        self.assertEqual(out["read"]["clipboard"], [])
        self.assertEqual(out["read"]["status"], f"Run {self.COMMAND} in a session with Claude, since Claude could not be reached (claude_unavailable).")

    def test_the_status_ignores_a_code_that_is_not_a_string(self):
        for code in (503, ["x"], {"a": 1}):
            with self.subTest(code=code):
                out = self.run_tray(mcp=None, can="available", readClick=True, sendFails=code)
                self.assertEqual(out["read"]["status"], f"Copied {self.COMMAND}, since Claude could not be reached. {self.PASTE}")

    def test_the_status_without_a_clipboard_names_the_reason_too(self):
        cases = (
            ({"can": "off"}, "this view can't send to Claude (off)"),
            ({"can": "available", "notOwner": True}, "only the page owner\u2019s click records the read"),
            ({"can": "available", "sendFails": True}, "Claude could not be reached"),
        )
        for scenario, why in cases:
            with self.subTest(scenario=scenario):
                out = self.run_tray(mcp=None, readClick=True, clipboard="fail", **scenario)
                self.assertEqual(out["read"]["clipboard"], [])
                self.assertEqual(out["read"]["status"], f"Run {self.COMMAND} in a session with Claude, since {why}.")


class GhCommand(GitHubTrayCase):
    """The gh command the tray copies when no connector answers. Its heredoc is parsed back here, the command is never run."""
    WORD = "PRFOCUS_JSON"

    def copy(self, notes=None, ranges=None, **scenario):
        store = scenario.pop("store", None)
        if notes is not None:
            store = {f"pr-focus-notes:{self.head}": json.dumps(notes)}
        out = self.run_tray(ranges=ranges, mcp=scenario.pop("mcp", None), can="writers_only", clicks=[".tr-send"], store=store, **scenario)
        return out

    @staticmethod
    def parse(text):
        """Returns (command line, delimiter, body lines, parsed JSON) of a `gh api ... <<'WORD'` command."""
        lines = text.split("\n")
        m = re.fullmatch(r"(gh api repos/acme/widgets/pulls/106/reviews --method POST --input - )<<'([A-Z_]+)'", lines[0])
        assert m, lines[0]
        word = m.group(2)
        end = lines.index(word)
        assert lines[end + 1:] == [""], lines[end + 1:]
        body = lines[1:end]
        return lines[0], word, body, json.loads("\n".join(body))

    def note(self, id, a, b, body, quote, path="src/A.java"):
        return dict(id=id, node="n", path=path, lang="java", a=a, b=b, body=body, quote=quote)

    def test_the_command_posts_one_comment_review_on_the_head_of_the_page(self):
        out = self.copy()
        text = out["read"]["clipboard"][0]
        _, word, _, data = self.parse(text)
        self.assertEqual(word, self.WORD)
        self.assertEqual((data["commit_id"], data["event"], len(data["comments"])), (self.head, "COMMENT", 3))
        self.assertEqual(set(data), {"commit_id", "event", "comments"})

    def test_a_single_line_note_is_a_line_comment_and_a_range_adds_its_start(self):
        data = self.parse(self.copy()["read"]["clipboard"][0])[3]
        self.assertEqual(data["comments"][0], {"path": "src/A.java", "body": "Rename this.", "line": 3, "side": "RIGHT"})
        self.assertEqual(data["comments"][1], {"path": "src/A.java", "body": "Why a loop?", "line": 9, "side": "RIGHT", "start_line": 5, "start_side": "RIGHT"})

    def test_a_note_outside_the_diff_is_a_file_comment_quoting_its_lines(self):
        data = self.parse(self.copy(ranges={"src/A.java": [[1, 9]]})["read"]["clipboard"][0])[3]
        self.assertEqual(data["comments"][2], {"path": "src/A.java", "subject_type": "file",
                                               "body": "Missing null check.\n\nLines 12 to 12 of `src/A.java`:\n```java\nreturn a.b();\n```"})
        self.assertEqual([("line" in c, "subject_type" in c) for c in data["comments"]], [(True, False), (True, False), (False, True)])

    def test_a_note_with_shell_metacharacters_comes_back_unchanged_from_the_heredoc(self):
        body = 'He said "hi" \\ it costs $5, $HOME, `rm -rf x`, $(id)\nsecond line\n\n  indented \'single\''
        out = self.copy(notes=[self.note(1, 3, 3, body, ["int a = 1;"])])
        text = out["read"]["clipboard"][0]
        _, word, lines, data = self.parse(text)
        self.assertEqual(data["comments"][0]["body"], body)
        self.assertEqual(word, self.WORD)
        self.assertNotIn(word, lines)

    def test_the_delimiter_changes_when_a_note_contains_it(self):
        for body, expected in ((self.WORD, self.WORD + "_X"), (f"x {self.WORD} {self.WORD}_X y", self.WORD + "_X_X")):
            with self.subTest(body=body):
                text = self.copy(notes=[self.note(1, 3, 3, body, ["int a = 1;"])])["read"]["clipboard"][0]
                _, word, lines, data = self.parse(text)
                self.assertEqual(word, expected)
                self.assertNotIn(word, lines)
                self.assertEqual(data["comments"][0]["body"], body)

    def test_a_note_that_is_a_line_of_its_own_equal_to_the_delimiter_cannot_end_the_heredoc_early(self):
        body = f"before\n{self.WORD}\nafter"
        text = self.copy(notes=[self.note(1, 3, 3, body, ["int a = 1;"])])["read"]["clipboard"][0]
        _, word, lines, data = self.parse(text)
        self.assertNotEqual(word, self.WORD)
        self.assertNotIn(word, lines)
        self.assertEqual(data["comments"][0]["body"], body)

    def test_copying_posts_nothing_and_keeps_the_notes(self):
        out = self.copy()
        final = out["final"]
        self.assertEqual(len(out["read"]["clipboard"]), 1)
        self.assertEqual((final["listed"], final["mode"], final["promptHidden"]), (3, "Copy gh command for 3 notes", True))
        self.assertIn(f"pr-focus-notes:{self.head}", out["store"])
        self.assertEqual(out["calls"]["mcp"], [])
        self.assertEqual(out["calls"]["creates"], [])
        self.assertEqual(final["status"], "Copied the gh command for 3 notes. Nothing is posted until you run it.")

    def test_a_refused_clipboard_shows_the_command_in_a_text_box(self):
        for clipboard in ("fail", "none"):
            with self.subTest(clipboard=clipboard):
                out = self.copy(clipboard=clipboard)
                final = out["final"]
                self.assertFalse(final["promptHidden"])
                self.assertEqual(final["status"], "The browser would not copy it. The command is selected, copy it by hand.")
                self.assertEqual(out["read"]["clipboard"], [])
                self.assertEqual(final["listed"], 3)
                self.assertEqual(self.parse(final["promptValue"])[3]["commit_id"], self.head)

    def test_when_a_connector_answers_the_notes_are_posted_and_no_command_is_copied(self):
        out = self.posting()
        self.assertEqual(out["read"]["clipboard"], [])
        self.assertEqual(self.writes(out)[-1], ("pull_request_review_write", "submit_pending"))
        self.assertTrue(out["final"]["ghHidden"])

    def test_the_second_connector_answering_still_posts(self):
        out = self.run_tray(mcp={"servers": {"GitHub MCP": {"sha": self.head}}}, can="writers_only", clicks=[".tr-send"])
        self.assertEqual(out["read"]["clipboard"], [])
        self.assertEqual(out["final"]["status"], "Posted 3 notes. ")


class TestedByPayload(unittest.TestCase):
    """The `tests` of each look and the test sites in the page data, built from the layered fixture plus test files."""
    SERVICE = "src/main/java/com/acme/shop/service/OrderService.java"
    CONTROLLER = "src/main/java/com/acme/shop/controller/OrderController.java"
    UNIT = "src/test/java/com/acme/shop/service/OrderServiceTest.java"
    API = "src/test/java/com/acme/shop/controller/OrderControllerApiTest.java"
    UNIT_TEXT = ("package com.acme.shop.service;\n\npublic class OrderServiceTest {\n    OrderService orderService;\n\n    @Test\n    void cancelsAnOrder() {\n"
                 "        orderService.cancelOrder(\"1\");\n    }\n}\n")
    API_TEXT = ("package com.acme.shop.controller;\n\nimport io.restassured.RestAssured;\n\npublic class OrderControllerApiTest {\n    OrderController controller;\n\n"
                "    @Test\n    void deletes() {\n    }\n}\n")

    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        shutil.copytree(os.path.join(FIXTURES, "layered-java"), self.root.name, dirs_exist_ok=True)
        self.write(self.UNIT, self.UNIT_TEXT)
        self.write(self.API, self.API_TEXT)

    def write(self, path, text):
        full = os.path.join(self.root.name, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(text)

    def data(self, mutate=None):
        with open(os.path.join(self.root.name, "content.json")) as fh:
            c = json.load(fh)
        if mutate:
            mutate(c)
        src = DirSource(self.root.name)
        html = build.Page(c, facts.compute(src), src, self.root.name).render()
        blob = next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if t.strip().startswith("{"))
        return json.loads(blob)

    @staticmethod
    def look(c, node, i=0):
        return next(n for n in c["nodes"] if n["id"] == node)["looks"][i]

    def test_a_service_function_gets_its_direct_unit_test_and_the_site_of_that_test(self):
        d = self.data()
        t = d["nodes"]["service"]["look"][0]["tests"]
        self.assertEqual((t["total"], t["more"], t["counts"], t["entry"]), (1, 0, {"unit": 1}, False))
        [[sid, group, via]] = t["items"]
        self.assertEqual((group, via), ("direct", None))
        site = d["sites"][sid]
        self.assertTrue(sid.startswith("t"))
        self.assertEqual((site["kind"], site["level"], site["name"], site["cls"], site["path"]), ("test", "unit", "cancelsAnOrder", "OrderServiceTest", self.UNIT))

    def test_the_test_site_has_no_callers_and_no_entry_since_a_test_shows_its_own_code_only(self):
        d = self.data()
        site = d["sites"][d["nodes"]["service"]["look"][0]["tests"]["items"][0][0]]
        self.assertEqual((site["calls"], site["entry"]), ([], None))
        self.assertIn("cancelOrder", site["text"])

    def test_an_entry_point_card_has_a_tested_by_section_with_its_api_test_file_and_no_called_from(self):
        def block(c):
            self.look(c, "controller")["code"] = {"block": "public Order delete"}
        d = self.data(block)
        look = d["nodes"]["controller"]["look"][0]
        self.assertEqual(look["calls"], [])
        t = look["tests"]
        self.assertEqual((t["entry"], t["total"], [g for _, g, _ in t["items"]]), (True, 1, ["controller"]))
        self.assertEqual((d["sites"][t["items"][0][0]]["kind"], d["sites"][t["items"][0][0]]["level"]), ("file", "api"))

    def test_the_service_card_lists_a_test_of_its_endpoint_through_it_and_the_controller_group_stays_off(self):
        self.write("src/test/java/com/acme/shop/controller/OrderControllerTest.java",
                   "package com.acme.shop.controller;\n\npublic class OrderControllerTest {\n    OrderController controller;\n\n    @Test\n    void deletes() {\n"
                   "        controller.delete(\"1\");\n    }\n}\n")
        t = self.data()["nodes"]["service"]["look"][0]["tests"]
        self.assertEqual(sorted((g, via) for _, g, via in t["items"]), [("direct", None), ("through", "OrderController.delete")])
        self.assertFalse(t["entry"])

    def test_an_entry_point_with_no_api_test_has_no_tests_and_the_entry_flag_for_its_empty_state(self):
        os.remove(os.path.join(self.root.name, self.API))
        def block(c):
            self.look(c, "controller")["code"] = {"block": "public Order delete"}
        t = self.data(block)["nodes"]["controller"]["look"][0]["tests"]
        self.assertEqual((t["items"], t["total"], t["entry"]), ([], 0, True))

    def test_a_function_no_test_names_has_an_empty_tests_entry_without_the_entry_flag(self):
        os.remove(os.path.join(self.root.name, self.UNIT))
        t = self.data()["nodes"]["service"]["look"][0]["tests"]
        self.assertEqual((t["items"], t["total"], t["entry"]), ([], 0, False))

    def test_callers_false_leaves_the_card_without_tests(self):
        def off(c):
            self.look(c, "service")["callers"] = False
        d = self.data(off)
        self.assertIsNone(d["nodes"]["service"]["look"][0]["tests"])
        self.assertEqual([k for k in d["sites"] if k.startswith("t")], [])

    def test_an_excerpt_that_opens_on_a_class_has_no_tests_section(self):
        def on_class(c):
            look = self.look(c, "service")
            look["code"] = {"block": "public class OrderService"}
            del look["callers"]
        d = self.data(on_class)
        self.assertIsNone(d["nodes"]["service"]["look"][0]["tests"])

    def test_a_test_shown_on_two_cards_is_stored_once_in_the_sites_and_both_cards_point_at_it(self):
        def twice(c):
            node = next(n for n in c["nodes"] if n["id"] == "service")
            node["looks"].append(dict(node["looks"][0], title="Cancel order again"))
        d = self.data(twice)
        a, b = (l["tests"]["items"][0][0] for l in d["nodes"]["service"]["look"])
        self.assertEqual(a, b)
        self.assertEqual([k for k in d["sites"] if k.startswith("t")], [a])

    def test_only_the_tests_a_card_shows_are_in_the_sites(self):
        for i in range(10):
            self.write(f"src/test/java/com/acme/shop/service/More{i}Test.java",
                       f"package com.acme.shop.service;\n\npublic class More{i}Test {{\n    OrderService orderService;\n\n    @Test\n    void t{i}() {{\n"
                       "        orderService.cancelOrder(\"1\");\n    }\n}\n")
        d = self.data()
        t = d["nodes"]["service"]["look"][0]["tests"]
        self.assertEqual((t["total"], t["more"] + len(t["items"])), (11, 11))
        self.assertGreater(t["more"], 0)
        self.assertEqual(sorted(k for k in d["sites"] if k.startswith("t")), sorted(k for k, _, _ in t["items"]))

    def test_the_map_explanation_says_what_tested_by_lists_and_that_it_is_found_by_name(self):
        self.assertIn("\"Tested by\" lists the tests that name the function", build.MAP_HOW)
        self.assertIn("found by name", build.MAP_HOW)
        self.assertIn("is listed only when marked \"named by the reader\"", build.MAP_HOW)


class NamedTestsFixture(unittest.TestCase):
    """The layered fixture plus a test that reaches the service over HTTP, so no test names the service's function."""
    FOLDER = "src/test/java/com/acme/shop/controller/"
    HTTP, KOTLIN, PYTHON = FOLDER + "OrderHttpTest.java", FOLDER + "InvoiceHttpTest.kt", "tests/test_widgets.py"
    TS = "src/test/ts/widgets.test.ts"
    SERVICE = TestedByPayload.SERVICE
    write, look, data = TestedByPayload.write, staticmethod(TestedByPayload.look), TestedByPayload.data
    FILES = {
        HTTP: ("package com.acme.shop.controller;\n\nimport io.restassured.RestAssured;\n\npublic class OrderHttpTest {\n"
               "    @Test\n    void cancelsOverHttp() {\n        delete(\"/orders/1\");\n    }\n\n"
               "    void deleteOrder() {\n    }\n\n"
               "    @Nested\n    class Paid {\n        @Test\n        void refuses() {\n        }\n    }\n\n"
               "    @Nested\n    class Unpaid {\n        @Test\n        void refuses() {\n        }\n    }\n}\n"),
        KOTLIN: "package com.acme.shop.controller\n\nclass InvoiceHttpTest {\n    @Test\n    fun `rejects an unknown invoice`() {\n    }\n}\n",
        PYTHON: "def test_widget_is_gone():\n    pass\n\n\ndef make_widget():\n    pass\n",
        TS: "test('widgets', () => {});\n",
    }

    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        shutil.copytree(os.path.join(FIXTURES, "layered-java"), self.root.name, dirs_exist_ok=True)
        for path, text in self.FILES.items():
            self.write(path, text)

    def naming(self, *entries, node="service", **look):
        """A content mutation that names these tests on the node's first look."""
        def mutate(c):
            self.look(c, node).update(named_tests=list(entries), **look)
        return mutate

    def entry(self, method="cancelsOverHttp", path=None, **extra):
        return dict(path=path or self.HTTP, method=method, **extra)


class NamedTestsChecks(NamedTestsFixture):
    """What validate refuses and accepts under a look's `named_tests`."""

    def errors(self, *entries):
        with open(os.path.join(self.root.name, "content.json")) as fh:
            c = json.load(fh)
        self.naming(*entries)(c)
        src = DirSource(self.root.name)
        return validate.check(c, facts.compute(src), src, self.root.name)[0]

    def refused(self, entry, message):
        self.assertEqual(self.errors(entry), [f"nodes service look[0] named_tests: {message}"])

    def test_a_java_a_kotlin_and_a_python_test_method_are_accepted(self):
        self.assertEqual(self.errors(self.entry(how="over HTTP"), self.entry("rejects an unknown invoice", self.KOTLIN),
                                     self.entry("test_widget_is_gone", self.PYTHON)), [])

    def test_a_backticked_kotlin_name_is_accepted(self):
        self.assertEqual(self.errors(self.entry("`rejects an unknown invoice`", self.KOTLIN)), [])

    def test_a_file_that_is_not_at_the_head_is_refused(self):
        self.refused(self.entry(path=self.FOLDER + "GoneTest.java"), f"{self.FOLDER}GoneTest.java is not at the head")

    def test_a_file_that_is_not_a_test_file_is_refused(self):
        self.refused(self.entry("cancelOrder", self.SERVICE), f"{self.SERVICE} is not a Kotlin, Java or Python test file")

    def test_a_typescript_test_file_is_refused(self):
        self.refused(self.entry("widgets", self.TS), f"{self.TS} is not a Kotlin, Java or Python test file")

    def test_an_unknown_method_is_refused(self):
        self.refused(self.entry("cancelsTwice"), f"{self.HTTP} has no test method 'cancelsTwice'")

    def test_a_helper_that_is_not_a_test_method_is_refused(self):
        self.refused(self.entry("deleteOrder"), f"{self.HTTP} has no test method 'deleteOrder'")
        self.refused(self.entry("make_widget", self.PYTHON), f"{self.PYTHON} has no test method 'make_widget'")

    def test_a_name_that_two_test_methods_share_is_refused_with_their_lines(self):
        self.refused(self.entry("refuses"), f"{self.HTTP} has 2 test methods 'refuses', at lines 17, 24. Add `line` with one of them")

    def test_line_picks_one_of_the_methods_that_share_a_name(self):
        self.assertEqual(self.errors(self.entry("refuses", line=24)), [])

    def test_a_line_that_is_not_the_line_of_that_method_is_refused(self):
        self.refused(self.entry(line=8), f"{self.HTTP} has no test method 'cancelsOverHttp' at line 8")

    def test_an_unknown_key_a_missing_or_blank_field_and_a_non_object_entry_are_refused(self):
        bad = {"unknown key": dict(self.entry(), why="x"), "no method": dict(path=self.HTTP), "no path": dict(method="cancelsOverHttp"),
               "blank method": self.entry(" "), "path not a string": dict(path=1, method="cancelsOverHttp"), "a string": self.HTTP}
        for name, entry in bad.items():
            with self.subTest(name):
                self.refused(entry, "each entry is {path, method}, with an optional line and how")

    def test_named_tests_that_are_not_a_list_are_refused(self):
        with open(os.path.join(self.root.name, "content.json")) as fh:
            c = json.load(fh)
        src = DirSource(self.root.name)
        f = facts.compute(src)
        for value in (None, 5, {}, "x", self.entry()):
            with self.subTest(value=value):
                self.look(c, "service")["named_tests"] = value
                self.assertEqual(validate.check(c, f, src, self.root.name)[0], ["nodes service look[0] named_tests: is a list"])

    def test_a_how_that_is_not_a_string_is_refused(self):
        for how in (5, None, ["over HTTP"]):
            with self.subTest(how=how):
                self.refused(self.entry(how=how), "each entry is {path, method}, with an optional line and how")

    def test_a_path_that_is_not_written_plainly_is_refused(self):
        for path in ("./" + self.HTTP, self.HTTP.replace("/test/", "/test/../test/"), self.HTTP.replace("/test/", "//test/")):
            with self.subTest(path=path):
                self.refused(self.entry(path=path), f"{path} is not at the head")


class NamedTestsPayload(NamedTestsFixture):
    """`named_tests` in the built page data."""

    def card_tests(self, d, node="service", i=0):
        return d["nodes"][node]["look"][i]["tests"]

    def test_a_card_whose_function_no_test_names_lists_the_named_test_with_its_whole_method(self):
        d = self.data(self.naming(self.entry(how="over HTTP")))
        t = self.card_tests(d)
        [[sid, group, how]] = t["items"]
        self.assertEqual((group, how, t["total"], t["more"], t["counts"]), ("named", "over HTTP", 1, 0, {"api": 1}))
        site = d["sites"][sid]
        self.assertEqual((site["name"], site["cls"], site["path"], site["lines"], site["calls"]), ("cancelsOverHttp", "OrderHttpTest", self.HTTP, [], []))
        method = d["methods"][site["whole"]]
        self.assertEqual((method["start"], method["n"]), (6, 4))
        self.assertIn('delete("/orders/1")', method["text"])

    def test_callers_false_still_lists_the_named_tests_and_runs_no_scan(self):
        self.write(TestedByPayload.UNIT, TestedByPayload.UNIT_TEXT)
        d = self.data(self.naming(self.entry(), callers=False))
        t = self.card_tests(d)
        self.assertEqual(([g for _, g, _ in t["items"]], t["total"]), (["named"], 1))

    def test_an_excerpt_that_opens_on_no_function_still_lists_the_named_tests(self):
        def on_class(c):
            look = self.look(c, "service")
            del look["callers"]
            look.update(code={"block": "public class OrderService"}, named_tests=[self.entry()])
        t = self.card_tests(self.data(on_class))
        self.assertEqual(([g for _, g, _ in t["items"]], t["entry"]), (["named"], False))

    def test_named_tests_alone_are_built_when_no_look_scans(self):
        def only_named(c):
            for node in c["nodes"]:
                for look in node["looks"]:
                    look["callers"] = False
            self.look(c, "service")["named_tests"] = [self.entry()]
        d = self.data(only_named)
        self.assertEqual(self.card_tests(d)["total"], 1)

    def test_the_same_named_test_on_two_cards_is_stored_once(self):
        def twice(c):
            node = next(n for n in c["nodes"] if n["id"] == "service")
            node["looks"][0]["named_tests"] = [self.entry()]
            node["looks"].append(dict(node["looks"][0], title="Cancel order again"))
        d = self.data(twice)
        a, b = (self.card_tests(d, i=i)["items"][0][0] for i in (0, 1))
        self.assertEqual(a, b)
        self.assertEqual([k for k in d["sites"] if k.startswith("t")], [a])
        self.assertEqual(len(d["methods"]), 1)

    def test_a_long_named_test_embeds_its_method_up_to_the_cap_and_links_the_rest(self):
        body = "".join(f"        int v{i} = {i};\n" for i in range(150))
        self.write(self.HTTP, f"public class OrderHttpTest {{\n    @Test\n    void cancelsOverHttp() {{\n{body}    }}\n}}\n")
        d = self.data(self.naming(self.entry()))
        method = d["methods"][d["sites"][self.card_tests(d)["items"][0][0]]["whole"]]
        self.assertEqual((method["n"], method["rest"], len(method["text"].splitlines())), (153, 153 - tested_by.MAX_WHOLE, tested_by.MAX_WHOLE))
        self.assertIn("gh", method)


class WholeTestFixture(unittest.TestCase):
    """The layered fixture with an OrderServiceTest of the shape each test needs, and the page data built from it."""
    SERVICE, UNIT, FOLDER = TestedByPayload.SERVICE, TestedByPayload.UNIT, "src/test/java/com/acme/shop/service/"
    API, API_TEXT, CONTROLLER = TestedByPayload.API, TestedByPayload.API_TEXT, TestedByPayload.CONTROLLER
    write, look = TestedByPayload.write, staticmethod(TestedByPayload.look)

    @staticmethod
    def junit_class(name, *methods):
        """A JUnit class: each method is (name, lines of its body), written under @Test, the first at line 6 of the file."""
        body = "\n".join(f"    @Test\n    void {m}() {{\n" + "".join(f"        {line}\n" for line in lines) + "    }\n" for m, lines in methods)
        return f"package com.acme.shop.service;\n\npublic class {name} {{\n    OrderService orderService;\n\n{body}}}\n"

    CALL = 'orderService.cancelOrder("1");'

    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        shutil.copytree(os.path.join(FIXTURES, "layered-java"), self.root.name, dirs_exist_ok=True)
        self.write(self.API, self.API_TEXT)
        # five lines before the call, so the call window (three before) starts below the annotation and the whole test shows more
        self.write(self.UNIT, self.junit_class("OrderServiceTest", ("cancelsAnOrder", [f"int v{i} = {i};" for i in range(5)] + [self.CALL, "int after = 1;"])))

    def page(self, mutate=None, marks=None):
        with open(os.path.join(self.root.name, "content.json")) as fh:
            c = json.load(fh)
        if mutate:
            mutate(c)
        src = DirSource(self.root.name)
        f = facts.compute(src)
        for path, m in (marks or {}).items():
            next(x for x in f["files"] if x["path"] == path)["marks"] = m
        return build.Page(c, f, src, self.root.name)

    def data(self, mutate=None, marks=None):
        return self.page(mutate, marks).payload()

    def methods_of(self, d, path):
        return {k: m for k, m in d["methods"].items() if k.startswith(path + ":")}


class WholeTestData(WholeTestFixture):
    """What the payload carries for the "Show the whole test" button."""

    def test_a_test_site_names_its_method_and_the_method_is_the_head_lines_from_the_annotation_to_the_closing_brace(self):
        d = self.data()
        [[sid, _, _]] = d["nodes"]["service"]["look"][0]["tests"]["items"]
        key = d["sites"][sid]["whole"]
        self.assertEqual(key, f"{self.UNIT}:7")
        m = d["methods"][key]
        lines = DirSource(self.root.name).lines(self.UNIT)
        self.assertEqual((m["start"], m["n"]), (6, 10))
        self.assertEqual(m["text"], "\n".join(lines[5:15]))
        self.assertTrue(m["text"].startswith("    @Test\n    void cancelsAnOrder()"))
        self.assertTrue(m["text"].endswith("    }"))

    def test_a_method_shown_by_a_test_with_two_call_lines_is_embedded_once(self):
        self.write(self.UNIT, self.junit_class("OrderServiceTest", ("cancelsTwice", [self.CALL, "int a = 1;", self.CALL])))
        d = self.data()
        [[sid, _, _]] = d["nodes"]["service"]["look"][0]["tests"]["items"]
        self.assertEqual(len(d["sites"][sid]["lines"]), 2)
        self.assertEqual(list(self.methods_of(d, self.UNIT)), [f"{self.UNIT}:7"])

    def test_a_method_shown_by_two_cards_is_embedded_once_and_both_cards_point_at_the_same_site(self):
        def twice(c):
            node = next(n for n in c["nodes"] if n["id"] == "service")
            node["looks"].append(dict(node["looks"][0], title="Cancel order again"))
        d = self.data(twice)
        a, b = (l["tests"]["items"][0][0] for l in d["nodes"]["service"]["look"])
        self.assertEqual(a, b)
        self.assertEqual(list(self.methods_of(d, self.UNIT)), [f"{self.UNIT}:7"])
        self.assertEqual(len(re.findall(re.escape(f'"{self.UNIT}:7": {{'), json.dumps(d))), 1)

    def test_two_methods_of_one_class_are_two_entries_keyed_by_their_function_line(self):
        self.write(self.UNIT, self.junit_class("OrderServiceTest", ("first", [self.CALL]), ("second", [self.CALL])))
        d = self.data()
        self.assertEqual(sorted(self.methods_of(d, self.UNIT)), sorted([f"{self.UNIT}:7", f"{self.UNIT}:12"]))
        self.assertEqual(sorted(s["whole"] for s in d["sites"].values() if s.get("kind") == "test"), sorted([f"{self.UNIT}:12", f"{self.UNIT}:7"]))

    def test_a_caller_site_and_a_controller_file_site_have_no_method(self):
        d = self.data()
        self.assertEqual([s.get("whole") for k, s in d["sites"].items() if s.get("kind") != "test"], [None])
        def block(c):
            self.look(c, "controller")["code"] = {"block": "public Order delete"}
        d = self.data(block)
        file_sites = [s for s in d["sites"].values() if s.get("kind") == "file"]
        self.assertTrue(file_sites)
        self.assertEqual([s["whole"] for s in file_sites], [None] * len(file_sites))

    def test_the_marks_of_the_change_inside_the_method_are_kept_and_those_outside_are_not(self):
        marks = {"new": False, "added": [[2, 3], [13, 13], [30, 40]], "removed": [[1, 2], [12, 1], [40, 1]]}
        d = self.data(marks={self.UNIT: marks})
        m = d["methods"][f"{self.UNIT}:7"]
        self.assertEqual((m["chg"], m["rm"]), ([[13, 13]], [[12, 1]]))
        self.assertNotIn("new", m)

    def test_a_test_file_the_change_adds_marks_its_method_as_new(self):
        self.assertTrue(self.data()["methods"][f"{self.UNIT}:7"]["new"])

    def test_a_method_that_fits_the_cap_has_neither_the_github_link_nor_the_count_of_the_rest(self):
        m = self.data()["methods"][f"{self.UNIT}:7"]
        self.assertNotIn("gh", m)
        self.assertNotIn("rest", m)

    def test_a_method_cut_at_the_cap_has_a_github_link_to_the_lines_past_the_cut_and_their_count(self):
        body = [self.CALL] + [f"int v{i} = {i};" for i in range(150)]
        self.write(self.UNIT, self.junit_class("OrderServiceTest", ("long", body)))
        m = self.data()["methods"][f"{self.UNIT}:7"]
        shown = len(m["text"].splitlines())
        self.assertEqual((shown, m["n"], m["rest"]), (tested_by.MAX_WHOLE, 4 + 150, 4 + 150 - tested_by.MAX_WHOLE))
        self.assertTrue(m["gh"].endswith(f"{self.UNIT}#L{6 + shown}-L{6 + m['n'] - 1}"))

    def test_only_the_capped_method_of_two_carries_the_cut_fields(self):
        self.write(self.UNIT, self.junit_class("OrderServiceTest", ("short", [self.CALL]), ("long", [self.CALL] + [f"int v{i} = {i};" for i in range(150)])))
        ms = self.data()["methods"]
        self.assertEqual({k.rsplit(":", 1)[1]: "gh" in m for k, m in ms.items()}, {"7": False, "12": True})


class WholeTestPage(WholeTestFixture):
    """A test row opens on its whole method, run by page.js in node (map_keys_harness.js) on the payload of the fixture."""
    BOXES = [dict(id=i, x=100 * k, y=0, w=80, h=40) for k, i in enumerate(["service", "controller", "repository", "model"])]
    READS = {"btn": ".tested .xbtn", "xp": ".tested .xp", "rows": ".tested .ex .cl", "hit": ".tested .ex .ln.hit", "ex": ".tested .ex",
             "rest": ".tested .gh.rest", "callerBtn": ".callers .xbtn", "card": ".looks > li > .ex", "sections": "details.rel", "sites": "details.site"}

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(HERE), "assets", "page.js")) as fh:
            cls.js = fh.read()

    def run_page(self, steps, mutate=None, smooth=False, edit=None):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        payload = self.data(mutate)
        if edit:
            edit(payload)
        scenario = dict(boxes=self.BOXES, payload=payload, steps=steps, reads=self.READS, reducedMotion=not smooth)
        r = subprocess.run(["node", os.path.join(HERE, "map_keys_harness.js")], input=json.dumps({"js": self.js, "scenario": scenario}),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    ROW = "details.tested details.site"
    OPEN = [{"open": "service"}, {"openDetails": "details.tested"}, {"openDetails": ROW}]
    ALT_E = {"key": dict(code="KeyE", alt=True)}

    @staticmethod
    def texts(snap, name):
        return [e["text"] for e in snap["reads"][name]]









    def test_alt_e_on_a_called_from_row_swaps_that_row_and_touches_neither_the_tests_nor_the_card(self):
        steps = [{"open": "service"}, {"openDetails": "details.callers"}, {"openDetails": "details.callers details.site"},
                 {"focusSel": "details.callers details.site > summary"}, self.ALT_E]
        s = self.run_page(steps)[-1]
        self.assertTrue(s["prevented"])
        self.assertEqual(s["reads"]["btn"], [])
        self.assertEqual([b["expanded"] for b in s["reads"]["callerBtn"]], ["true"])
        # the card the row sits in keeps its excerpt hidden and short: the key belongs to the row that holds focus
        self.assertEqual(s["shown"], [])
        self.assertNotIn("full", s["reads"]["card"][0]["cls"])




    # The drawer scrolls through drawer.scrollTo. The stub has no layout, so each scenario feeds the rectangles page.js measures: a drawer 600 high at the top of
    # the page, a sticky header of 40, so a summary shown from the top sits at 40 + 12 and a target is its position in the drawer's content minus 52.
    FRAME = [dict(sel="#drawer", top=0, height=600), dict(sel=".dh", top=0, height=40)]
    FOLD = 800
    FIRST_LINE = FOLD + 30 - 52
    SUMMARY = "details.tested > summary"
    ROW_SUMMARY = f"{ROW} > summary"

    def layout(self, *rules, scroll_top=None):
        step = {"layout": self.FRAME + [dict(r, content=True) for r in rules]}
        return dict(step, scrollTop=scroll_top) if scroll_top is not None else step

    @staticmethod
    def key_alt(code):
        return {"key": dict(code=code, alt=True)}

    @staticmethod
    def key_plain(key):
        return {"key": dict(code=key, key=key)}

    @staticmethod
    def open_sections(snap):
        return {c for e in snap["reads"]["sections"] if e["open"] for c in e["cls"] if c in ("callers", "tested")}

    @staticmethod
    def scrolls(snaps):
        return [c for s in snaps for c in s["scrolls"]]

    def below_the_fold(self):
        """Both lists and every row closed or open sit below the visible part of the drawer, an opened test's method 300 high under its summary."""
        return self.layout(dict(sel="details.rel > summary", top=self.FOLD, height=30), dict(sel="details.rel", top=self.FOLD, height=400),
                           dict(sel="details.site > summary", top=self.FOLD, height=30), dict(sel="details.site .ex", top=self.FOLD + 30, height=300),
                           dict(sel="details.site .ln", top=self.FOLD + 30, height=20), dict(sel="details.site", top=self.FOLD, height=400))

    def test_alt_r_alt_t_and_right_on_a_closed_section_below_the_fold_scroll_once_with_its_summary_to_the_top(self):
        opened = [{"open": "service"}, self.below_the_fold()]
        for name, section, steps in (
                ("Alt+R", "callers", [self.key_alt("KeyR")]), ("Alt+T", "tested", [self.key_alt("KeyT")]),
                ("Right on Called from", "callers", [{"focusSel": "details.callers > summary"}, self.key_plain("ArrowRight")]),
                ("Right on Tested by", "tested", [{"focusSel": self.SUMMARY}, self.key_plain("ArrowRight")])):
            with self.subTest(name):
                snaps = self.run_page(opened + steps)
                self.assertEqual([c["top"] for c in self.scrolls(snaps)], [self.FOLD - 52])
                self.assertEqual(self.open_sections(snaps[-1]), {section})

    def test_a_section_that_opens_with_its_content_already_in_view_does_not_scroll(self):
        in_view = self.layout(dict(sel="details.rel > summary", top=100, height=30), dict(sel="details.rel", top=100, height=400))
        for name, section, steps in (("Alt+R", "callers", [self.key_alt("KeyR")]), ("Alt+T", "tested", [self.key_alt("KeyT")]),
                                     ("Right", "tested", [{"focusSel": self.SUMMARY}, self.key_plain("ArrowRight")])):
            with self.subTest(name):
                snaps = self.run_page([{"open": "service"}, in_view] + steps)
                self.assertEqual(self.scrolls(snaps), [])
                self.assertEqual(self.open_sections(snaps[-1]), {section})

    def test_right_on_an_open_list_opens_its_first_row_and_scrolls_once_to_it(self):
        steps = [{"open": "service"}, self.below_the_fold(), {"openDetails": "details.tested"}, {"focusSel": self.SUMMARY}, self.key_plain("ArrowRight")]
        snaps = self.run_page(steps)
        self.assertEqual(self.scrolls(snaps[:-1]), [])
        self.assertEqual([c["top"] for c in snaps[-1]["scrolls"]], [self.FIRST_LINE])
        self.assertEqual([r["open"] for r in snaps[-1]["reads"]["sites"]], [True])

    def test_right_on_a_closed_row_below_the_fold_opens_it_and_scrolls_once(self):
        steps = [{"open": "service"}, self.below_the_fold(), {"openDetails": "details.tested"}, {"focusSel": self.ROW_SUMMARY}, self.key_plain("ArrowRight")]
        snaps = self.run_page(steps)
        self.assertEqual(self.scrolls(snaps[:-1]), [])
        self.assertEqual([c["top"] for c in snaps[-1]["scrolls"]], [self.FIRST_LINE])

    def test_rendering_the_drawer_and_a_toggle_that_no_click_caused_do_not_scroll(self):
        snaps = self.run_page([self.below_the_fold(), {"open": "service"}, {"openDetails": "details.tested"}, {"openDetails": self.ROW}])
        self.assertEqual(self.scrolls(snaps), [])
        self.assertEqual(self.open_sections(snaps[-1]), {"tested"})
        self.assertEqual(len(snaps[-1]["reads"]["rows"]), 10)

    def test_a_toggle_after_a_click_on_the_summary_scrolls_once_and_the_next_toggle_does_not(self):
        steps = [{"open": "service"}, self.below_the_fold(), {"click": self.SUMMARY, "openDetails": "details.tested"}]
        snaps = self.run_page(steps + [{"openDetails": self.ROW}])
        self.assertEqual([c["top"] for c in snaps[-2]["scrolls"]], [self.FOLD - 52])
        self.assertEqual(snaps[-1]["scrolls"], [])

    def test_a_toggle_after_a_click_on_another_summary_does_not_scroll(self):
        steps = [{"open": "service"}, self.below_the_fold(), {"click": "details.callers > summary", "openDetails": "details.tested"}]
        self.assertEqual(self.scrolls(self.run_page(steps)), [])

    def test_a_click_on_a_row_summary_scrolls_once_when_its_toggle_comes(self):
        steps = [{"open": "service"}, self.below_the_fold(), {"openDetails": "details.tested"}, {"click": self.ROW_SUMMARY, "openDetails": self.ROW}]
        self.assertEqual([c["top"] for c in self.run_page(steps)[-1]["scrolls"]], [self.FIRST_LINE])

    # An opened test in a box of 300 that fits the drawer, its first row the padding above line 6, its call on line 10
    WHOLE = [dict(sel="details.tested .ex", top=870, height=300), dict(sel=".ln.pad", top=870, height=10), dict(sel='.ln[data-l="6"]', top=880, height=20),
             dict(sel='.ln[data-l="10"]', top=1000, height=20), dict(sel='.ln[data-l="15"]', top=1100, height=20), dict(sel=".ln", top=900, height=20)]



    def test_closing_a_row_whose_summary_shows_does_not_scroll_and_one_that_is_out_of_the_visible_part_does(self):
        for top, expected in ((100, []), (20, [0]), (self.FOLD, [self.FOLD - 52])):
            with self.subTest(top=top):
                steps = self.OPEN + [self.layout(dict(sel="details.site > summary", top=top, height=30)), {"focusSel": self.ROW_SUMMARY},
                                     self.key_plain("ArrowLeft"), {"toggle": self.ROW}]
                snaps = self.run_page(steps)
                self.assertEqual([c["top"] for c in self.scrolls(snaps[-2:])], expected)
                self.assertFalse(snaps[-1]["reads"]["sites"][0]["open"])

    def test_a_close_after_a_click_on_the_summary_never_scrolls_even_when_the_summary_is_partly_below_the_edge(self):
        cut = self.layout(dict(sel="details.rel > summary", top=580, height=30), dict(sel="details.site > summary", top=580, height=30))
        for name, summary, details in (("row", self.ROW_SUMMARY, self.ROW), ("section", self.SUMMARY, "details.tested")):
            with self.subTest(name):
                snaps = self.run_page(self.OPEN + [cut, {"click": summary, "closeDetails": details}])
                self.assertEqual(snaps[-1]["scrolls"], [])
                self.assertFalse(snaps[-1]["reads"]["sites" if name == "row" else "sections"][-1 if name == "row" else 1]["open"])

    def test_a_close_by_key_scrolls_once_when_the_summary_is_partly_below_the_edge(self):
        cut = self.layout(dict(sel="details.rel > summary", top=580, height=30), dict(sel="details.site > summary", top=580, height=30))
        row = self.run_page(self.OPEN + [cut, {"focusSel": self.ROW_SUMMARY}, self.key_plain("ArrowLeft"), {"toggle": self.ROW}])
        self.assertEqual([c["top"] for c in self.scrolls(row[-2:])], [580 - 52])
        section = self.run_page([{"open": "service"}, {"openDetails": "details.tested"}, cut, self.key_alt("KeyT"), {"toggle": "details.tested"}])
        self.assertEqual([c["top"] for c in self.scrolls(section[-2:])], [580 - 52])

    def test_closing_a_list_scrolls_only_when_its_summary_is_out_of_the_visible_part(self):
        for top, expected in ((100, []), (self.FOLD, [self.FOLD - 52])):
            with self.subTest(top=top):
                steps = [{"open": "service"}, {"openDetails": "details.tested"}, self.layout(dict(sel="details.rel > summary", top=top, height=30)),
                         {"focusSel": self.SUMMARY}, self.key_plain("ArrowLeft"), {"toggle": "details.tested"}]
                self.assertEqual([c["top"] for c in self.scrolls(self.run_page(steps)[-2:])], expected)

    # What the opened row draws and where focus stays
    def opened_rows(self, how):
        """The steps that open the test row by `how`, from a drawer whose Tested by list is closed or open."""
        base = [{"open": "service"}, {"openDetails": "details.tested"}]
        return {"click": base + [{"click": self.ROW_SUMMARY, "openDetails": self.ROW}],
                "Right on the row": base + [{"focusSel": self.ROW_SUMMARY}, self.key_plain("ArrowRight")],
                "Right on the open list": base + [{"focusSel": self.SUMMARY}, self.key_plain("ArrowRight")]}[how]

    HOW = ("click", "Right on the row", "Right on the open list")

    def test_a_test_row_opens_on_its_whole_method_with_the_call_line_tinted_and_the_file_button_under_it(self):
        for how in self.HOW:
            with self.subTest(how):
                s = self.run_page(self.opened_rows(how))[-1]
                self.assertEqual([r["open"] for r in s["reads"]["sites"]], [True])
                self.assertEqual(len(s["reads"]["rows"]), 10)
                self.assertIn("@Test", self.texts(s, "rows")[0])
                self.assertTrue(self.texts(s, "rows")[-1].strip().endswith("}"))
                self.assertEqual([r["dl"] for r in s["reads"]["hit"]], ["13"])
                self.assertIn("cancelOrder", self.texts(s, "hit")[0])
                lines = len(DirSource(self.root.name).lines(self.UNIT))
                [btn], [xp], [ex] = s["reads"]["btn"], s["reads"]["xp"], s["reads"]["ex"]
                self.assertEqual((btn["expanded"], btn["text"]), ("false", f"Show the whole file ({lines} lines)Alt+E"))
                self.assertNotIn("is-full", xp["cls"])
                self.assertIn("full", ex["cls"])
                self.assertRegex(ex["id"], r"^exr-\d+$")

    def test_a_method_cut_at_the_cap_shows_the_link_to_its_remaining_lines_as_soon_as_the_row_opens(self):
        self.write(self.UNIT, self.junit_class("OrderServiceTest", ("long", [self.CALL] + [f"int v{i} = {i};" for i in range(150)])))
        s = self.run_page(self.opened_rows("click"))[-1]
        self.assertEqual([e["hidden"] for e in s["reads"]["rest"]], [False])
        self.assertEqual(len(s["reads"]["rows"]), tested_by.MAX_WHOLE)

    def test_a_test_that_fits_the_drawer_ends_on_its_first_line_and_a_longer_one_on_its_call_line(self):
        tall = [dict(self.WHOLE[0], height=700)] + self.WHOLE[1:]
        for how in self.HOW:
            for name, rules, expected in (("fits", self.WHOLE, 870 - 52), ("longer", tall, 1000 - 52)):
                with self.subTest(how=how, test=name):
                    base, rest = self.opened_rows(how)[:2], self.opened_rows(how)[2:]
                    s = self.run_page(base + [self.layout(*rules)] + rest)[-1]
                    self.assertEqual([c["top"] for c in s["scrolls"]], [expected])

    def test_nothing_moves_when_the_whole_test_already_shows_and_focus_stays_on_the_summary(self):
        in_view = [dict(sel="details.tested .ex", top=100, height=300), dict(sel=".ln", top=100, height=20)]
        steps = [{"open": "service"}, {"openDetails": "details.tested"}, self.layout(*in_view), {"focusSel": self.ROW_SUMMARY}, self.key_plain("ArrowRight")]
        s = self.run_page(steps)[-1]
        self.assertEqual(s["scrolls"], [])
        self.assertTrue(s["reads"]["sites"][0]["open"])
        self.assertEqual(s["focus"], "summary")
        self.assertEqual(self.run_page(steps[:-1] + [{"click": self.ROW_SUMMARY, "openDetails": self.ROW}])[-1]["focus"], "summary")

    def test_a_test_without_a_whole_method_keeps_the_short_window_and_reveals_its_summary(self):
        def without_whole(payload):
            for site in payload["sites"].values():
                site.pop("whole", None)
        s = self.run_page(self.OPEN, edit=without_whole)[-1]
        self.assertEqual(len(s["reads"]["rows"]), 6)
        self.assertNotIn("@Test", " ".join(self.texts(s, "rows")))
        self.assertEqual([r["dl"] for r in s["reads"]["hit"]], ["13"])
        self.assertNotIn("full", s["reads"]["ex"][0]["cls"])
        self.assertEqual(([b["expanded"] for b in s["reads"]["btn"]], s["reads"]["rest"]), (["false"], []))
        steps = [{"open": "service"}, self.below_the_fold(), {"openDetails": "details.tested"}, {"focusSel": self.ROW_SUMMARY}, self.key_plain("ArrowRight")]
        self.assertEqual([c["top"] for c in self.run_page(steps, edit=without_whole)[-1]["scrolls"]], [self.FOLD - 52])

    def test_left_on_an_open_row_closes_it_and_left_on_a_closed_row_closes_the_list(self):
        left = self.key_plain("ArrowLeft")
        row = self.run_page(self.OPEN + [{"focusSel": self.ROW_SUMMARY}, left])[-1]
        self.assertEqual([r["open"] for r in row["reads"]["sites"]], [False])
        self.assertEqual(self.open_sections(row), {"tested"})
        lst = self.run_page([{"open": "service"}, {"openDetails": "details.tested"}, {"focusSel": self.ROW_SUMMARY}, left])[-1]
        self.assertEqual(self.open_sections(lst), set())

    def test_alt_e_on_a_test_row_swaps_its_method_for_the_whole_file_and_back(self):
        whole = len(DirSource(self.root.name).lines(self.UNIT))
        for name, target in (("the row summary", self.ROW_SUMMARY), ("a line of the test", ".tested .ex .gl")):
            with self.subTest(name):
                on, off = self.run_page(self.OPEN + [{"focusSel": target}, self.ALT_E, self.ALT_E])[-2:]
                self.assertEqual((on["prevented"], off["prevented"]), (True, True))
                self.assertEqual((len(on["reads"]["rows"]), [b["expanded"] for b in on["reads"]["btn"]]), (whole, ["true"]))
                self.assertEqual((len(off["reads"]["rows"]), [b["expanded"] for b in off["reads"]["btn"]]), (10, ["false"]))
                self.assertEqual(off["shown"], [])

    def test_alt_e_on_a_card_still_expands_its_file_and_escape_collapses_it_while_a_whole_test_is_no_escape_target(self):
        esc = self.key_plain("Escape")
        card = [{"open": "service"}, {"focusSel": ".looks > li > h4"}, self.ALT_E]
        expanded = self.run_page(card)[-1]
        self.assertTrue(expanded["prevented"])
        self.assertIn("full", expanded["reads"]["card"][0]["cls"])
        collapsed = self.run_page(card + [esc])[-1]
        self.assertTrue(collapsed["drawerOpen"])
        self.assertNotIn("full", collapsed["reads"]["card"][0]["cls"])
        # a whole test beside the expanded card: Escape from inside the test collapses the card and leaves the test
        beside = self.run_page(card + [{"openDetails": "details.tested"}, {"openDetails": self.ROW}, {"focusSel": ".tested .ex .gl"}, esc])[-1]
        self.assertNotIn("full", beside["reads"]["card"][0]["cls"])
        self.assertEqual(len(beside["reads"]["rows"]), 10)
        # with no card expanded the whole test is nothing to collapse, so Escape closes the drawer
        alone = self.run_page(self.OPEN + [{"focusSel": ".tested .ex .gl"}, esc])[-1]
        self.assertFalse(alone["drawerOpen"])


class NamedTestsPage(NamedTestsFixture):
    """The "Tested by" section as page.js draws it, run in node on the built payload."""
    BOXES, OPEN, ROW = WholeTestPage.BOXES, WholeTestPage.OPEN, WholeTestPage.ROW
    READS = {"summary": "details.tested > summary", "row": "details.tested details.site > summary", "code": ".tested .ex .cl",
             "hit": ".tested .ex .ln.hit"}
    run_page, texts = WholeTestPage.run_page, staticmethod(WholeTestPage.texts)

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(HERE), "assets", "page.js")) as fh:
            cls.js = fh.read()

    def shown(self, mutate, steps=None):
        return self.run_page(steps or self.OPEN, mutate)[-1]

    def test_a_named_row_says_named_by_the_reader_and_how_and_no_line_number(self):
        s = self.shown(self.naming(self.entry(how="over <HTTP>")))
        [row] = self.texts(s, "row")
        self.assertIn("named by the reader, over <HTTP>", html_lib.unescape(row))
        self.assertNotRegex(row, r"\blines? \d")
        self.assertIn("Tested by 1 test, 1 API", self.texts(s, "summary")[0])

    def test_a_named_row_without_how_has_no_trailing_comma(self):
        [row] = self.texts(self.shown(self.naming(self.entry())), "row")
        self.assertIn("named by the reader", row)
        self.assertNotIn("named by the reader,", row)

    def test_an_opened_named_row_shows_the_whole_method_with_no_line_tinted(self):
        s = self.shown(self.naming(self.entry()))
        self.assertEqual((len(self.texts(s, "code")), self.texts(s, "hit")), (4, []))


class TestedByCardPage(NamedTestsFixture):
    """What a card shows for its tests: one static line when the search found none, else the list and under it the note on the search."""
    BOXES, ROW = WholeTestPage.BOXES, WholeTestPage.ROW
    run_page, texts = WholeTestPage.run_page, staticmethod(WholeTestPage.texts)
    NONE = "No test was found by the function's name. Tests over HTTP can be missing from the search."
    NONE_ENTRY = "No test was found by the function's name or its controller's name. Tests over HTTP can be missing from the search."
    NOTE = "This list comes from a search by name, so tests over HTTP can be missing and a test that only shares the name can be listed."
    READS = {"card": ".looks > li", "h4": ".looks > li > h4", "show": ".looks .show", "callers": ".looks details.callers",
             "callersSum": ".looks details.callers > summary", "tested": ".looks details.tested", "testedSum": ".looks details.tested > summary",
             "none": ".looks > li > p.rel.tested.none", "sites": ".looks details.tested > .sites", "row": ".looks details.tested details.site > summary",
             "note": ".looks p.scan"}
    DOWN, UP = ({"key": dict(code=c, alt=True)} for c in ("ArrowDown", "ArrowUp"))
    ALT_T = {"key": dict(code="KeyT", alt=True)}
    RIGHT, LEFT = ({"key": dict(code=c, key=c)} for c in ("ArrowRight", "ArrowLeft"))
    OPEN = [{"open": "service"}]
    OPEN_LIST = OPEN + [{"openDetails": "details.tested"}]

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(HERE), "assets", "page.js")) as fh:
            cls.js = fh.read()

    def add_unit_test(self):
        self.write(TestedByPayload.UNIT, TestedByPayload.UNIT_TEXT)

    @staticmethod
    def two_cards(c):
        node = next(n for n in c["nodes"] if n["id"] == "service")
        node["looks"].append(dict(node["looks"][0], title="Cancel order again"))

    @staticmethod
    def emptied(*looks, entry=False):
        """A payload edit: the search found nothing for these looks of the service."""
        def edit(d):
            for i in looks:
                d["nodes"]["service"]["look"][i]["tests"] = dict(items=[], total=0, more=0, counts={}, entry=entry)
        return edit

    def stop(self, snap):
        """The keyboard stop that holds focus, as (what, index of it among its kind)."""
        found = [(name, i) for name in ("h4", "callersSum", "testedSum", "row", "none") for i, e in enumerate(snap["reads"][name]) if e["focused"]]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def assert_static_line(self, snap, text):
        reads = snap["reads"]
        self.assertEqual((reads["tested"], reads["testedSum"], reads["note"]), ([], [], []))
        [line] = reads["none"]
        self.assertEqual(html_lib.unescape(line["text"]).strip(), text)
        # no kbd, icon or anything else inside, and nothing that makes it a stop
        self.assertEqual((line["tag"], line["tags"], line["tabindex"]), ("p", [], None))

    def test_a_card_with_no_test_shows_one_static_line_where_the_section_would_be(self):
        s = self.run_page(self.OPEN)[-1]
        self.assert_static_line(s, self.NONE)
        [card] = s["reads"]["card"]
        self.assertEqual(card["kids"][-2:], ["details.callers.rel", "p.none.rel.tested"])

    def test_an_endpoint_card_with_no_test_also_says_none_was_found_by_its_controllers_name(self):
        def block(c):
            self.look(c, "controller")["code"] = {"block": "public Order delete"}
        os.remove(os.path.join(self.root.name, self.HTTP))
        self.assert_static_line(self.run_page([{"open": "controller"}], block)[-1], self.NONE_ENTRY)

    def test_a_card_with_no_test_and_no_callers_still_gets_the_line(self):
        def no_callers(d):
            d["nodes"]["service"]["look"][0]["calls"] = []
        s = self.run_page(self.OPEN, edit=no_callers)[-1]
        self.assertEqual(s["reads"]["callers"], [])
        self.assert_static_line(s, self.NONE)

    def test_a_card_with_scanned_rows_lists_them_first_and_notes_the_search_after_them(self):
        self.add_unit_test()
        for when, steps, rows in (("closed", self.OPEN, 0), ("open", self.OPEN_LIST, 1)):
            with self.subTest(when=when):
                s = self.run_page(steps)[-1]
                [section] = s["reads"]["tested"]
                self.assertEqual(section["kids"], ["summary", "div.sites", "p.scan"])
                self.assertIn("Tested by 1 test, 1 unit", self.texts(s, "testedSum")[0])
                self.assertEqual([html_lib.unescape(t).strip() for t in self.texts(s, "note")], [self.NOTE])
                self.assertEqual((len(s["reads"]["row"]), s["reads"]["none"]), (rows, []))

    def test_a_card_whose_rows_were_all_named_by_the_reader_has_no_note(self):
        s = self.run_page(self.OPEN_LIST, self.naming(self.entry()))[-1]
        [section] = s["reads"]["tested"]
        self.assertEqual((section["kids"], len(s["reads"]["row"]), s["reads"]["note"]), (["summary", "div.sites"], 1, []))

    def test_named_rows_beside_a_scanned_row_keep_the_note(self):
        self.add_unit_test()
        s = self.run_page(self.OPEN_LIST, self.naming(self.entry()))[-1]
        [section] = s["reads"]["tested"]
        self.assertEqual((section["kids"], len(s["reads"]["row"])), (["summary", "div.sites", "p.scan"], 2))
        self.assertEqual([html_lib.unescape(t).strip() for t in self.texts(s, "note")], [self.NOTE])

    def test_named_rows_with_more_tests_not_shown_keep_the_note(self):
        def more(d):
            d["nodes"]["service"]["look"][0]["tests"].update(more=2, total=3)
        s = self.run_page(self.OPEN_LIST, self.naming(self.entry()), edit=more)[-1]
        self.assertEqual([html_lib.unescape(t).strip() for t in self.texts(s, "note")], [self.NOTE])

    def test_alt_t_on_a_card_with_no_test_opens_nothing_and_moves_nothing(self):
        self.add_unit_test()
        # the second card has a test, so a key that reached past the held card would open its list
        snaps = self.run_page(self.OPEN + [self.ALT_T], self.two_cards, edit=self.emptied(0))
        before, after = snaps
        self.assertEqual((self.stop(before), self.stop(after)), (("h4", 0), ("h4", 0)))
        self.assertEqual(([d["open"] for d in after["reads"]["tested"]], [d["open"] for d in after["reads"]["callers"]], after["scrolls"]),
                         ([False], [False, False], []))

    def test_alt_down_and_alt_up_pass_over_the_line(self):
        walk = [("h4", 0), ("callersSum", 0), ("h4", 1), ("callersSum", 1)]
        steps = self.OPEN + [self.DOWN] * len(walk) + [self.UP] * len(walk)
        snaps = self.run_page(steps, self.two_cards, edit=self.emptied(0, 1))
        # one press past each end stays there
        self.assertEqual([self.stop(s) for s in snaps], walk + walk[-1:] + walk[-2::-1] + walk[:1])

    def test_the_arrows_on_a_card_with_no_test_still_show_its_lines_and_open_its_callers(self):
        steps = self.OPEN + [self.RIGHT, self.LEFT, self.DOWN, self.RIGHT, self.LEFT]
        snaps = self.run_page(steps, edit=self.emptied(0))
        self.assertEqual([s["shown"] for s in snaps[1:3]], [["ex-0"], []])
        self.assertEqual([snaps[i]["reads"]["callers"][0]["open"] for i in (4, 5)], [True, False])
        self.assertEqual(self.stop(snaps[-1]), ("callersSum", 0))


class TestedByPageScript(unittest.TestCase):
    """What page.js and page.css say for the "Tested by" section."""

    def setUp(self):
        assets = os.path.join(os.path.dirname(HERE), "assets")
        with open(os.path.join(assets, "page.js")) as fh:
            self.js = fh.read()
        with open(os.path.join(assets, "page.css")) as fh:
            self.css = fh.read()

    def fn(self, name):
        m = re.search(r"\n  function %s\(.*?(?=\n  function |\n  const \w+ = )" % name, self.js, re.S)
        self.assertIsNotNone(m, name)
        return m.group(0)

    def test_alt_t_is_a_drawer_key_that_opens_the_tested_by_list_through_setrel(self):
        self.assertRegex(self.js, r"KeyT: \(\) => \{[^}]*details\.tested[^}]*setRel\(d, !d\.open\)")

    def test_the_tested_by_summary_announces_alt_t_and_the_arrows_has_the_title_and_the_kbd(self):
        self.assertIn('<summary aria-keyshortcuts="Alt+T ArrowRight ArrowLeft" title="Alt+T">', self.js)
        self.assertIn('<kbd aria-hidden="true">Alt+T</kbd>', self.js)

    def test_the_walk_and_the_arrows_cover_both_lists_through_the_shared_rel_class(self):
        self.assertIn("details.rel > summary, details.rel[open] > .sites > details.site > summary", self.js)
        self.assertIn('class="rel tested"', self.js)
        self.assertIn('class="rel callers"', self.js)
        self.assertNotIn("details.callers > summary", self.js)

    def test_the_shared_selectors_and_fill_pick_the_filler_by_the_modifier_class(self):
        self.assertIn("const FILL = {callers: fillCallers, tested: fillTested};", self.js)
        self.assertRegex(self.js, r"const fillRel = d => FILL\[d\.classList\.contains\('tested'\) \? 'tested' : 'callers'\]\(d\);")
        self.assertIn("if (det.matches('details.rel')) fillRel(det);", self.js)

    def test_the_callers_section_is_drawn_only_when_there_are_callers(self):
        self.assertRegex(self.js, r"\$\{l\.calls && l\.calls\.length \? `<details class=\"rel callers\"")

    def test_the_summary_counts_tests_by_level(self):
        body = re.search(r"function testedSummary\(t\) \{.*?\n  \}", self.js, re.S).group(0)
        self.assertIn("Tested by ${t.total} ${t.total === 1 ? 'test' : 'tests'}, ${by}", body)
        self.assertIn("const LEVELS = {api: 'API', integration: 'integration', unit: 'unit'};", self.js)

    def test_a_test_row_shows_its_level_and_through_x_or_names_the_controller(self):
        via = re.search(r"const VIA = \{.*?\};\n", self.js, re.S).group(0)
        self.assertIn("through: via => `through ${esc(via)}`", via)
        self.assertIn("controller: () => 'names the controller'", via)
        self.assertIn("named: how => `named by the reader${how ? `, ${esc(how)}` : ''}`", via)
        body = self.fn("siteHTML")
        self.assertIn("s.kind === 'file' || !s.lines.length ? ''", body)
        self.assertIn('class="entry lv-${s.level}"', body)
        self.assertIn("VIA[how](via)", body)

    def test_more_tests_than_shown_are_counted_in_a_line_after_the_list(self):
        body = self.fn("fillTested")
        self.assertIn("and ${t.more} more ${t.more === 1 ? 'test' : 'tests'} not shown", body)

    def test_an_opened_test_prints_neither_where_the_call_starts_nor_no_caller_found(self):
        body = self.fn("fillSite")
        self.assertRegex(body, r"const next = s\.calls\.length \|\| s\.level \? ''")
        m = re.search(r"const next = (.*?);\n", body, re.S)
        self.assertTrue(m.group(1).startswith("s.calls.length || s.level ? ''"))

    def test_the_two_sections_share_one_set_of_rules_in_the_styles(self):
        self.assertRegex(self.css, r"\.rel\{margin-top:14px;")
        self.assertIn(".rel>summary", self.css)
        self.assertNotRegex(self.css, r"(?<![\w-])\.callers[{>\[ ,]")

    def test_the_longer_explanation_of_the_scan_and_the_old_empty_state_are_gone(self):
        for gone in ("Found by name and receiver", "A test that reaches the code another way", "Tests listed as through a caller",
                     "picked by reading it, not by this scan", "No test calls this function", "aren't found that way"):
            self.assertNotIn(gone, self.js)


class HelperRows(WholeTestFixture):
    """The helpers listed under an open "Tested by" row: the page data build.py writes, and page.js drawing and walking them."""

    BASE = WholeTestFixture.FOLDER + "BaseServiceTest.java"
    BASE_TEXT = ("package com.acme.shop.service;\n\npublic class BaseServiceTest {\n    protected void givenAShop() {\n"
                 "        int shop = 1;\n    }\n}\n")
    BOXES, run_page = WholeTestPage.BOXES, WholeTestPage.run_page
    OPEN, ROW = WholeTestPage.OPEN, WholeTestPage.ROW
    SUMMARY, ROW_SUMMARY = "details.tested > summary", "details.tested details.site > summary"
    HELPER, LINK = "details.helper > summary", "a.helper"
    READS = {"stops": ".looks > li > h4, details.rel > summary, details.site > summary, details.helper > summary, a.helper",
             "helpers": "details.helper", "code": "details.helper .ex .cl", "links": "a.helper", "tests": "details.tested details.site",
             "tested": "details.tested", "heading": ".helpers > .hh", "more": ".helpers > .more", "rest": "details.helper .gh.rest"}

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(HERE), "assets", "page.js")) as fh:
            cls.js = fh.read()

    def unit(self, tests, helpers=("givenAnOrder",), body=("int order = 1;",)):
        """Writes the unit test file and the base class it extends. `tests` is {name: lines before the call under test}."""
        made = "".join(f"\n    private void {h}() {{\n" + "".join(f"        {line}\n" for line in body) + "    }\n" for h in helpers)
        methods = "".join(f"\n    @Test\n    void {n}() {{\n" + "".join(f"        {line}\n" for line in [*lines, self.CALL]) + "    }\n"
                          for n, lines in tests.items())
        self.write(self.BASE, self.BASE_TEXT)
        self.write(self.UNIT, "package com.acme.shop.service;\n\npublic class OrderServiceTest extends BaseServiceTest {\n"
                              f"    OrderService orderService;\n{methods}{made}}}\n")

    def one_of_each(self):
        """One test with a helper of its own file, which shows its code, and then one of the base class, which is a link."""
        self.unit({"cancelsAnOrder": ["givenAnOrder();", "givenAShop();"]})

    def unit_sites(self, d):
        return [s for s in d["sites"].values() if s["path"] == self.UNIT]

    # --- the page data -----------------------------------------------------------
    def test_a_helper_of_the_test_file_carries_its_code_and_one_of_another_file_only_a_link(self):
        self.one_of_each()
        d = self.data()
        [site] = self.unit_sites(d)
        (own, own_here), (other, other_here) = site["helpers"]
        self.assertEqual((own_here, other_here, site["helpersMore"]), (True, False, 0))
        own, other = d["helpers"][own], d["helpers"][other]
        self.assertEqual((own["name"], own["path"]), ("givenAnOrder", self.UNIT))
        self.assertEqual(own["text"], "    private void givenAnOrder() {\n        int order = 1;\n    }")
        self.assertEqual((other["name"], other["owner"], other["path"]), ("givenAShop", "BaseServiceTest", self.BASE))
        self.assertNotIn("text", other)
        self.assertTrue(other["gh"].endswith(f"{self.BASE}#L4-L6"), other["gh"])

    def test_a_helper_two_tests_share_is_embedded_once(self):
        self.unit({"first": ["givenAnOrder();"], "second": ["givenAnOrder();"]})
        d = self.data()
        a, b = self.unit_sites(d)
        self.assertEqual(a["helpers"], b["helpers"])
        self.assertEqual(len(d["helpers"]), 1)
        self.assertEqual(json.dumps(d["helpers"]).count("private void givenAnOrder()"), 1)
        self.assertEqual(json.dumps(d["files"]).count("private void givenAnOrder()"), 1)
        self.assertEqual(json.dumps(d).count("private void givenAnOrder()"), 2)

    def test_a_test_without_helpers_gets_neither_field(self):
        d = self.data()
        [site] = self.unit_sites(d)
        self.assertEqual((("helpers" in site), ("helpersMore" in site), d["helpers"]), (False, False, {}))

    def test_a_named_test_gets_its_helpers(self):
        self.write(self.API, self.API_TEXT.replace("void deletes() {\n", "void deletes() {\n        seed();\n")[:-2]
                   + "\n    private void seed() {\n    }\n}\n")
        d = self.data(lambda c: self.look(c, "service").update(named_tests=[dict(path=self.API, method="deletes")]))
        [site] = [s for s in d["sites"].values() if s["path"] == self.API]
        self.assertEqual([d["helpers"][h]["name"] for h, _ in site["helpers"]], ["seed"])

    def test_a_long_helper_is_cut_at_the_cap_and_links_the_rest(self):
        self.unit({"cancelsAnOrder": ["givenAnOrder();"]}, body=[f"int v{i} = {i};" for i in range(150)])
        d = self.data()
        [h] = d["helpers"].values()
        self.assertEqual((len(h["text"].splitlines()), h["n"], h["rest"]), (tested_by.MAX_WHOLE, 152, 152 - tested_by.MAX_WHOLE))
        self.assertTrue(h["restGh"].endswith(f"#L{h['start'] + tested_by.MAX_WHOLE}-L{h['start'] + 151}"), h["restGh"])

    # --- the page ----------------------------------------------------------------
    ALT_DOWN, ALT_UP = {"key": dict(code="ArrowDown", alt=True)}, {"key": dict(code="ArrowUp", alt=True)}
    RIGHT, LEFT = {"key": dict(code="ArrowRight")}, {"key": dict(code="ArrowLeft")}

    @staticmethod
    def focused(snap):
        """What holds the focus: a helper's name, or the kind of row."""
        at = next((e for e in snap["reads"]["stops"] if e["focused"]), None)
        if at is None:
            return None
        if at["tag"] == "h4":
            return "card"
        for word in ("givenAnOrder", "givenAShop", "cancelsAnOrder", "cancelsItAgain"):
            if word in at["text"]:
                return word
        return "tested" if "test" in at["text"].lower() else at["text"]

    def walk_from_test(self, *steps):
        """The keys pressed from the first test row, which is open with a helper and a link, a second test following it."""
        self.unit({"cancelsAnOrder": ["givenAnOrder();", "givenAShop();"], "cancelsItAgain": []})
        return self.run_page(self.OPEN + [{"focusSel": self.ROW_SUMMARY}, *steps])

    def test_an_open_test_lists_its_helpers_closed_and_opening_one_shows_its_code_once(self):
        self.one_of_each()
        snaps = self.run_page(self.OPEN + [{"openDetails": "details.helper"}, {"closeDetails": "details.helper"}, {"openDetails": "details.helper"}])
        listed, opened, again = snaps[2]["reads"], snaps[3]["reads"], snaps[-1]["reads"]
        self.assertEqual(len(listed["heading"]), 1)
        self.assertEqual(([h["open"] for h in listed["helpers"]], len(listed["links"]), listed["code"]), ([False], 1, []))
        self.assertEqual((len(opened["code"]), len(again["code"])), (3, 3))

    def test_a_link_row_names_the_type_that_holds_the_helper_and_a_row_of_the_test_file_does_not(self):
        self.one_of_each()
        s = self.run_page(self.OPEN)[-1]["reads"]
        [own, link] = [e["text"] for e in s["stops"] if "givenA" in e["text"]]
        self.assertTrue(own.startswith("givenAnOrder"), own)
        self.assertIn("BaseServiceTest.givenAShop", link)

    def test_a_cut_helper_links_its_other_lines_and_a_test_with_too_many_says_how_many_are_left_out(self):
        many = [f"h{i}" for i in range(helpers.MAX_HELPERS + 1)]
        self.unit({"cancelsAnOrder": [f"{h}();" for h in many]}, helpers=many, body=[f"int v{i} = {i};" for i in range(150)])
        s = self.run_page(self.OPEN + [{"openDetails": "details.helper"}])[-1]["reads"]
        self.assertEqual((len(s["helpers"]), [e["text"] for e in s["more"]]), (helpers.MAX_HELPERS, ["and 1 more helper not shown"]))
        self.assertEqual(len(s["rest"]), 1)

    def test_a_test_without_helpers_draws_no_list(self):
        s = self.run_page(self.OPEN)[-1]["reads"]
        self.assertEqual((s["heading"], s["helpers"], s["links"]), ([], [], []))

    def test_alt_down_and_alt_up_stop_at_each_helper_after_the_test(self):
        down, up = [self.ALT_DOWN] * 3, [self.ALT_UP] * 3
        snaps = self.walk_from_test(*down, *up)[len(self.OPEN):]
        self.assertEqual([self.focused(s) for s in snaps[1:4]], ["givenAnOrder", "givenAShop", "cancelsItAgain"])
        self.assertEqual([self.focused(s) for s in snaps[4:]], ["givenAShop", "givenAnOrder", "cancelsAnOrder"])

    def test_alt_down_skips_the_helpers_of_a_closed_test(self):
        snaps = self.walk_from_test({"closeDetails": self.ROW}, self.ALT_DOWN)
        self.assertEqual(self.focused(snaps[-1]), "cancelsItAgain")

    def test_bare_right_opens_a_helper_with_its_code_and_bare_left_closes_it_and_stays(self):
        snaps = self.walk_from_test(self.ALT_DOWN, self.RIGHT, self.RIGHT, self.LEFT)
        opened, again, closed = snaps[-3], snaps[-2], snaps[-1]
        for s in (opened, again):
            self.assertEqual((s["prevented"], [h["open"] for h in s["reads"]["helpers"]], len(s["reads"]["code"])), (True, [True], 3))
        self.assertEqual((closed["prevented"], [h["open"] for h in closed["reads"]["helpers"]], self.focused(closed)), (True, [False], "givenAnOrder"))
        self.assertTrue(closed["reads"]["tests"][0]["open"])

    def test_bare_left_on_a_closed_helper_or_a_link_closes_the_test_and_focuses_it(self):
        for label, downs in (("closed helper", 1), ("link", 2)):
            with self.subTest(label):
                s = self.walk_from_test(*[self.ALT_DOWN] * downs, self.LEFT)[-1]
                self.assertEqual((s["prevented"], s["reads"]["tests"][0]["open"], self.focused(s)), (True, False, "cancelsAnOrder"))
                self.assertEqual([t["open"] for t in s["reads"]["tested"]], [True])

    def test_bare_right_on_a_link_and_a_modified_arrow_on_a_helper_are_left_to_the_browser(self):
        s = self.walk_from_test(self.ALT_DOWN, self.ALT_DOWN, self.RIGHT)[-1]
        self.assertEqual((s["prevented"], self.focused(s), s["reads"]["tests"][0]["open"]), (False, "givenAShop", True))
        for modifier in ("ctrl", "meta", "shift", "alt"):
            with self.subTest(modifier):
                s = self.walk_from_test(self.ALT_DOWN, {"key": dict(code="ArrowRight", **{modifier: True})})[-1]
                self.assertEqual((s["prevented"], [h["open"] for h in s["reads"]["helpers"]]), (False, [False]))


class RowWholeFile(WholeTestFixture):
    """The whole-file button and Alt+E on caller, test and helper rows, and Esc, run by page.js in node (map_keys_harness.js)."""
    BASE, BASE_TEXT = HelperRows.BASE, HelperRows.BASE_TEXT
    unit, one_of_each = HelperRows.unit, HelperRows.one_of_each
    BOXES, run_page = WholeTestPage.BOXES, WholeTestPage.run_page
    ALT_E, ESC = WholeTestPage.ALT_E, {"key": dict(code="Escape", key="Escape")}
    ROWS = {"caller": "details.callers", "test": "details.tested", "helper": "details.tested details.site > .sb > .helpers > details.helper"}
    SUMMARY = {"caller": "details.callers details.site > summary", "test": "details.tested details.site > summary",
               "helper": "details.helper > summary"}
    BOX = {"caller": "details.callers details.site > .sb", "test": "details.tested details.site > .sb", "helper": "details.helper > .sb"}
    READS = {**{f"{k}Code": f"{v} > .ex .cl" for k, v in BOX.items()}, **{f"{k}Btn": f"{v} > .xp > .xbtn" for k, v in BOX.items()},
             **{f"{k}Xp": f"{v} > .xp" for k, v in BOX.items()}, "rows": "details.site, details.helper",
             "card": ".looks > li > .ex", "cardRows": ".looks > li > .ex .cl", "cardXp": ".looks > li > .xp", "link": "a.helper"}
    # every list and row drawn and open, the helper still closed
    DRAWN = [{"open": "service"}, {"openDetails": "details.callers"}, {"openDetails": "details.callers details.site"},
             {"openDetails": "details.tested"}, {"openDetails": "details.tested details.site"}]
    CARD_SHOWN = [{"open": "service"}, {"click": ".looks > li > .acts > .show"}] + DRAWN[1:]
    SHORT = {"caller": None, "test": None, "helper": 3}

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(HERE), "assets", "page.js")) as fh:
            cls.js = fh.read()

    def lines_of(self, kind):
        return len(DirSource(self.root.name).lines(self.CONTROLLER if kind == "caller" else self.UNIT))

    @staticmethod
    def card_state(snap):
        r = snap["reads"]
        return ([(c["hidden"], "full" in c["cls"]) for c in r["card"]], [c["text"] for c in r["cardRows"]], [x["cls"] for x in r["cardXp"]])

    def button(self, snap, kind):
        [b] = snap["reads"][f"{kind}Btn"]
        return b["expanded"], b["text"]

    def assert_whole(self, snap, kind, hides=False):
        """`hides` is whether the way back closes the row again, else it shows the row's own lines."""
        n = self.lines_of(kind)
        self.assertEqual(len(snap["reads"][f"{kind}Code"]), n)
        self.assertEqual(self.button(snap, kind)[0], "true")
        self.assertRegex(self.button(snap, kind)[1], r"^Hide the whole fileAlt\+E$" if hides else r"^Show lines? \d+( to \d+)? onlyAlt\+E$")
        self.assertIn("is-full", snap["reads"][f"{kind}Xp"][0]["cls"])

    def test_alt_e_on_each_open_row_swaps_its_code_for_the_whole_file_and_back_and_leaves_the_card_alone(self):
        self.one_of_each()
        for kind in ("caller", "test", "helper"):
            for card_name, base in (("card hidden", self.DRAWN), ("card shown", self.CARD_SHOWN)):
                with self.subTest(row=kind, card=card_name):
                    opened = [{"openDetails": "details.helper"}]
                    before, on, off = self.run_page(base + opened + [{"focusSel": self.SUMMARY[kind]}, self.ALT_E, self.ALT_E])[-3:]
                    self.assertEqual((on["prevented"], off["prevented"]), (True, True))
                    self.assert_whole(on, kind)
                    self.assertEqual(off["reads"][f"{kind}Code"], before["reads"][f"{kind}Code"])
                    self.assertEqual(self.button(off, kind), ("false", f"Show the whole file ({self.lines_of(kind)} lines)Alt+E"))
                    for snap in (on, off):
                        self.assertEqual(self.card_state(snap), self.card_state(before))
                        for other in {"caller", "test", "helper"} - {kind}:
                            self.assertEqual(snap["reads"][f"{other}Code"], before["reads"][f"{other}Code"], other)

    def test_one_press_on_a_closed_row_opens_it_on_the_whole_file(self):
        self.one_of_each()
        closed = {"caller": self.DRAWN[:2], "test": self.DRAWN[:1] + [{"openDetails": "details.tested"}], "helper": self.DRAWN}
        for kind, base in closed.items():
            with self.subTest(kind):
                before, after = self.run_page(base + [{"focusSel": self.SUMMARY[kind]}, self.ALT_E])[-2:]
                self.assertTrue(after["prevented"])
                self.assertEqual(before["reads"][f"{kind}Code"], [])
                self.assert_whole(after, kind, hides=True)
                self.assertEqual(self.card_state(after), self.card_state(before))

    def test_alt_e_on_a_link_row_does_nothing_even_when_the_linked_file_is_in_the_page(self):
        self.one_of_each()

        def with_base(payload):
            payload["files"][self.BASE] = dict(text=self.BASE_TEXT, n=6)
        for name, edit in (("file not embedded", None), ("file embedded", with_base)):
            for card_name, base in (("card hidden", self.DRAWN), ("card shown", self.CARD_SHOWN)):
                with self.subTest(name, card=card_name):
                    before, after = self.run_page(base + [{"focusSel": "a.helper"}, self.ALT_E], edit=edit)[-2:]
                    self.assertTrue(before["reads"]["link"][0]["focused"])
                    self.assertFalse(after["prevented"])
                    self.assertEqual(after["reads"], before["reads"])

    def test_a_row_whose_file_is_not_in_the_page_has_no_button_and_alt_e_does_nothing(self):
        def without(payload):
            del payload["files"][self.CONTROLLER]
        for name, base in (("open", self.DRAWN), ("closed", self.DRAWN[:2])):
            with self.subTest(name):
                before, after = self.run_page(base + [{"focusSel": self.SUMMARY["caller"]}, self.ALT_E], edit=without)[-2:]
                self.assertEqual((after["reads"]["callerBtn"], after["reads"]["callerXp"], after["prevented"]), ([], [], False))
                self.assertEqual(after["reads"], before["reads"])

    def test_a_click_on_a_row_button_swaps_the_file_both_ways(self):
        on, off = self.run_page(self.DRAWN + [{"click": self.BOX["caller"] + " > .xp > .xbtn"}, {"click": self.BOX["caller"] + " > .xp > .xbtn"}])[-2:]
        self.assert_whole(on, "caller")
        self.assertEqual(self.button(off, "caller")[0], "false")
        self.assertLess(len(off["reads"]["callerCode"]), self.lines_of("caller"))

    def test_closing_and_reopening_a_whole_row_keeps_button_and_code_agreeing(self):
        self.one_of_each()
        for kind in ("caller", "test", "helper"):
            row = self.ROWS[kind] + (" details.site" if kind != "helper" else "")
            start = self.DRAWN + [{"openDetails": "details.helper"}, {"focusSel": self.SUMMARY[kind]}, self.ALT_E, {"closeDetails": row}]
            with self.subTest(kind, reopen="click"):
                self.assert_whole(self.run_page(start + [{"openDetails": row}])[-1], kind)
            with self.subTest(kind, reopen="Alt+E"):
                s = self.run_page(start + [self.ALT_E])[-1]
                self.assertTrue(s["prevented"])
                self.assert_whole(s, kind, hides=True)
                self.assertTrue(next(r for r in s["reads"]["rows"] if r["open"] and ("helper" in r["cls"]) == (kind == "helper")))

    def test_an_unchanged_caller_file_shows_whole_without_change_marks(self):
        def drop_node(c):
            c["nodes"] = [n for n in c["nodes"] if n["id"] != "controller"]
            c["reading"] = [i for i in c["reading"] if i != "controller"]
        page = self.page(drop_node)
        page.f["files"] = [x for x in page.f["files"] if x["path"] != self.CONTROLLER]
        page.files.pop(self.CONTROLLER, None)
        payload = page.payload()
        self.BOXES = [b for b in self.BOXES if b["id"] != "controller"]
        entry = payload["files"][self.CONTROLLER]
        self.assertEqual(sorted(entry), ["n", "text"])
        self.assertEqual(entry["text"], "\n".join(DirSource(self.root.name).lines(self.CONTROLLER)))

        def unchanged(p):
            p.clear()
            p.update(payload)
        s = self.run_page(self.DRAWN + [{"focusSel": self.SUMMARY["caller"]}, self.ALT_E], edit=unchanged)[-1]
        self.assert_whole(s, "caller")

    def test_a_file_shared_by_cards_and_rows_is_read_and_embedded_once_and_a_link_helpers_file_only_as_a_link_target(self):
        self.one_of_each()

        def twice(c):
            node = next(n for n in c["nodes"] if n["id"] == "service")
            node["looks"].append(dict(node["looks"][0], title="Cancel order again"))
        with mock.patch.object(build.Page, "whole_file", autospec=True, side_effect=build.Page.whole_file) as read:
            d = self.data(twice)
        paths = [c.args[1] for c in read.call_args_list]
        self.assertEqual(sorted(paths), sorted(set(paths)))
        self.assertEqual(set(paths), set(d["files"]))
        self.assertIn(self.UNIT, d["files"])
        self.assertIn(self.BASE, {path for path, _, _ in d["nav"]["targets"]})
        self.assertIn(self.BASE, d["files"])
        self.assertTrue(d["files"][self.UNIT]["new"])

    def esc_steps(self, *steps):
        self.one_of_each()
        return self.run_page(self.CARD_SHOWN + list(steps))

    @staticmethod
    def whole(snap):
        return {k for k in ("caller", "test") if "is-full" in snap["reads"][f"{k}Xp"][0]["cls"]} | (
            {"card"} if "is-full" in snap["reads"]["cardXp"][0]["cls"] else set())

    def expand(self, *kinds):
        at = {"card": {"focusSel": ".looks > li > h4"}, "caller": {"focusSel": self.SUMMARY["caller"]}, "test": {"focusSel": self.SUMMARY["test"]}}
        return [step for k in kinds for step in (at[k], self.ALT_E)]

    def test_escape_collapses_the_focused_rows_whole_file_first_and_closes_the_drawer_only_when_none_shows(self):
        focus = {"focusSel": self.SUMMARY["caller"]}
        snaps = self.esc_steps(*self.expand("card", "caller", "test"), focus, self.ESC, self.ESC, self.ESC, self.ESC)
        four = snaps[-4:]
        self.assertEqual(self.whole(snaps[-5]), {"card", "caller", "test"})
        # the focused row first though the test expanded later, then the held card's own excerpt, then what is left
        self.assertEqual([self.whole(s) for s in four[:3]], [{"card", "test"}, {"test"}, set()])
        self.assertEqual([s["drawerOpen"] for s in four], [True, True, True, False])

    def test_escape_from_the_drawer_title_takes_the_whole_file_expanded_last(self):
        snaps = self.esc_steps(*self.expand("test", "caller"), {"focusSel": "#d-title"}, self.ESC)
        self.assertEqual(self.whole(snaps[-1]), {"test"})

    def test_escape_skips_a_whole_file_inside_a_closed_row_and_closes_the_drawer(self):
        # a reader closes a row from its summary, which then holds the focus
        snaps = self.esc_steps(*self.expand("caller"), {"focusSel": self.SUMMARY["caller"]}, {"closeDetails": "details.callers details.site"}, self.ESC)
        self.assertFalse(snaps[-1]["drawerOpen"])


class WayBack(WholeTestFixture):
    """What Alt+E, Esc and the button under the code do on a whole file, and which box Alt+E picks, run by page.js in node."""
    BASE, BASE_TEXT = HelperRows.BASE, HelperRows.BASE_TEXT
    unit, one_of_each = HelperRows.unit, HelperRows.one_of_each
    BOXES, run_page = WholeTestPage.BOXES, WholeTestPage.run_page
    ALT_E, ESC = RowWholeFile.ALT_E, RowWholeFile.ESC
    ROWS = {"caller": "details.callers details.site", "test": "details.tested details.site", "helper": "details.helper"}
    SUMMARY, BOX, DRAWN, CARD_SHOWN = RowWholeFile.SUMMARY, RowWholeFile.BOX, RowWholeFile.DRAWN, RowWholeFile.CARD_SHOWN
    # each kind of row drawn and closed, the rows above it open
    CLOSED = {"caller": DRAWN[:2], "test": DRAWN[:1] + [{"openDetails": "details.tested"}], "helper": DRAWN}
    H4, SHOW = ".looks > li > h4", ".looks > li > .acts > .show"
    CARD_BUTTON = ".looks > li > .xp > .xbtn"
    CARD_CLOSED = [{"open": "service"}]
    READS = {**RowWholeFile.READS, **{f"{k}Sum": v for k, v in SUMMARY.items()}, "h4": H4, "show": SHOW, "cardBtn": CARD_BUTTON,
             "cardLines": ".looks > li > .ex .ln"}
    DRAWER = {"focusSel": "#drawer"}
    SCROLL_TOP = {"run": "document.getElementById('drawer').scrollTop"}
    button, lines_of, assert_whole, card_state = RowWholeFile.button, RowWholeFile.lines_of, RowWholeFile.assert_whole, staticmethod(RowWholeFile.card_state)
    FRAME, layout = WholeTestPage.FRAME, WholeTestPage.layout

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(HERE), "assets", "page.js")) as fh:
            cls.js = fh.read()

    def setUp(self):
        super().setUp()
        self.one_of_each()

    @staticmethod
    def key(code, **mods):
        return {"key": dict(code=code, key=code, **mods)}

    def row_open(self, kind):
        return {"run": f"!!document.querySelector({json.dumps(self.ROWS[kind])}).open"}

    def card(self, snap, k=0):
        ex = snap["reads"]["card"][k]
        return "hidden" if ex["hidden"] else "whole" if "full" in ex["cls"] else "excerpt"

    def assert_card_closed(self, snap):
        self.assertEqual(self.card(snap), "hidden")
        self.assertEqual(snap["reads"]["show"][0]["expanded"], "false")
        self.assertRegex(snap["reads"]["show"][0]["text"], r"^Show lines \d+ to \d+")
        self.assertTrue(snap["reads"]["cardXp"][0]["hidden"])

    # --- the second Alt+E undoes the first ----------------------------------------
    def test_alt_e_twice_on_a_closed_row_closes_it_again_with_focus_on_its_summary_and_the_drawer_where_it_was(self):
        for kind in ("caller", "test", "helper"):
            row = self.ROWS[kind]
            frame = self.layout(dict(sel=row, top=800, height=30), dict(sel=f"{row} .ln", top=1200, height=20), scroll_top=500)
            with self.subTest(kind):
                steps = self.CLOSED[kind] + [frame, {"focusSel": self.SUMMARY[kind]}, self.ALT_E, {"toggle": row}, self.ALT_E, {"toggle": row},
                                             self.row_open(kind), self.SCROLL_TOP]
                on, _, off, toggled, open_, top = self.run_page(steps)[-6:]
                self.assert_whole(on, kind, hides=True)
                self.assertTrue(off["prevented"])
                self.assertIs(open_["result"], False)
                self.assertTrue(off["reads"][f"{kind}Sum"][0]["focused"])
                self.assertEqual(top["result"], 500)
                # the toggle event of that close leaves the drawer there, though the summary is below the visible part
                self.assertEqual(toggled["scrolls"], [])

    def test_a_row_that_moves_when_it_opens_is_scrolled_back_to_where_the_drawer_started(self):
        frame = self.layout(dict(sel="details.helper[open]", top=897, height=130), dict(sel="details.helper", top=800, height=30), scroll_top=500)
        steps = self.DRAWN + [frame, {"focusSel": self.SUMMARY["helper"]}, self.ALT_E, {"toggle": "details.helper"}, self.ALT_E, self.SCROLL_TOP]
        self.assertEqual(self.run_page(steps)[-1]["result"], 500)

    def test_alt_e_twice_on_a_card_with_hidden_lines_hides_them_again_with_focus_on_the_title_and_the_drawer_where_it_was(self):
        frame = self.layout(dict(sel=".looks > li", top=800, height=400), dict(sel=".looks .ex .ln", top=1200, height=20), scroll_top=500)
        steps = self.CARD_CLOSED + [frame, {"focusSel": self.H4}, self.ALT_E, self.ALT_E, self.SCROLL_TOP]
        on, off, top = self.run_page(steps)[-3:]
        self.assertEqual((self.card(on), on["reads"]["show"][0]["expanded"]), ("whole", "true"))
        self.assertEqual(on["reads"]["cardBtn"][0]["text"], "Hide the whole fileAlt+E")
        self.assertTrue(off["prevented"])
        self.assert_card_closed(off)
        self.assertTrue(off["reads"]["h4"][0]["focused"])
        self.assertEqual(top["result"], 500)

    def test_alt_e_twice_on_a_card_with_shown_lines_returns_to_the_excerpt_with_the_drawer_where_it_was(self):
        frame = self.layout(dict(sel=".looks > li", top=800, height=400), dict(sel=".looks .ex .ln", top=1200, height=20), scroll_top=500)
        steps = self.CARD_CLOSED + [{"click": self.SHOW}, frame, {"focusSel": self.H4}, self.ALT_E, self.ALT_E, self.SCROLL_TOP]
        on, off, top = self.run_page(steps)[-3:]
        self.assertEqual((self.card(on), self.card(off), top["result"]), ("whole", "excerpt", 500))
        # the whole file came with the drawer scrolled to the card's first own line, 12 under the sticky header
        self.assertEqual([c["top"] for c in on["scrolls"]], [1200 - 40 - 12])

    def test_the_whole_file_and_its_button_are_drawn_apart_and_hidden_together_by_alt_l(self):
        steps = self.CARD_CLOSED + [{"focusSel": self.H4}, self.ALT_E, self.key("KeyL", alt=True)]
        on, hidden = self.run_page(steps)[-2:]
        self.assertEqual(len(on["reads"]["cardBtn"]), 1)
        self.assertNotIn("button.xbtn", [k for c in on["reads"]["card"] for k in c["kids"]])
        self.assertIn("is-full", on["reads"]["cardXp"][0]["cls"])
        self.assertEqual((self.card(hidden), hidden["reads"]["cardXp"][0]["hidden"]), ("hidden", True))

    # --- Esc and the button do what Alt+E does ------------------------------------
    def test_escape_and_the_button_close_a_row_that_alt_e_opened(self):
        for kind in ("caller", "test", "helper"):
            back = {"escape": self.ESC, "button": {"click": f"{self.BOX[kind]} > .xp > .xbtn"}}
            for name, step in back.items():
                with self.subTest(kind, way=name):
                    steps = self.CLOSED[kind] + [{"focusSel": self.SUMMARY[kind]}, self.ALT_E, step, self.row_open(kind)]
                    off, open_ = self.run_page(steps)[-2:]
                    self.assertIs(open_["result"], False)
                    self.assertTrue(off["reads"][f"{kind}Sum"][0]["focused"])
                    self.assertTrue(off["drawerOpen"])

    def test_escape_and_the_button_hide_a_card_that_alt_e_showed(self):
        for name, step in (("escape", self.ESC), ("button", {"click": self.CARD_BUTTON})):
            with self.subTest(name):
                off = self.run_page(self.CARD_CLOSED + [{"focusSel": self.H4}, self.ALT_E, step])[-1]
                self.assert_card_closed(off)
                self.assertTrue(off["reads"]["h4"][0]["focused"])
                self.assertTrue(off["drawerOpen"])

    def test_escape_and_the_button_return_an_open_row_to_its_own_lines(self):
        for kind in ("caller", "test", "helper"):
            back = {"escape": self.ESC, "button": {"click": f"{self.BOX[kind]} > .xp > .xbtn"}}
            opened = [{"openDetails": "details.helper"}]
            for name, step in back.items():
                with self.subTest(kind, way=name):
                    before, on, off, open_ = self.run_page(
                        self.DRAWN + opened + [{"focusSel": self.SUMMARY[kind]}, self.ALT_E, step, self.row_open(kind)])[-4:]
                    self.assertIs(open_["result"], True)
                    self.assertEqual(self.button(off, kind)[0], "false")
                    self.assertLess(len(off["reads"][f"{kind}Code"]), self.lines_of(kind))

    # --- closing any other way forgets --------------------------------------------
    def test_a_row_closed_and_reopened_without_alt_e_goes_back_to_its_own_lines(self):
        for kind in ("caller", "test", "helper"):
            row, summary = self.ROWS[kind], self.SUMMARY[kind]
            whole = self.CLOSED[kind] + [{"focusSel": summary}, self.ALT_E, {"toggle": row}, {"focusSel": summary}]
            ways = {"click": [{"click": summary}, {"closeDetails": row}, {"click": summary}, {"openDetails": row}],
                    "arrows": [self.key("ArrowLeft"), {"toggle": row}, self.key("ArrowRight"), {"toggle": row}]}
            for name, steps in ways.items():
                with self.subTest(kind, way=name):
                    reopened, off, open_ = self.run_page(whole + steps + [self.ALT_E, self.row_open(kind)])[-3:]
                    self.assert_whole(reopened, kind)
                    self.assertIs(open_["result"], True)
                    self.assertEqual(self.button(off, kind)[0], "false")
                    self.assertLess(len(off["reads"][f"{kind}Code"]), self.lines_of(kind))

    def test_a_row_closed_by_hand_and_reopened_by_alt_e_closes_again_on_the_next(self):
        for kind in ("caller", "test", "helper"):
            row, summary = self.ROWS[kind], self.SUMMARY[kind]
            with self.subTest(kind):
                steps = self.CLOSED[kind] + [{"focusSel": summary}, self.ALT_E, {"toggle": row}, {"focusSel": summary},
                                             self.key("ArrowLeft"), {"toggle": row}, self.ALT_E, {"toggle": row}, self.ALT_E, self.row_open(kind)]
                s = self.run_page(steps)
                self.assert_whole(s[-4], kind, hides=True)
                self.assertIs(s[-1]["result"], False)

    def test_a_card_hidden_by_alt_l_then_alt_e_shows_the_whole_file_and_the_next_hides_it(self):
        steps = self.CARD_CLOSED + [{"focusSel": self.H4}, self.ALT_E, self.key("KeyL", alt=True), {"focus": "body"}, self.ALT_E, self.ALT_E]
        again, off = self.run_page(steps)[-2:]
        self.assertEqual(self.card(again), "whole")
        self.assertEqual(again["reads"]["cardBtn"][0]["text"], "Hide the whole fileAlt+E")
        self.assert_card_closed(off)

    def test_a_card_hidden_and_shown_without_alt_e_goes_back_to_its_excerpt(self):
        click, alt_l = {"click": self.SHOW}, self.key("KeyL", alt=True)
        ways = {"click": [click, click], "alt_l": [alt_l, alt_l], "arrows": [self.key("ArrowLeft"), self.key("ArrowRight")]}
        for name, steps in ways.items():
            with self.subTest(name):
                shown, off = self.run_page(self.CARD_CLOSED + [{"focusSel": self.H4}, self.ALT_E, {"focusSel": self.H4}, *steps, self.ALT_E])[-2:]
                self.assertEqual(self.card(shown), "whole")
                self.assertRegex(shown["reads"]["cardBtn"][0]["text"], r"^Show lines \d+ to \d+ only")
                self.assertEqual(self.card(off), "excerpt")

    # --- which box Alt+E acts on --------------------------------------------------
    def test_a_card_walked_away_from_is_still_the_one_alt_e_hid(self):
        def twice(c):
            node = next(n for n in c["nodes"] if n["id"] == "service")
            node["looks"].append(dict(node["looks"][0], title="Cancel order again"))
        second = {"focusSel": '.show[data-k="1"]'}
        steps = self.CARD_CLOSED + [second, self.ALT_E, self.key("KeyL", alt=True), {"focus": "body"}, self.ALT_E]
        s = self.run_page(steps, mutate=twice)[-1]
        self.assertEqual((self.card(s, 0), self.card(s, 1)), ("hidden", "whole"))

    def rows_on_screen(self, caller=200, test=350, card=60):
        return self.layout(dict(sel="details.callers .ex", top=caller, height=100), dict(sel="details.tested .ex", top=test, height=100),
                           dict(sel=".looks > li > .ex", top=card, height=100), scroll_top=0)

    def test_after_a_click_in_an_open_rows_code_alt_e_from_the_drawer_acts_on_that_row_and_no_card(self):
        steps = self.CARD_SHOWN + [self.rows_on_screen(), {"focusSel": self.SUMMARY["test"]}, self.ALT_E,
                                   {"openDetails": self.ROWS["caller"]}, {"click": f"{self.BOX['test']} > .ex .cl"}, self.DRAWER, self.ALT_E]
        before, s = self.run_page(steps)[-2:]
        self.assertTrue(s["prevented"])
        self.assertEqual(self.button(s, "test")[0], "false")
        self.assertEqual(self.button(s, "caller")[0], "false")
        self.assertEqual(self.card_state(s), self.card_state(before))

    def test_alt_e_from_the_drawer_takes_the_card_last_expanded_over_the_one_walked_to(self):
        def twice(c):
            node = next(n for n in c["nodes"] if n["id"] == "service")
            node["looks"].append(dict(node["looks"][0], title="Cancel order again"))
        frame = self.layout(dict(sel="#ex-0", top=60, height=100), dict(sel="#ex-1", top=300, height=100), scroll_top=0)
        steps = self.CARD_CLOSED + [frame, {"click": '.show[data-k="1"]'}, self.DRAWER, self.ALT_E]
        s = self.run_page(steps, mutate=twice)[-1]
        self.assertEqual((self.card(s, 0), self.card(s, 1)), ("hidden", "whole"))

    def test_a_box_scrolled_out_of_view_is_passed_over_for_the_card_walked_to(self):
        steps = self.CARD_SHOWN + [self.rows_on_screen(test=2000), self.DRAWER, self.ALT_E]
        s = self.run_page(steps)[-1]
        self.assertEqual(self.card(s), "whole")
        self.assertEqual(self.button(s, "test")[0], "false")

    def test_with_no_card_to_take_alt_e_takes_the_open_row_with_the_most_room(self):
        def no_whole_card(payload):
            payload["nodes"]["service"]["look"][0]["code"]["whole"] = False
        steps = self.CARD_SHOWN + [self.rows_on_screen(test=2000), self.DRAWER, self.ALT_E]
        s = self.run_page(steps, edit=no_whole_card)[-1]
        self.assertTrue(s["prevented"])
        self.assertEqual((self.button(s, "caller")[0], self.button(s, "test")[0]), ("true", "false"))


class NotesScript:
    """The text of notes.js, so a test can cut functions out of it and run them where the drawer or boxes they need exist."""

    @staticmethod
    def source():
        with open(os.path.join(os.path.dirname(HERE), "assets", "notes.js")) as fh:
            return fh.read()

    @classmethod
    def cut(cls, start, end):
        js = cls.source()
        return js[js.index(start):js.index(end)]


class LinesShownByARow(WholeTestFixture):
    """A note's lines that no card shows are reached through the caller row of their file."""
    BOXES, run_page = WholeTestPage.BOXES, WholeTestPage.run_page
    READS = RowWholeFile.READS

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(HERE), "assets", "page.js")) as fh:
            page = fh.read()
        line = lambda name: next(x for x in NotesScript.source().splitlines() if x.startswith(f"  const {name} = "))
        cls.js = page + "\n(() => {\n  const D = JSON.parse(document.getElementById('route-data').textContent);\n" + "\n".join(
            line(n) for n in ("info", "openEx", "shows")) + "\n" + NotesScript.cut(
            "  const frame = ", "  async function rowFor(n)") + "  window.prfShow = showExcerpt;\n})();"

    def show(self, a, b, path=None):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        expr = f"prfShow({json.dumps(dict(path=path or self.CONTROLLER, a=a, b=b))}).then(e => e && [e.id, e.dataset.path])"
        payload = self.data()
        for look in payload["nodes"]["controller"]["look"]:
            look["code"] = None  # else the controller's own card shows these lines and no row is needed
        scenario = dict(boxes=self.BOXES, payload=payload, steps=[{"run": expr}], reads=self.READS, summaryToggles=True)
        r = subprocess.run(["node", os.path.join(HERE, "map_keys_harness.js")], input=json.dumps({"js": self.js, "scenario": scenario}),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)[-1]

    def caller(self):
        [site] = [s for s in self.data()["sites"].values() if s["path"] == self.CONTROLLER]
        return site

    def test_lines_in_a_rows_own_code_open_the_row_without_expanding_it(self):
        site = self.caller()
        s = self.show(site["lines"][0], site["lines"][0])
        self.assertRegex(s["result"][0], r"^exr-\d+$")
        self.assertEqual(s["result"][1], self.CONTROLLER)
        self.assertEqual([b["expanded"] for b in s["reads"]["callerBtn"]], ["false"])

    def test_lines_outside_a_rows_own_code_open_the_row_on_its_whole_file(self):
        self.assertGreater(self.caller()["start"], 1)
        s = self.show(1, 1)
        self.assertRegex(s["result"][0], r"^exr-\d+$")
        self.assertEqual(s["result"][1], self.CONTROLLER)
        self.assertEqual([b["expanded"] for b in s["reads"]["callerBtn"]], ["true"])

    def test_lines_of_a_file_the_page_does_not_hold_show_nothing(self):
        self.assertIsNone(self.show(1, 1, "no/such/File.java")["result"])


class EditUsesItsOwnBox(unittest.TestCase):
    """One file can show in a card and in a row. startEdit of notes.js run in node with two boxes holding the note's lines."""

    def edit_in(self, from_box):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        js = NotesScript.source()
        fn = js[js.index("  function startEdit(id, from) {"):js.index("  function saveNote(")]
        lines = [x for x in js.splitlines() if x.startswith(("  const info = ", "  const openEx = ", "  const shows = "))]
        driver = ("const box = name => ({name, dataset: {path: 'f', start: '1'}, isConnected: true, hidden: false, closest: () => null,"
                  " getClientRects: () => [1], querySelectorAll: () => [1, 2, 3]});\n"
                  "const boxes = [box('card'), box('row')], document = {querySelectorAll: () => boxes}, painted = [];\n"
                  "const notes = [{id: 1, path: 'f', a: 2, b: 2, body: 'x'}]; let sel = null, editing, draft; const paint = e => painted.push(e.name);\n"
                  + "\n".join(lines) + "\n" + fn + f"startEdit(1, {from_box}); process.stdout.write(JSON.stringify([sel.ex.name, painted]));")
        r = subprocess.run(["node", "-e", driver], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_composer_opens_in_the_box_edit_was_clicked_in(self):
        self.assertEqual(self.edit_in("boxes[1]"), ["row", ["row"]])

    def test_without_a_box_it_opens_in_the_first_one_that_shows_the_lines(self):
        self.assertEqual(self.edit_in("undefined"), ["card", ["card"]])


class NotesOutsideTheChange(GitHubTrayCase):
    """A note on a file the pull request does not change goes into the review's own text, GitHub takes no comment on it. extra=() leaves src/A.java out of the change."""
    OUTSIDE = "Rename this.\n\nLines 3 to 3 of `src/A.java`:\n```java\nint a = 1;\n```"

    def outside(self, **scenario):
        return self.run_tray(extra=(), ranges={}, **scenario)

    def mixed(self):
        notes = [dict(id=1, node="n", path="src/A.java", lang="java", a=3, b=3, body="Rename this.", quote=["int a = 1;"]),
                 dict(id=2, node="n", path="src/B.java", lang="java", a=4, b=4, body="And this.", quote=["int b = 2;"])]
        return {f"pr-focus-notes:{self.head}": json.dumps(notes)}

    def review_calls(self, out):
        return [c["input"] for c in out["calls"]["mcp"] if c["tool"] in self.WRITES]

    def test_the_page_lists_the_changed_files(self):
        html = self.page({})
        data = json.loads(next(t for t in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S) if t.strip().startswith("{")))
        self.assertEqual(data["notes"]["github"]["changed"], [f["path"] for f in self.facts["files"]] + ["src/A.java"])

    def test_it_is_submitted_in_the_review_body_and_not_added_as_a_comment(self):
        out = self.outside(mcp=self.mcp(), can="writers_only", clicks=[".tr-send"], store=self.one_note())
        self.assertEqual(self.writes(out), [("pull_request_review_write", "create"), ("pull_request_review_write", "submit_pending")])
        self.assertEqual(self.review_calls(out)[1]["body"], self.OUTSIDE)
        self.assertEqual(out["final"]["status"], "Posted 1 note. ")
        self.assertEqual(json.loads(out["store"].get(f"pr-focus-notes:{self.head}") or "[]"), [])

    def test_a_note_on_a_changed_file_stays_a_comment_beside_it(self):
        out = self.run_tray(extra=("src/B.java",), mcp=self.mcp(), can="writers_only", clicks=[".tr-send"], store=self.mixed())
        _, comment, submit = self.review_calls(out)
        self.assertEqual((comment["path"], submit["body"]), ("src/B.java", self.OUTSIDE))
        self.assertEqual(out["final"]["status"], "Posted 2 notes. ")

    def test_a_review_of_changed_files_alone_has_no_body(self):
        out = self.posting()
        self.assertNotIn("body", self.review_calls(out)[-1])

    def test_a_failed_submit_keeps_the_note_and_the_retry_sends_the_body(self):
        out = self.outside(mcp=self.fails("pull_request_review_write", nth=2, code="boom", message="bad"), can="writers_only",
                           clicks=[".tr-send", ".tr-send"], store=self.one_note())
        self.assertEqual(out["after"][0]["listed"], 1)
        submits = [c for c in self.review_calls(out) if c.get("method") == "submit_pending"]
        self.assertEqual([c["body"] for c in submits], [self.OUTSIDE] * 2)
        self.assertEqual(out["final"]["status"], "Posted 1 note. ")

    def test_the_gh_command_puts_it_in_the_body_and_keeps_the_other_as_a_comment(self):
        out = self.run_tray(extra=("src/B.java",), ranges={"src/B.java": [[1, 20]]}, mcp=None, can="writers_only", clicks=[".tr-send"], store=self.mixed())
        data = GhCommand.parse(out["read"]["clipboard"][0])[3]
        self.assertEqual(data["body"], self.OUTSIDE)
        self.assertEqual(data["comments"], [{"path": "src/B.java", "body": "And this.", "line": 4, "side": "RIGHT"}])

    def test_the_message_asking_claude_to_post_puts_it_in_the_body(self):
        out = self.outside(mcp=None, can="available", store=dict(self.one_note(), **{self.KEY: "github"}), clicks=[".tr-send"])
        text = out["calls"]["sends"][0]["text"]
        data = json.loads(text[text.index("\n{") + 1:])
        self.assertEqual((data.get("body"), data["comments"]), (self.OUTSIDE, []))

    def test_the_tray_does_not_call_it_a_file_comment(self):
        out = self.outside(mcp=self.mcp(), can="writers_only", store=self.one_note())["final"]
        self.assertNotIn("file comment", out["files"])


if __name__ == "__main__":
    unittest.main()
