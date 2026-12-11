"""Tests of the stored-data part of pr-focus. A fake extractor reads `schema.txt`, one `name type` per line, from a
before and an after directory: a removed name is breaking, a changed type is check, an added name is compatible.
Run: python3 test_stored.py"""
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

import build                                       # noqa: E402
import facts                                       # noqa: E402
import pr_focus                                    # noqa: E402
import stored                                      # noqa: E402
import validate                                    # noqa: E402
from source import DirPairSource, DirSource, GitSource  # noqa: E402

FIXTURE = os.path.join(HERE, "..", "fixtures", "layered-java")
BEFORE = "gone text\nkept text\nretyped int\n"
AFTER = "kept text\nretyped long\nfresh text\n"
GONE, RETYPED, FRESH = "fake:gone#removed", "fake:retyped#retyped", "fake:fresh#added"


def columns(text):
    return {line.split()[0]: (line.split()[1], n) for n, line in enumerate(text.splitlines(), 1) if line.strip()}


def fake(src, flip=False):
    if "schema.txt" not in src.all_files():
        return None
    old, new = columns(src.base_text("schema.txt")), columns(src.text("schema.txt"))
    found = []

    def add(rule, level, name, before, after, side, line):
        found.append(stored.finding("fake", rule, level, name, name, f"The column {name} was {rule}.", before, after,
                                    [stored.evidence("schema.txt", line, side)]))

    for name in old.keys() - new.keys():
        add("removed", "breaking", name, old[name][0], None, "base", old[name][1])
    for name in old.keys() & new.keys():
        if old[name][0] != new[name][0]:
            add("retyped", "check", name, old[name][0], new[name][0], "head", new[name][1])
    for name in new.keys() - old.keys():
        add("added", "compatible", name, None, new[name][0], "head", new[name][1])
    unread = [dict(path="b.bin", reason="binary"), dict(path="a.bin", reason="binary")]
    limits = ["Views are not read.", "Triggers are not read."]
    step = -1 if flip else 1
    return dict(name="fake", limitations=limits[::step], not_checked=unread[::step], findings=sorted(found, key=lambda f: f["id"])[::step])


def write(root, path, text):
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write(text)


class Pair(unittest.TestCase):
    """The layered-java fixture added on top of a before directory that holds only the schema."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.before, self.after = os.path.join(self.tmp, "before"), os.path.join(self.tmp, "after")
        shutil.copytree(os.path.join(FIXTURE, "src"), os.path.join(self.after, "src"))
        write(self.before, "schema.txt", BEFORE)
        write(self.after, "schema.txt", AFTER)
        patch = mock.patch.object(stored, "EXTRACTORS", [fake])
        patch.start()
        self.addCleanup(patch.stop)
        with open(os.path.join(FIXTURE, "content.json")) as fh:
            self.content = json.load(fh)
        self.content["skipped"].append(dict(path="schema.txt", reason="the stored-data section covers it"))

    def compute(self):
        src = DirPairSource(self.before, self.after)
        f = facts.compute(src)
        f["source"] = dict(kind="pair", before=self.before, after=self.after)
        return f, src


class Findings(unittest.TestCase):
    def test_one_finding_per_id_keeps_the_most_severe_level_and_all_evidence(self):
        def one(level, line, side):
            return stored.finding("x", "r", level, "t", "t", level, evidence=[stored.evidence("f", line, side)])

        rows = [one("check", 9, "base"), one("breaking", 2, "head"), one("breaking", 2, "head")]
        got = stored.merged(rows)
        self.assertEqual([f["level"] for f in got], ["breaking"])
        self.assertEqual([(e["side"], e["line"]) for e in got[0]["evidence"]], [("head", 2), ("base", 9)])
        self.assertEqual(stored.merged(rows[::-1]), got)

    def test_an_unknown_level_is_refused(self):
        with self.assertRaises(ValueError):
            stored.finding("x", "r", "severe", "t", "t", "why")


class Facts(Pair):
    def test_findings_are_ordered_most_severe_first_with_base_url(self):
        data = self.compute()[0]["stored_data"]
        self.assertEqual([f["id"] for f in data["findings"]], [GONE, RETYPED, FRESH])
        self.assertEqual(data["base_url"], "https://example.invalid/repo/blob/base/")

    def test_no_key_without_extractors_or_when_none_applies(self):
        with mock.patch.object(stored, "EXTRACTORS", []):
            f = self.compute()[0]
        self.assertNotIn("stored_data", f)
        self.assertNotIn("stored_data", facts.skeleton(f))
        os.remove(os.path.join(self.after, "schema.txt"))
        self.assertNotIn("stored_data", self.compute()[0])

    def test_skeleton_has_a_todo_for_breaking_findings_only(self):
        self.assertEqual(facts.skeleton(self.compute()[0])["stored_data"], {GONE: "TODO"})

    def test_skeleton_has_no_key_when_nothing_is_breaking(self):
        write(self.after, "schema.txt", BEFORE + "fresh text\n")
        f = self.compute()[0]
        self.assertTrue(f["stored_data"]["findings"])
        self.assertNotIn("stored_data", facts.skeleton(f))

    def test_facts_json_is_byte_identical_whatever_order_the_extractor_answers_in(self):
        written = []
        for flip in (False, True):
            out = os.path.join(self.tmp, f"out{flip}")
            with mock.patch.object(stored, "EXTRACTORS", [lambda src, flip=flip: fake(src, flip)]):
                facts.save(self.compute()[0], out)
            with open(os.path.join(out, "facts.json"), "rb") as fh:
                written.append(fh.read())
        self.assertEqual(written[0], written[1])
        self.assertIn(GONE.encode(), written[0])


class Validate(Pair):
    def errors(self, whys):
        f, src = self.compute()
        c = copy.deepcopy(self.content)
        if whys is not None:
            c["stored_data"] = whys
        return validate.check(c, f, src, FIXTURE)[0]

    def assert_one_error(self, whys, *parts):
        errors = self.errors(whys)
        self.assertEqual(len(errors), 1, errors)
        for part in ("stored_data", *parts):
            self.assertIn(part, errors[0])

    def sourced(self):
        return copy.deepcopy(self.content["nodes"][0]["why"])

    def test_a_breaking_finding_without_a_why_is_an_error_and_the_others_need_none(self):
        self.assert_one_error(None, GONE, "needs a why")

    def test_unwritten_and_a_quoted_source_both_satisfy_a_breaking_finding(self):
        self.assertEqual(self.errors({GONE: {"unwritten": True, "about": "the removal"}}), [])
        self.assertEqual(self.errors({GONE: self.sourced()}), [])

    def test_no_choice_is_an_error_on_any_level(self):
        self.assert_one_error({GONE: {"no_choice": "just removed"}}, GONE, "not no_choice")
        self.assert_one_error({GONE: {"unwritten": True}, FRESH: {"no_choice": "new"}}, FRESH, "not no_choice")

    def test_a_why_for_an_unknown_finding_is_an_error(self):
        self.assert_one_error({GONE: {"unwritten": True}, "fake:nope#removed": {"unwritten": True}}, "nope", "not a finding")

    def test_a_quote_that_is_not_in_the_source_is_an_error(self):
        why = dict(self.sourced(), quote="Never written by anyone.")
        self.assert_one_error({GONE: why}, GONE, "does not contain the quote")

    def test_an_empty_list_or_a_todo_string_is_not_a_why(self):
        self.assert_one_error({GONE: []}, GONE)
        self.assertEqual(self.errors({GONE: "TODO"}), ["content: still holds TODO from the skeleton"])

    def test_stored_data_that_is_not_an_object_is_an_error(self):
        self.assert_one_error([], "is an object")


class Page(Pair):
    def render(self, whys=None):
        f, src = self.compute()
        c = copy.deepcopy(self.content)
        c["stored_data"] = whys or {GONE: {"unwritten": True, "about": "dropping gone"}}
        page = build.Page(c, f, src, FIXTURE)
        return page, page.render()

    def section(self, html):
        start = html.index('<section class="band stored"')
        return html[start:html.index("</section>", start)]

    def test_section_follows_the_summary_and_precedes_the_map(self):
        html = self.render()[1]
        self.assertLess(html.index("A customer can cancel an order"), html.index("<h2>Stored data</h2>"))
        self.assertLess(html.index("<h2>Stored data</h2>"), html.index('class="node'))

    def test_no_section_and_no_stored_css_without_findings(self):
        self.assertIn(".finding", self.render()[1])
        write(self.after, "schema.txt", BEFORE)
        f, src = self.compute()
        self.assertEqual(f["stored_data"]["findings"], [])
        html = build.Page(self.content, f, src, FIXTURE).render()
        self.assertNotIn("Stored data", html)
        self.assertNotIn(".finding", html)

    def test_each_level_is_a_word_with_a_glyph(self):
        section = self.section(self.render()[1])
        for level, glyph in (("breaking", "✕"), ("check", "?"), ("compatible", "✓")):
            self.assertIn(f'<i aria-hidden="true">{glyph}</i> {level}</span>', section)
            self.assertIn(f'<i aria-hidden="true">{glyph}</i> 1 {level}</span>', section)

    def test_only_compatible_findings_are_collapsed(self):
        section = self.section(self.render()[1])
        shown, collapsed = section.split("<details")
        collapsed, rest = collapsed.split("</details>")
        self.assertNotIn(" open", collapsed.split(">")[0])
        self.assertIn("Compatible changes (1)", collapsed)
        self.assertIn("<code>fresh</code>", collapsed)
        self.assertNotIn("<code>fresh</code>", shown + rest)
        self.assertIn("<code>gone</code>", shown)
        self.assertIn("<code>retyped</code>", shown)

    def test_not_checked_lists_unread_files_and_limitations(self):
        left = self.section(self.render()[1]).split("<h3>Not checked</h3>")[1]
        for text in ("<code>a.bin</code>: binary", "<code>b.bin</code>: binary", "Views are not read.", "Triggers are not read."):
            self.assertIn(text, left)

    def test_evidence_links_to_the_side_it_comes_from(self):
        section = self.section(self.render()[1])
        self.assertIn('href="https://example.invalid/repo/blob/base/schema.txt#L1"', section)
        self.assertIn("schema.txt line 1 before</a>", section)
        self.assertIn('href="https://example.invalid/repo/blob/head/schema.txt#L2"', section)
        self.assertIn("schema.txt line 2</a>", section)

    def test_stored_names_and_values_are_escaped(self):
        write(self.before, "schema.txt", "<img> <old>\n")
        write(self.after, "schema.txt", "<img> <script>\n")
        section = self.section(self.render({"fake:<img>#retyped": {"unwritten": True, "about": "<b>x</b>"}})[1])
        for raw in ("<img>", "<old>", "<script>", "<b>x</b>"):
            self.assertNotIn(raw, section)
        for escaped in ("<code>&lt;img&gt;</code>", "<code>&lt;old&gt;</code>", "<code>&lt;script&gt;</code>", "&lt;b&gt;x"):
            self.assertIn(escaped, section)

    def test_an_evidence_path_cannot_break_out_of_its_link(self):
        f, src = self.compute()
        f["stored_data"]["findings"][0]["evidence"] = [stored.evidence('a"><img src=x>.sql', 1, "head")]
        c = dict(self.content, stored_data={GONE: {"unwritten": True}})
        section = self.section(build.Page(c, f, src, FIXTURE).render())
        self.assertNotIn("<img", section)
        self.assertNotIn('a">', section)

    def test_the_why_shows_on_the_page_and_in_the_prose_to_gate(self):
        page, html = self.render()
        self.assertIn("No reason is written down for dropping gone.", self.section(html))
        self.assertIn("Why. No reason is written down for dropping gone.", page.prose())


class SinceOnAPair(Pair):
    def since(self, after_schema):
        out = os.path.join(self.tmp, "out")
        facts.save(self.compute()[0], out)
        with open(os.path.join(out, "facts.json")) as fh:
            earlier = json.load(fh)
        write(self.after, "schema.txt", after_schema)
        now = self.compute()[0]
        src = pr_focus.open_source(earlier)
        self.assertIsInstance(src, DirPairSource)
        self.assertEqual(src.base_text("schema.txt"), BEFORE)
        self.assertEqual(src.text("schema.txt"), after_schema)
        return validate.since(self.content, earlier, now, src, src)

    def test_a_finding_whose_evidence_line_only_moved_is_not_listed(self):
        self.assertEqual(self.since("fresh text\nkept text\nretyped long\n"), [])

    def test_new_and_changed_findings_are_listed(self):
        self.assertEqual(self.since("retyped bool\nfresh text\n"), [
            "stored data: new breaking finding fake:kept#removed",
            f"stored data: changed check finding {RETYPED}",
        ])


class PairChange(Pair):
    def test_added_modified_and_deleted_files_and_their_changed_lines(self):
        write(self.before, "old.txt", "x\n")
        src = DirPairSource(self.before, self.after)
        status = {p: s for s, p in src.changed()}
        self.assertEqual((status["old.txt"], status["schema.txt"]), ("D", "M"))
        self.assertEqual(sum(s == "A" for s in status.values()), len(status) - 2)
        self.assertEqual(src.changed_lines()["schema.txt"], {2, 3})
        self.assertNotIn("old.txt", src.changed_lines())
        self.assertIn("+fresh text", src.diff_text())


class BaseOfAGitSource(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        self.git("init", "-q", "-b", "main", ".")
        self.commit("schema.txt", "fork\n")
        self.fork = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "-b", "change")
        self.commit("schema.txt", "head\n")
        self.commit("added.txt", "new\n")
        self.git("checkout", "-q", "main")
        self.commit("schema.txt", "tip\n")
        self.commit("later.txt", "later\n")
        self.src = GitSource("change", "main", remote_url="https://example.invalid/acme/shop.git", cwd=self.repo)

    def git(self, *args):
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args]
        return subprocess.run(cmd, cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, path, text):
        write(self.repo, path, text)
        self.git("add", path)
        self.git("commit", "-q", "-m", f"Write {path}")

    def test_base_is_the_merge_base_and_not_the_tip_of_the_base_branch(self):
        self.assertEqual(self.src.base_files(), ["schema.txt"])
        self.assertEqual(self.src.base_text("schema.txt"), "fork\n")
        self.assertEqual(self.src.text("schema.txt").strip(), "head")
        self.assertEqual(self.src.base_source().head, self.fork)
        self.assertEqual(self.src.base_source().repo_url, f"https://example.invalid/acme/shop/blob/{self.fork}/")

    def test_a_directory_source_has_no_base(self):
        src = DirSource(self.repo)
        self.assertEqual((src.base_source(), src.base_files()), (None, []))
        with self.assertRaises(KeyError):
            src.base_text("schema.txt")


if __name__ == "__main__":
    unittest.main()
