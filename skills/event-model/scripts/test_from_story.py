#!/usr/bin/env python3
"""Tests for the skeleton writer from_story.py, driven through its real command line.

Each case runs from_story.py as a child process on a real story file, reads the model it wrote with
the real model.load and checks it with the real model.check and validate.py. Stories that cannot
be fixtures are written to a temporary directory by the test. Fixtures live under fixtures/stories/.
The no-PyYAML paths run a child interpreter started with -S or /usr/bin/python3.

Run it with an interpreter that has PyYAML:
    python3 skills/event-model/scripts/test_from_story.py -v
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import model  # noqa: E402

FIXTURES = HERE / "fixtures"
STORIES = FIXTURES / "stories"
FROM_STORY = HERE / "from_story.py"
VALIDATE = HERE / "validate.py"
REPO = HERE.parents[2]
EXAMPLE_STORIES = HERE.parent / "examples"
COFFEE_STORY = EXAMPLE_STORIES / "coffee-order.story.json"
TILL_STORY = STORIES / "implicit" / "count-the-till.story.json"
DISPATCH_STORY = STORIES / "repeated-n" / "dispatch.story.json"
GROUP_STORY = STORIES / "group-sender" / "approve-budget.story.json"
NOTHING_STORY = STORIES / "nothing-to-start" / "handover.story.json"
NAMES_STORY = STORIES / "slice-names" / "greetings.story.json"
GARBLED_STORY = STORIES / "unparseable" / "garbled.story.json"
GHOST_STORY = STORIES / "malformed" / "broken.story.json"
TWICE_STORY = STORIES / "duplicate-actor" / "twice.story.json"
SKILL = HERE.parent / "SKILL.md"
SKILL_LIMIT = 8192
SYSTEM_PYTHON = Path("/usr/bin/python3")

PLACEHOLDER = re.compile(r'"TODO (screen|command|event) (\d+)"')
FINDING_VALUE = re.compile(r"^`(TODO [^`]*)` is a from_story placeholder")

# Each one is a plain scalar that YAML would read as something other than the text, or text that
# breaks a double-quoted scalar, or a character PyYAML refuses or folds.
AWKWARD_TEXT = [
    "Yes", "on", "null", "true", "123", "1.5", "2024-01-01", "0x1F",
    'a "quoted" word', "back\\slash", 'both "\\" together', "key: value", "trailing colon:",
    "*star", "#hash", "a #hash", "- dash", "@at", "!bang", "&anchor", "|pipe", ">fold", "?ask", "[list]", "{map}",
    "  padded  ", "tab\there",
    "Straße", "Smørrebrød", "Åsa åker", "café ☕ stop", "\U0001F9D1‍\U0001F373 cook",
    "line break", "para graph", "next\u0085line", "bell\x07ring", "del\x7fchar", "bom﻿mark",
    "lone\ud800half",
]


def child_env(isolated=False, **extra):
    """The environment of a child run. isolated drops PYTHONPATH so -S really hides PyYAML."""
    env = dict(os.environ)
    env.pop(model.RELAUNCH_GUARD, None)
    if isolated:
        env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["EVENT_MODEL_PYTHON"] = sys.executable
    env.update(extra)
    return env


class Run:
    def __init__(self, done):
        self.returncode = done.returncode
        self.stdout = done.stdout
        self.stderr = done.stderr
        self.lines = done.stdout.splitlines()
        self.errors = done.stderr.splitlines()


def run_script(script, *args, python=None, flags=(), env=None):
    done = subprocess.run([str(python or sys.executable), *flags, str(script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", env=env or child_env(), timeout=60)
    return Run(done)


def run_from_story(*args, **kw):
    return run_script(FROM_STORY, *args, **kw)


def run_validate(*args, **kw):
    return run_script(VALIDATE, *args, **kw)


def story_text(spec):
    """A story as JSON text, raw UTF-8 where it can be and escaped where a lone surrogate cannot be encoded."""
    text = json.dumps(spec, indent=1, ensure_ascii=False)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = json.dumps(spec, indent=1, ensure_ascii=True)
    return text


def with_names(text):
    """The skeleton with every TODO value replaced by a real name, the work a person does next."""
    return PLACEHOLDER.sub(lambda match: f'"{match[1].title()} {match[2]} named"', text)


def coffee_spec():
    return json.loads(COFFEE_STORY.read_text(encoding="utf-8"))


class SkeletonCase(unittest.TestCase):
    """Base for tests that write into a temporary directory and read what from_story.py wrote."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write_story(self, spec_or_text, name="story.story.json"):
        path = self.tmp / name
        text = spec_or_text if isinstance(spec_or_text, str) else story_text(spec_or_text)
        path.write_bytes(text.encode("utf-8", "surrogatepass"))
        return path

    def copy_story(self, source, name=None):
        path = self.tmp / (name or source.name)
        shutil.copyfile(source, path)
        return path

    def listing(self):
        return sorted(path.name for path in self.tmp.iterdir())

    def generate(self, story, out_name="out.eventmodel.yml"):
        """Run the script on a story into the temp dir and return (run, out path)."""
        out = self.tmp / out_name
        return run_from_story(story, "-o", out), out

    def check(self, out, stories_dir):
        """The model at out through the real loader and checker: (data, findings)."""
        return model.check(out, stories_dir)

    def assert_refused(self, run, story, reason, before):
        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        with self.subTest("stderr names the story and the reason"):
            self.assertEqual(1, len(run.errors), run.stderr)
            self.assertTrue(run.errors[0].startswith(f"{story}: "), run.stderr)
            self.assertIn(reason, run.stderr)
        with self.subTest("nothing on stdout"):
            self.assertEqual("", run.stdout)
        with self.subTest("nothing was written"):
            self.assertEqual(before, self.listing())


# ----------------------------------------------------------------------------- the worked story


class CoffeeOrderSkeletonTest(SkeletonCase):
    def test_two_sentences_a_person_hands_a_system_become_two_state_change_slices(self):
        run, out = self.generate(COFFEE_STORY)

        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("stdout reports the file, two slices and three skipped sentences"):
            self.assertEqual([f"wrote: {out}: 2 slices, 3 sentences skipped"], run.lines)
        data, _ = self.check(out, EXAMPLE_STORIES)
        with self.subTest("the model holds the title and the slices and nothing else"):
            self.assertEqual({"eventmodel": 1, "title": "Order coffee"}, {k: v for k, v in data.items() if k != "slices"})
        with self.subTest("the slices come from sentences 2 and 3 in story order"):
            self.assertEqual(["Barista rings up Order in Point of sale", "Customer taps Card on Point of sale"],
                             [s["name"] for s in data["slices"]])
        with self.subTest("sentence 2 is a stateChange from the Barista's screen into the Point of sale stream"):
            self.assertEqual({"name": "Barista rings up Order in Point of sale", "type": "stateChange",
                              "step": {"board": "Order coffee", "n": 2},
                              "screen": {"name": "TODO screen 2", "to": "Barista"},
                              "command": {"name": "TODO command 2"},
                              "events": [{"name": "TODO event 2", "stream": "Point of sale"}]},
                             data["slices"][0])
        with self.subTest("sentence 3 is a stateChange from the Customer's screen into the Point of sale stream"):
            self.assertEqual({"name": "Customer taps Card on Point of sale", "type": "stateChange",
                              "step": {"board": "Order coffee", "n": 3},
                              "screen": {"name": "TODO screen 3", "to": "Customer"},
                              "command": {"name": "TODO command 3"},
                              "events": [{"name": "TODO event 3", "stream": "Point of sale"}]},
                             data["slices"][1])

    def test_each_skipped_sentence_gets_one_stderr_line_naming_its_number_and_why(self):
        run, _ = self.generate(COFFEE_STORY)

        with self.subTest("three lines, one per skipped sentence, in story order"):
            self.assertEqual(3, len(run.errors), run.stderr)
            self.assertEqual(["sentence 1 skipped: ", "sentence 4 skipped: ", "sentence 5 skipped: "],
                             [line[:len("sentence 1 skipped: ")] for line in run.errors])
        with self.subTest("sentence 1 names the person it is handed to"):
            self.assertIn("Barista is a person or a group", run.errors[0])
        with self.subTest("sentence 4 names the system that would need a trigger"):
            self.assertIn("Point of sale is not a person or a group", run.errors[1])
            self.assertIn("needs a trigger", run.errors[1])
        with self.subTest("sentence 5 names the person it is handed to"):
            self.assertIn("Customer is a person or a group", run.errors[2])

    def test_the_skeleton_loads_and_its_only_findings_are_one_placeholder_each(self):
        run, out = self.generate(COFFEE_STORY)

        data, findings = self.check(out, EXAMPLE_STORIES)

        with self.subTest("the run succeeded"):
            self.assertEqual(0, run.returncode, run.stderr)
        with self.subTest("every finding is rule R11"):
            self.assertEqual({"R11"}, {finding.rule for finding in findings}, findings)
        with self.subTest("one finding per TODO value, six in all"):
            values = sorted(FINDING_VALUE.match(finding.problem)[1] for finding in findings)
            self.assertEqual(["TODO command 2", "TODO command 3", "TODO event 2", "TODO event 3",
                              "TODO screen 2", "TODO screen 3"], values)
        with self.subTest("no finding points at the step, so the story links resolve"):
            self.assertFalse([f for f in findings if "step" in f.where], findings)

    def test_every_generated_slice_is_preceded_by_a_check_comment_and_there_is_one_per_slice(self):
        _, out = self.generate(COFFEE_STORY)
        lines = out.read_text(encoding="utf-8").splitlines()
        prefix = "  # CHECK: what does the system save here?"
        starts = [i for i, line in enumerate(lines) if line.startswith("  - name:")]
        comments = [i for i, line in enumerate(lines) if line.startswith("  # CHECK:")]

        with self.subTest("one CHECK comment per slice, two for the two slices"):
            self.assertEqual(2, len(starts), "\n".join(lines))
            self.assertEqual(len(starts), len(comments), "\n".join(lines))
        with self.subTest("each slice is directly preceded by a CHECK line that starts with the question"):
            self.assertEqual([i - 1 for i in starts], comments)
            self.assertTrue(all(lines[i - 1].startswith(prefix) for i in starts), "\n".join(lines))

    def test_the_check_comments_are_not_findings_and_survive_naming_as_valid_yaml(self):
        _, out = self.generate(COFFEE_STORY)
        named = self.tmp / "named.eventmodel.yml"
        named.write_text(with_names(out.read_text(encoding="utf-8")), encoding="utf-8")

        before = run_validate(out, "--stories", EXAMPLE_STORIES)
        after = run_validate(named, "--stories", EXAMPLE_STORIES)
        _, findings = self.check(out, EXAMPLE_STORIES)

        with self.subTest("R11 findings on the skeleton never mention the comment"):
            self.assertFalse([f for f in findings if "CHECK" in f.problem], findings)
            self.assertFalse([line for line in before.lines if "CHECK" in line], before.stdout)
        with self.subTest("the named file still carries both comments and validates"):
            self.assertEqual(2, named.read_text(encoding="utf-8").count("  # CHECK:"))
            self.assertEqual(0, after.returncode, after.stdout + after.stderr)
            self.assertEqual([f"ok: {named}: 2 slices, 4 lanes"], after.lines)

    def test_validate_py_reports_six_placeholders_for_the_skeleton_and_none_once_they_are_named(self):
        _, out = self.generate(COFFEE_STORY)
        named = self.tmp / "named.eventmodel.yml"
        named.write_text(with_names(out.read_text(encoding="utf-8")), encoding="utf-8")

        before = run_validate(out, "--stories", EXAMPLE_STORIES)
        after = run_validate(named, "--stories", EXAMPLE_STORIES)

        with self.subTest("the skeleton fails with six lines, each an R11"):
            self.assertEqual(1, before.returncode, before.stdout + before.stderr)
            self.assertEqual(6, len(before.lines), before.stdout)
            self.assertTrue(all(line.endswith("[R11]") for line in before.lines), before.stdout)
        with self.subTest("the named model is valid with two slices"):
            self.assertEqual(0, after.returncode, after.stdout + after.stderr)
            self.assertEqual([f"ok: {named}: 2 slices, 4 lanes"], after.lines)

    def test_naming_every_placeholder_in_the_text_leaves_no_finding(self):
        _, out = self.generate(COFFEE_STORY)
        named = self.tmp / "named.eventmodel.yml"
        text = with_names(out.read_text(encoding="utf-8"))
        named.write_text(text, encoding="utf-8")

        _, findings = self.check(named, EXAMPLE_STORIES)

        with self.subTest("no TODO value is left in the text"):
            self.assertIsNone(PLACEHOLDER.search(text))
        with self.subTest("the model has zero findings"):
            self.assertEqual([], findings)

    def test_the_file_is_the_same_under_the_interpreters_that_have_no_pyyaml(self):
        reference_run, reference = self.generate(COFFEE_STORY, "reference.eventmodel.yml")
        interpreters = {"python -S": dict(python=sys.executable, flags=("-S",), env=child_env(isolated=True))}
        if SYSTEM_PYTHON.is_file():
            interpreters["/usr/bin/python3"] = dict(python=SYSTEM_PYTHON)

        for label, options in interpreters.items():
            with self.subTest(label):
                out = self.tmp / f"{label.replace('/', '_').replace(' ', '_')}.eventmodel.yml"
                run = run_from_story(COFFEE_STORY, "-o", out, **options)

                self.assertEqual(0, run.returncode, run.stdout + run.stderr)
                self.assertEqual(reference.read_bytes(), out.read_bytes())
        self.assertEqual(0, reference_run.returncode, reference_run.stderr)

    def test_actor_names_copied_verbatim_leave_r4_findings_for_an_emoji_only_actor_and_for_till_beside_till(self):
        emoji = "\U0001F9D1‍\U0001F373"
        story = self.write_story({
            "title": "Actor lookalikes",
            "actors": [{"name": emoji, "icon": "Person"}, {"name": "Till", "icon": "System"},
                       {"name": "till", "icon": "System"}],
            "sentences": [
                {"n": 1, "from": emoji, "verb": "rings up", "object": {"name": "Order", "icon": "Document"},
                 "prep": "on", "to": "Till"},
                {"n": 2, "from": emoji, "verb": "rings up", "object": {"name": "Tip", "icon": "Receipt"},
                 "prep": "on", "to": "till"}]})
        _, out = self.generate(story)

        run = run_validate(out, "--stories", self.tmp)

        r4 = [line for line in run.lines if line.endswith("[R4]")]
        with self.subTest("exit status is 1 and nothing on stderr"):
            self.assertEqual((1, ""), (run.returncode, run.stderr))
        with self.subTest("three R4 lines, the emoji-only actor once per slice and the stream once"):
            self.assertEqual(3, len(r4), run.stdout)
        with self.subTest("the emoji-only actor gives an empty id in both slices"):
            empty = [line for line in r4 if f"actor `{emoji}` gives an empty id" in line]
            self.assertEqual(2, len(empty), run.stdout)
            self.assertTrue(all(".screen.to: " in line for line in empty), empty)
        with self.subTest("Till beside till gives two names for one stream, in the slice that spells it till"):
            streams = [line for line in r4 if "two names for one stream, `Till` and `till`" in line]
            self.assertEqual(1, len(streams), run.stdout)
            self.assertIn("slice 2", streams[0])
            self.assertIn(".events[1].stream: ", streams[0])
        with self.subTest("every other line is an R11 placeholder"):
            self.assertTrue(all(line.endswith("[R11]") for line in run.lines if line not in r4), run.stdout)


# ----------------------------------------------------------------------------- where it writes


class OutputFileTest(SkeletonCase):
    def test_the_default_file_sits_beside_the_story_named_for_its_stem(self):
        story = self.copy_story(COFFEE_STORY)

        run = run_from_story(story)

        expected = self.tmp / "coffee-order.eventmodel.yml"
        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the only new file is coffee-order.eventmodel.yml"):
            self.assertEqual(["coffee-order.eventmodel.yml", "coffee-order.story.json"], self.listing())
        with self.subTest("stdout names that file"):
            self.assertEqual([f"wrote: {expected}: 2 slices, 3 sentences skipped"], run.lines)
        with self.subTest("it loads with two slices"):
            data, _ = self.check(expected, EXAMPLE_STORIES)
            self.assertEqual(2, len(data["slices"]))

    def test_the_default_file_name_drops_only_the_story_suffix_or_the_last_extension(self):
        for name, expected in [("order.story.json", "order.eventmodel.yml"),
                               ("order.v2.story.json", "order.v2.eventmodel.yml"),
                               ("notes.json", "notes.eventmodel.yml"),
                               ("notes", "notes.eventmodel.yml")]:
            with self.subTest(name):
                directory = self.tmp / name.replace(".", "_")
                directory.mkdir()
                story = directory / name
                shutil.copyfile(COFFEE_STORY, story)

                run = run_from_story(story)

                self.assertEqual(0, run.returncode, run.stdout + run.stderr)
                self.assertEqual(sorted([name, expected]), sorted(p.name for p in directory.iterdir()))

    def test_a_second_run_with_the_same_out_is_refused_and_leaves_the_file_byte_identical(self):
        first, out = self.generate(COFFEE_STORY)
        written = out.read_bytes()

        run = run_from_story(COFFEE_STORY, "-o", out)

        with self.subTest("the first run wrote the file"):
            self.assertEqual(0, first.returncode, first.stderr)
        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        with self.subTest("stderr names the file and says it exists"):
            self.assertTrue(any(line.startswith(f"{out}: exists") for line in run.errors), run.stderr)
        with self.subTest("nothing on stdout"):
            self.assertEqual("", run.stdout)
        with self.subTest("the file is byte-identical"):
            self.assertEqual(written, out.read_bytes())
        with self.subTest("no half-written file is left beside it"):
            self.assertEqual(["out.eventmodel.yml"], self.listing())

    def test_a_default_file_a_person_already_edited_is_not_overwritten(self):
        story = self.copy_story(COFFEE_STORY)
        mine = self.tmp / "coffee-order.eventmodel.yml"
        mine.write_text("# my own model\n", encoding="utf-8")

        run = run_from_story(story)

        with self.subTest("exit status is 1 and stderr says it exists"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
            self.assertTrue(any(line.startswith(f"{mine}: exists") for line in run.errors), run.stderr)
        with self.subTest("the file keeps its text"):
            self.assertEqual("# my own model\n", mine.read_text(encoding="utf-8"))

    def test_an_out_that_is_a_dangling_symlink_is_not_written_through(self):
        target = self.tmp / "target.eventmodel.yml"
        link = self.tmp / "link.eventmodel.yml"
        link.symlink_to(target)

        run = run_from_story(COFFEE_STORY, "-o", link)

        with self.subTest("exit status is 1 and stderr says it exists"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
            self.assertTrue(any(line.startswith(f"{link}: exists") for line in run.errors), run.stderr)
        with self.subTest("the link's target was not created"):
            self.assertFalse(target.exists())

    def test_an_out_in_a_directory_that_does_not_exist_is_a_write_failure_with_exit_2(self):
        out = self.tmp / "missing" / "out.eventmodel.yml"

        run = run_from_story(COFFEE_STORY, "-o", out)

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        with self.subTest("the last stderr line names the file and says it cannot write"):
            self.assertTrue(run.errors[-1].startswith(f"{out}: cannot write: "), run.stderr)
        with self.subTest("nothing on stdout and no directory was made"):
            self.assertEqual("", run.stdout)
            self.assertEqual([], self.listing())

    def test_a_story_path_that_does_not_exist_is_a_read_failure_with_exit_2(self):
        story = self.tmp / "absent.story.json"

        run = run_from_story(story)

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        with self.subTest("stderr is one line naming the story and saying it cannot read"):
            self.assertEqual(1, len(run.errors), run.stderr)
            self.assertTrue(run.errors[0].startswith(f"{story}: cannot read: "), run.stderr)
        with self.subTest("nothing on stdout and nothing was written"):
            self.assertEqual("", run.stdout)
            self.assertEqual([], self.listing())

    def test_a_story_that_is_a_directory_or_is_not_utf8_is_a_read_failure_with_exit_2(self):
        directory = self.tmp / "folder.story.json"
        directory.mkdir()
        binary = self.tmp / "binary.story.json"
        binary.write_bytes(b'{"title": "\xff\xfe"}')
        before = self.listing()

        for story in (directory, binary):
            with self.subTest(story.name):
                run = run_from_story(story)

                self.assertEqual(2, run.returncode, run.stdout + run.stderr)
                self.assertTrue(run.errors[0].startswith(f"{story}: cannot read: "), run.stderr)
                self.assertEqual(before, self.listing())

    def test_a_missing_story_argument_is_a_command_line_error_with_exit_1(self):
        run = run_from_story()

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        with self.subTest("stderr carries the usage and the error"):
            self.assertIn("usage: from_story.py", run.stderr)
            self.assertIn("from_story.py: error:", run.stderr)


class HelpTest(unittest.TestCase):
    def assert_help(self, run):
        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the usage line names the story and -o"):
            self.assertIn("usage: from_story.py", run.stdout)
            self.assertIn("-o OUT", run.stdout)
        with self.subTest("the exit codes and the never-overwrite rule are stated"):
            self.assertIn("exit codes:", run.stdout)
            self.assertIn("never overwritten", run.stdout)
        with self.subTest("a skeleton can carry R4 findings as well as R11"):
            text = " ".join(run.stdout.split())
            self.assertIn("R4", text)
            self.assertIn("an emoji-only actor gives an empty id", text)
            self.assertIn("`Till` beside `till` gives two names for one stream", text)
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)

    def test_help_exits_0_under_the_test_interpreter(self):
        self.assert_help(run_from_story("--help"))

    @unittest.skipUnless(SYSTEM_PYTHON.is_file(), f"{SYSTEM_PYTHON} does not exist here")
    def test_help_exits_0_under_the_system_python(self):
        self.assert_help(run_from_story("--help", python=SYSTEM_PYTHON))


class SkillStepTest(unittest.TestCase):
    def test_step_1_of_the_skill_names_from_story_for_the_story_case_and_the_file_stays_under_8_kb(self):
        text = SKILL.read_text(encoding="utf-8")
        step_1 = text[text.index("1. **Write the model.**"):text.index("\n2. **")]

        with self.subTest("step 1 names scripts/from_story.py for a story"):
            self.assertIn("when a story exists", step_1)
            self.assertIn("`scripts/from_story.py`", step_1)
        with self.subTest(f"the file is under {SKILL_LIMIT} bytes"):
            self.assertLess(len(text.encode("utf-8")), SKILL_LIMIT)


# ----------------------------------------------------------------------------- what it refuses


class RefusedStoryTest(SkeletonCase):
    def test_a_story_that_is_not_valid_json_is_refused(self):
        story = self.copy_story(GARBLED_STORY)
        before = self.listing()

        run, _ = self.generate(story)

        self.assert_refused(run, story, "invalid JSON", before)

    def test_a_story_that_is_not_an_object_is_refused(self):
        story = self.write_story("[1, 2]")
        before = self.listing()

        run, _ = self.generate(story)

        self.assert_refused(run, story, "top level must be an object", before)

    def test_a_sentence_from_an_undeclared_actor_is_refused(self):
        story = self.copy_story(GHOST_STORY)
        before = self.listing()

        run, _ = self.generate(story)

        self.assert_refused(run, story, "'from' names undeclared actor 'Ghost'", before)

    def test_a_sentence_to_an_undeclared_actor_is_refused(self):
        spec = coffee_spec()
        spec["sentences"][1]["to"] = "Ghost"
        story = self.write_story(spec)
        before = self.listing()

        run, _ = self.generate(story)

        self.assert_refused(run, story, "'to' names undeclared actor 'Ghost'", before)

    def test_an_actor_declared_twice_is_refused(self):
        story = self.copy_story(TWICE_STORY)
        before = self.listing()

        run, _ = self.generate(story)

        self.assert_refused(run, story, "actor 'Barista' is declared twice", before)

    def test_an_unknown_field_is_refused_at_the_top_and_inside_a_sentence(self):
        top = coffee_spec()
        top["notes"] = []
        sentence = coffee_spec()
        sentence["sentences"][0]["mood"] = "happy"

        for label, spec, reason in [("top level", top, "story: unknown field 'notes'"),
                                    ("sentence", sentence, "sentence 1: unknown field 'mood'")]:
            with self.subTest(label):
                directory = self.tmp / label.replace(" ", "-")
                directory.mkdir()
                story = directory / "story.story.json"
                story.write_text(story_text(spec), encoding="utf-8")
                before = sorted(p.name for p in directory.iterdir())

                run = run_from_story(story, "-o", directory / "out.eventmodel.yml")

                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
                self.assertIn(reason, run.stderr)
                self.assertEqual(before, sorted(p.name for p in directory.iterdir()))

    def test_a_title_that_is_not_text_is_refused(self):
        for label, title in [("number", 5), ("list", ["Order coffee"]), ("object", {"text": "Order coffee"}),
                             ("boolean", True)]:
            with self.subTest(label):
                directory = self.tmp / label
                directory.mkdir()
                spec = coffee_spec()
                spec["title"] = title
                story = directory / "story.story.json"
                story.write_text(story_text(spec), encoding="utf-8")

                run = run_from_story(story, "-o", directory / "out.eventmodel.yml")

                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
                self.assertIn("the story's `title` is", run.stderr)
                self.assertIn("not text", run.stderr)
                self.assertEqual(["story.story.json"], sorted(p.name for p in directory.iterdir()))

    def test_a_sentence_number_that_is_not_a_whole_number_from_1_is_refused(self):
        for label, n in [("zero", 0), ("negative", -1), ("fraction", 1.5), ("text", "2"), ("boolean", True),
                         ("null", None)]:
            with self.subTest(label):
                directory = self.tmp / label
                directory.mkdir()
                spec = coffee_spec()
                spec["sentences"][1]["n"] = n
                story = directory / "story.story.json"
                story.write_text(story_text(spec), encoding="utf-8")

                run = run_from_story(story, "-o", directory / "out.eventmodel.yml")

                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
                self.assertIn("is not a whole number from 1", run.stderr)
                self.assertEqual(["story.story.json"], sorted(p.name for p in directory.iterdir()))


class NoSentenceToStartTest(SkeletonCase):
    def test_a_story_of_person_to_person_and_system_to_person_sentences_writes_nothing_and_exits_1(self):
        story = self.copy_story(NOTHING_STORY)
        before = self.listing()

        run, out = self.generate(story)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        with self.subTest("every sentence still gets its skip line first"):
            self.assertEqual(["sentence 1 skipped: ", "sentence 2 skipped: ", "sentence 3 skipped: "],
                             [line[:len("sentence 1 skipped: ")] for line in run.errors[:3]])
            self.assertIn("Manager is a person or a group", run.errors[0])
            self.assertIn("Till is not a person or a group", run.errors[1])
        with self.subTest("the last line names the story and why there is no slice"):
            self.assertEqual(4, len(run.errors), run.stderr)
            self.assertTrue(run.errors[3].startswith(f"{story}: no sentence hands work from a person or a group to a system"),
                            run.errors[3])
        with self.subTest("nothing on stdout and nothing was written"):
            self.assertEqual("", run.stdout)
            self.assertEqual(before, self.listing())
            self.assertFalse(out.exists())

    def test_the_default_output_is_not_written_either_when_no_sentence_qualifies(self):
        story = self.copy_story(NOTHING_STORY)

        run = run_from_story(story)

        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertEqual(["handover.story.json"], self.listing())

    def test_a_sentence_without_a_to_actor_is_skipped_with_a_line_and_the_others_still_qualify(self):
        story = self.copy_story(TILL_STORY)

        run, out = self.generate(story)

        data, _ = self.check(out, self.tmp)
        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("sentence 2 has no to actor and says so"):
            self.assertEqual(2, len(run.errors), run.stderr)
            self.assertTrue(run.errors[0].startswith("sentence 2 skipped: "), run.stderr)
            self.assertIn("no `to` actor", run.errors[0])
        with self.subTest("sentence 3 is skipped because the system sends it"):
            self.assertTrue(run.errors[1].startswith("sentence 3 skipped: "), run.stderr)
            self.assertIn("Point of sale is not a person or a group", run.errors[1])
        with self.subTest("only the first sentence became a slice, numbered by its position"):
            self.assertEqual(1, len(data["slices"]))
            self.assertEqual({"board": "Count the till", "n": 1}, data["slices"][0]["step"])
            self.assertEqual("TODO screen 1", data["slices"][0]["screen"]["name"])

    def test_a_system_sentence_without_a_to_actor_is_skipped_for_needing_a_trigger(self):
        spec = {"title": "Pull a log",
                "actors": [{"name": "Agent", "icon": "Person"}, {"name": "Tool", "icon": "System"}],
                "sentences": [{"from": "Tool", "verb": "pulls", "object": {"name": "Log", "icon": "Document"}},
                              {"from": "Agent", "verb": "opens", "object": {"name": "Case", "icon": "Folder"},
                               "prep": "in", "to": "Tool"}]}
        story = self.write_story(spec)

        run, out = self.generate(story)

        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertEqual(1, len(run.errors), run.stderr)
        self.assertTrue(run.errors[0].startswith("sentence 1 skipped: Tool is not a person or a group"), run.stderr)


# ----------------------------------------------------------------------------- what it names and numbers


class SliceNameAndNumberTest(SkeletonCase):
    def test_slice_names_are_the_sentence_words_and_a_repeat_gets_its_sentence_position(self):
        story = self.copy_story(NAMES_STORY)

        run, out = self.generate(story)

        data, findings = self.check(out, self.tmp)
        with self.subTest("exit status is 0 and nothing is skipped"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            self.assertEqual("", run.stderr)
        with self.subTest("a sentence without a prep and a sentence without an object still give a name"):
            self.assertEqual("Customer orders Flat white Till", data["slices"][0]["name"])
            self.assertEqual("Customer greets Till", data["slices"][1]["name"])
        with self.subTest("a name with the same words gets the sentence position appended"):
            self.assertEqual("Customer greets Till (sentence 3)", data["slices"][2]["name"])
        with self.subTest("a name that differs only in case, so has the same id, is told apart too"):
            self.assertEqual("Customer GREETS Till (sentence 4)", data["slices"][3]["name"])
        with self.subTest("a full sentence reads from verb object prep to"):
            self.assertEqual("Customer pays Bill at Till", data["slices"][4]["name"])
        with self.subTest("every slice name gives its own id, so the skeleton has no R4 finding"):
            ids = [model.ident(s["name"]) for s in data["slices"]]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual([], [f for f in findings if f.rule == "R4"])
        with self.subTest("the only findings are the placeholders, three for each of five slices"):
            self.assertEqual({"R11"}, {f.rule for f in findings})
            self.assertEqual(15, len(findings))
        with self.subTest("the slices carry their own sentence numbers"):
            self.assertEqual([1, 2, 3, 4, 5], [s["step"]["n"] for s in data["slices"]])

    def test_a_name_with_no_letters_in_it_still_gets_an_id_through_the_position_suffix(self):
        spec = {"title": "Marks",
                "actors": [{"name": "☕", "icon": "Person"}, {"name": "★", "icon": "System"}],
                "sentences": [{"from": "☕", "verb": "❤", "to": "★"}]}
        story = self.write_story(spec)

        run, out = self.generate(story)

        data, findings = self.check(out, self.tmp)
        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the slice name keeps the words and gains the suffix"):
            self.assertEqual("☕ ❤ ★ (sentence 1)", data["slices"][0]["name"])
        with self.subTest("the slice name gives no empty-id finding"):
            self.assertEqual([], [f for f in findings if f.rule == "R4" and f.where.startswith("slices[1].name")], findings)

    def test_a_story_with_repeated_sentence_numbers_links_by_its_own_n_and_numbers_placeholders_by_position(self):
        run, out = self.generate(DISPATCH_STORY)

        data, findings = self.check(out, DISPATCH_STORY.parent)
        with self.subTest("exit status is 0, two slices and three skipped sentences"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            self.assertEqual([f"wrote: {out}: 2 slices, 3 sentences skipped"], run.lines)
        with self.subTest("the skipped lines name the sentence's own n, 3 twice"):
            self.assertEqual(["sentence 2 skipped: ", "sentence 3 skipped: ", "sentence 3 skipped: "],
                             [line[:len("sentence 2 skipped: ")] for line in run.errors])
        with self.subTest("the first slice is the first sentence in both ways"):
            self.assertEqual({"board": "Dispatch a parking fine", "n": 1}, data["slices"][0]["step"])
            self.assertEqual("TODO screen 1", data["slices"][0]["screen"]["name"])
        with self.subTest("the last slice links to n 4 and is the fifth sentence in the placeholders"):
            last = data["slices"][1]
            self.assertEqual("Motorist pays Payment into Fine service", last["name"])
            self.assertEqual({"board": "Dispatch a parking fine", "n": 4}, last["step"])
            self.assertEqual(("TODO screen 5", "TODO command 5", "TODO event 5"),
                             (last["screen"]["name"], last["command"]["name"], last["events"][0]["name"]))
        with self.subTest("the steps resolve against the story and only placeholders are left"):
            self.assertEqual({"R11"}, {f.rule for f in findings}, findings)
            self.assertEqual(6, len(findings))

    def test_a_group_sender_qualifies_like_a_person(self):
        story = self.copy_story(GROUP_STORY)

        run, out = self.generate(story)

        data, findings = self.check(out, self.tmp)
        _, named_findings = self.check_named(out, story)
        with self.subTest("exit status is 0, two slices and two skipped sentences"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            self.assertEqual([f"wrote: {out}: 2 slices, 2 sentences skipped"], run.lines)
        with self.subTest("the Committee, a Group, is a screen and a stateChange slice from sentence 1"):
            first = data["slices"][0]
            self.assertEqual(("Committee approves Budget in Ledger", "stateChange", {"board": "Approve a budget", "n": 1},
                              "Committee", "Ledger"),
                             (first["name"], first["type"], first["step"], first["screen"]["to"],
                              first["events"][0]["stream"]))
        with self.subTest("the Auditor, a Person, qualifies beside it"):
            self.assertEqual("Auditor reviews Entries in Ledger", data["slices"][1]["name"])
        with self.subTest("a group to a group is skipped and a system to a group needs a trigger"):
            self.assertEqual(2, len(run.errors), run.stderr)
            self.assertTrue(run.errors[0].startswith("sentence 2 skipped: "), run.stderr)
            self.assertIn("Staff is a person or a group", run.errors[0])
            self.assertTrue(run.errors[1].startswith("sentence 4 skipped: "), run.stderr)
            self.assertIn("Ledger is not a person or a group", run.errors[1])
        with self.subTest("the placeholders are the only findings and naming them leaves none"):
            self.assertEqual({"R11"}, {f.rule for f in findings}, findings)
            self.assertEqual(6, len(findings))
            self.assertEqual([], named_findings)

    def check_named(self, out, story):
        named = self.tmp / "named.eventmodel.yml"
        named.write_text(with_names(out.read_text(encoding="utf-8")), encoding="utf-8")
        return self.check(named, story.parent)


# ----------------------------------------------------------------------------- text that is not plain


class AwkwardTextRoundTripTest(SkeletonCase):
    """Names are written as double-quoted JSON strings, so what the loader reads is what the story said."""

    def run_stories(self, specs):
        """Write each spec to its own directory and run the CLI on all of them at once. Returns (directory, run, out) per spec."""
        jobs = []
        for spec in specs:
            directory = Path(tempfile.mkdtemp(dir=self.tmp))
            story = directory / "story.story.json"
            story.write_bytes(story_text(spec).encode("utf-8", "surrogatepass"))
            jobs.append((directory, story, directory / "out.eventmodel.yml"))
        with ThreadPoolExecutor(max_workers=8) as pool:
            runs = list(pool.map(lambda job: run_from_story(job[1], "-o", job[2]), jobs))
        return [(directory, run, out) for (directory, _, out), run in zip(jobs, runs)]

    def assert_comes_back(self, spec, directory, run, out):
        """Every slice of the written model holds the story's strings exactly and the model needs only names."""
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        data, findings = model.check(out, directory)
        with self.subTest("the title survives"):
            self.assertEqual(spec["title"], data["title"])
        for slice_, sentence in zip(data["slices"], spec["sentences"]):
            words = [sentence["from"], sentence["verb"], sentence["object"]["name"], sentence["prep"], sentence["to"]]
            with self.subTest("slice", sentence=sentence["object"]["name"]):
                self.assertEqual(" ".join(words), slice_["name"])
                self.assertEqual(sentence["from"], slice_["screen"]["to"])
                self.assertEqual(sentence["to"], slice_["events"][0]["stream"])
                self.assertEqual(spec["title"], slice_["step"]["board"])
        with self.subTest("one slice for every sentence"):
            self.assertEqual(len(spec["sentences"]), len(data["slices"]))
        with self.subTest("the only findings are the three placeholders of each slice"):
            self.assertEqual(["R11"] * (3 * len(spec["sentences"])), [f.rule for f in findings], findings)
        with self.subTest("naming the placeholders leaves no finding"):
            named = directory / "named.eventmodel.yml"
            named.write_text(with_names(out.read_text(encoding="utf-8")), encoding="utf-8")
            self.assertEqual([], model.check(named, directory)[1])

    @staticmethod
    def sentence(source, text, target):
        return {"from": source, "verb": "rings up", "object": {"name": text, "icon": "Document"}, "prep": "in", "to": target}

    def test_awkward_text_as_the_story_title_comes_back_exactly_as_title_and_step_board(self):
        specs = [{"title": text, "actors": [{"name": "Cook", "icon": "Person"}, {"name": "Till", "icon": "System"}],
                  "sentences": [self.sentence("Cook", "Order", "Till")]} for text in AWKWARD_TEXT]

        for text, spec, (directory, run, out) in zip(AWKWARD_TEXT, specs, self.run_stories(specs)):
            with self.subTest(title=text):
                self.assert_comes_back(spec, directory, run, out)

    def test_awkward_text_as_from_actors_and_object_names_comes_back_exactly_as_screen_targets(self):
        spec = {"title": "Many from actors",
                "actors": [{"name": text, "icon": "Person"} for text in AWKWARD_TEXT] + [{"name": "Till", "icon": "System"}],
                "sentences": [self.sentence(text, text, "Till") for text in AWKWARD_TEXT]}

        [(directory, run, out)] = self.run_stories([spec])

        self.assert_comes_back(spec, directory, run, out)

    def test_awkward_text_as_to_actors_comes_back_exactly_as_event_streams(self):
        spec = {"title": "Many streams",
                "actors": [{"name": "Cook", "icon": "Person"}] + [{"name": text, "icon": "System"} for text in AWKWARD_TEXT],
                "sentences": [self.sentence("Cook", text, text) for text in AWKWARD_TEXT]}

        [(directory, run, out)] = self.run_stories([spec])

        self.assert_comes_back(spec, directory, run, out)

    def test_one_name_holding_every_hazard_comes_back_exactly_in_every_place(self):
        text = 'Caf\u00e9 "Sm\u00f8rrebr\u00f8d": \\ *#\u2615 \U0001F9D1\u200D\U0001F373 on\u2028Yes\u0085null'
        spec = {"title": text,
                "actors": [{"name": text, "icon": "Person"}, {"name": f"Ledger {text}", "icon": "System"}],
                "sentences": [self.sentence(text, text, f"Ledger {text}")]}

        [(directory, run, out)] = self.run_stories([spec])

        self.assert_comes_back(spec, directory, run, out)


if __name__ == "__main__":
    unittest.main()
