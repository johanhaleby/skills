#!/usr/bin/env python3
"""Tests for the event-model validator, reaching model.py through validate.py the way a caller does.

Rule fixtures are real files under fixtures/ and run through the real validate.py command line.
Loader edge cases and id sources are driven in-process through model.load and model.check, which is
the same code validate.py calls. The no-PyYAML paths run a child interpreter started with -S.

Run it with an interpreter that has PyYAML:
    python3 skills/event-model/scripts/test_validate.py -v
"""
import contextlib
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import model  # noqa: E402
import validate  # noqa: E402

FIXTURES = HERE / "fixtures"
STORIES = FIXTURES / "stories"
VALIDATE = HERE / "validate.py"
REPO = HERE.parents[2]
EXAMPLE = HERE.parent / "examples" / "order-coffee.eventmodel.yml"
EXAMPLE_STORIES = HERE.parent / "examples"
ID_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
UNSUPPORTED_LINE = ("UNSUPPORTED: event-model reads YAML through PyYAML and no interpreter here has it. "
                    "Set EVENT_MODEL_PYTHON to one that can import yaml.")


def fixture(name):
    return FIXTURES / f"{name}.eventmodel.yml"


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


def run_validate(*args, flags=(), env=None, script=None):
    done = subprocess.run([sys.executable, *flags, str(script or VALIDATE), *map(str, args)],
                          capture_output=True, text=True, env=env or child_env(), timeout=60)
    return Run(done)


def lone_validate(tmp):
    """validate.py in a copy of this skill with no domain-storytelling folder beside it, as when only event-model is installed."""
    skills = Path(tmp) / "lone-skills"
    shutil.copytree(HERE.parent, skills / "event-model", ignore=shutil.ignore_patterns("__pycache__", "fixtures"))
    return skills / "event-model" / "scripts" / "validate.py"


class ValidatorCase(unittest.TestCase):
    """Base for tests that write temporary files and read CLI runs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write(self, name, text):
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def write_model(self, data, name="model.eventmodel.yml"):
        """A model dict as JSON text, which is YAML, so the real loader reads it."""
        return self.write(name, json.dumps(data, indent=1, ensure_ascii=False))

    def check(self, data):
        """Load and validate a model dict through the real loader. Returns the findings."""
        return model.check(self.write_model(data))[1]

    def assert_single_finding(self, run, file, rule, where, problem, fix):
        """One run, one line, and every property of it reported even when another one fails."""
        line = run.lines[0] if run.lines else ""
        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("exactly one finding line"):
            self.assertEqual(1, len(run.lines), run.stdout)
        with self.subTest("the line names the file"):
            self.assertTrue(line.startswith(f"{file}: "), line)
        with self.subTest("the line carries the rule tag"):
            self.assertTrue(line.endswith(f"[{rule}]"), line)
        with self.subTest("the line points at the place"):
            self.assertIn(where, line)
        with self.subTest("the line states the problem"):
            self.assertIn(problem, line)
        with self.subTest("the line carries the fix"):
            self.assertIn(fix, line)
        with self.subTest("stderr"):
            self.assertEqual("", run.stderr)

    def assert_exact_finding(self, run, file, rule, where, problem, fix):
        """One run, one line, and that line is the whole finding word for word."""
        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("the one finding line reads in full"):
            self.assertEqual([f"{file}: {where}: {problem}. {fix}. [{rule}]"], run.lines)
        with self.subTest("stderr"):
            self.assertEqual("", run.stderr)


# ----------------------------------------------------------------------------- the example


class WorkedExampleTest(unittest.TestCase):
    def test_the_worked_example_validates_with_the_coffee_story(self):
        run = run_validate(EXAMPLE, "--stories", EXAMPLE_STORIES)

        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the ok line counts five slices and seven lanes"):
            self.assertEqual([f"ok: {EXAMPLE}: 5 slices, 7 lanes"], run.lines)
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)

    def test_a_missing_domain_storytelling_skill_exits_2_and_names_where_to_get_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = run_validate(EXAMPLE, "--stories", EXAMPLE_STORIES, script=lone_validate(tmp))

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        with self.subTest("stderr names the skill and the repository to get it from"):
            self.assertIn("domain-storytelling", run.stderr)
            self.assertIn("https://github.com/johanhaleby/skills", run.stderr)
        with self.subTest("no traceback"):
            self.assertNotIn("Traceback", run.stderr)

    def test_the_example_has_actor_lanes_then_automations_then_commands_then_streams(self):
        parsed = model.Model(model.load(EXAMPLE))

        self.assertEqual(
            [("actor", "Barista"), ("actor", "Customer"), ("automations", "Automations"),
             ("commands", "Commands and views"), ("stream", "Menu"), ("stream", "Orders"), ("stream", "Payments")],
            [(lane.kind, lane.name) for lane in parsed.lanes()])

    def test_a_model_without_an_automation_slice_has_no_automations_lane(self):
        parsed = model.Model(model.load(fixture("valid-minimal")))

        self.assertEqual(["Barista", "Commands and views", "Orders"], [lane.name for lane in parsed.lanes()])

    def test_a_minimal_model_validates_by_itself(self):
        run = run_validate(fixture("valid-minimal"))

        self.assertEqual((0, [f"ok: {fixture('valid-minimal')}: 1 slices, 3 lanes"]), (run.returncode, run.lines))

    def test_an_automation_with_wait_until_and_unless_validates(self):
        run = run_validate(fixture("flow-automation-wait"))

        self.assertEqual((0, [f"ok: {fixture('flow-automation-wait')}: 4 slices, 5 lanes"]),
                         (run.returncode, run.lines))

    def test_a_quoted_cron_schedule_validates(self):
        run = run_validate(fixture("schedule-quoted"))

        self.assertEqual(0, run.returncode, run.stdout)

    def test_a_slot_naming_an_event_defined_in_another_slice_validates(self):
        run = run_validate(fixture("slot-names-other-slice-event"))

        self.assertEqual((0, [f"ok: {fixture('slot-names-other-slice-event')}: 2 slices, 5 lanes"]),
                         (run.returncode, run.lines))


class RemovedKeysTest(ValidatorCase):
    """`by`, `commits` and `example` left the grammar for a change's components.yml `implements`."""

    SCENARIO_BY = (
        "eventmodel: 1\ntitle: t\nslices:\n  - name: Ring up the order\n    type: stateChange\n"
        "    screen: {name: Till, to: Barista}\n    command: {name: Ring up order}\n"
        "    events:\n      - {name: Order rung up, stream: Orders}\n"
        "    scenarios:\n      - name: A waiter rings up\n"
        "        when: {Ring up order: {drink: flat white, by: waiter}}\n"
        "        then: [Order rung up]\n")

    def test_each_removed_key_on_an_element_is_an_r1_unknown_key(self):
        path = fixture("order-coffee-by-form")

        run = run_validate(path, "--stories", EXAMPLE_STORIES)

        self.assertEqual(1, run.returncode)
        self.assertEqual([
            f"{path}: line 19, slice 1 `Ring up the order`.command.by: `by` is not a key in a command. "
            "Use only `name`, `fields`. [R1]",
            f"{path}: line 21, slice 1 `Ring up the order`.command.commits: `commits` is not a key in a command. "
            "Use only `name`, `fields`. [R1]",
            f"{path}: line 23, slice 1 `Ring up the order`.command.example: `example` is not a key in a command. "
            "Use only `name`, `fields`. [R1]",
            f"{path}: line 28, slice 1 `Ring up the order`.events[1].by: `by` is not a key in a event. "
            "Use only `name`, `stream`, `fields`, `class`. [R1]",
        ], run.lines)
        self.assertEqual("", run.stderr)

    def test_by_on_a_readmodel_or_an_automation_is_an_r1_unknown_key(self):
        data = model.load(EXAMPLE)
        data["slices"][2]["readmodel"]["by"] = ["UnpaidOrdersProjection"]
        data["slices"][4]["automation"]["by"] = ["ReceiptPrinter"]

        findings = model.validate(data, EXAMPLE_STORIES)

        self.assertEqual([("R1", "`by` is not a key in a readmodel"), ("R1", "`by` is not a key in a automation")],
                         [(f.rule, f.problem) for f in findings])

    def test_reads_on_a_command_is_an_r1_that_names_the_screen_and_the_automation_as_the_fix(self):
        path = self.write("reads.eventmodel.yml", (
            "eventmodel: 1\ntitle: T\nslices:\n  - name: Ring up the order\n    type: stateChange\n"
            "    screen: {name: Till, to: Barista}\n"
            "    command: {name: Ring up order, reads: [Unpaid orders]}\n"
            "    events:\n      - {name: Order rung up, stream: Orders}\n"))

        run = run_validate(path)

        self.assert_exact_finding(
            run, path, "R1", "line 7, slice 1 `Ring up the order`.command.reads",
            "`reads` is not a key in a command",
            "A command takes what it needs from the screen that sends it, so show the read model on that screen "
            "with a stateView slice right before this slice, or give an automation slice the read model as its "
            "`readmodel`")

    def test_a_by_key_inside_scenario_data_is_accepted(self):
        path = self.write("scenario-by.eventmodel.yml", self.SCENARIO_BY)

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 1 slices, 3 lanes"], ""), (run.returncode, run.lines, run.stderr))


class FindingFormatTest(unittest.TestCase):
    def test_a_finding_formats_as_file_where_problem_fix_and_rule(self):
        finding = model.Finding("R7", "line 4, slice 2", "a problem", "A fix")

        self.assertEqual("m.yml: line 4, slice 2: a problem. A fix. [R7]", finding.format("m.yml"))


# ----------------------------------------------------------------------------- one fixture per rule


class EachRuleHasItsOwnFindingTest(ValidatorCase):
    def test_r1_a_stray_top_level_key_is_refused_with_the_known_keys(self):
        path = fixture("r1-stray-key")

        self.assert_single_finding(run_validate(path), path, "R1", "line 3, colour",
                                   "`colour` is not a key at the top level", "Use only `eventmodel`, `title`, `slices`")

    def test_r2_a_command_in_a_state_view_is_refused_with_where_it_belongs(self):
        path = fixture("r2-command-in-view")

        self.assert_single_finding(run_validate(path), path, "R2", "line 14, slice 2",
                                   "a stateView slice has no command",
                                   "A command belongs in a stateChange or automation slice")

    def test_r2_events_in_a_state_view_are_refused_with_where_they_belong(self):
        path = fixture("r2-events-in-view")

        self.assert_exact_finding(run_validate(path), path, "R2",
                                  "line 15, slice 2 `Amount due on the terminal`.events",
                                  "a stateView slice has no events",
                                  "Events belong in a stateChange or automation slice")

    def test_r2_a_state_change_without_events_is_refused_with_the_add_events_fix(self):
        path = fixture("r2-state-change-without-events")

        self.assert_exact_finding(run_validate(path), path, "R2", "line 4, slice 1 `Pay`",
                                  "a stateChange slice needs events", "Add `events` to slice 1 `Pay`")

    def test_r3_a_number_where_text_belongs_is_refused_with_the_quote_it_fix(self):
        path = fixture("r3-description-number")

        self.assert_single_finding(run_validate(path), path, "R3", "line 3, description",
                                   "description is a number, not text", "Quote it")

    def test_r4_a_stream_spelled_two_ways_is_refused_with_both_spellings(self):
        path = fixture("r4-stream-spelled-twice")

        self.assert_single_finding(run_validate(path), path, "R4", "line 10",
                                   "two names for one stream, `Payments` and `payments`",
                                   "Spell the stream the same way everywhere")

    def test_r5_a_reference_to_an_undefined_readmodel_is_refused_with_the_define_fix(self):
        path = fixture("r5-unknown-readmodel")

        self.assert_single_finding(run_validate(path), path, "R5", "line 7",
                                   "no readmodel is named `Unpaid orders`",
                                   "Define the readmodel `Unpaid orders` in a slice")

    def test_r5_a_slot_naming_an_event_its_own_slice_defines_is_refused_with_the_drop_fix(self):
        path = fixture("r5-slot-names-own-event")

        self.assert_exact_finding(
            run_validate(path), path, "R5", "line 10, slice 1 `Pay`.events[2]",
            "the event `Order paid` is defined in this slice and named again here",
            "Drop this reference, since a slice names only elements defined in another slice")

    def test_r6_a_command_that_records_no_event_is_refused_with_the_event_modeling_rule(self):
        path = fixture("r6-no-events")

        self.assert_single_finding(run_validate(path), path, "R6", "line 8",
                                   "records no event", "A command records at least one event")

    def test_r7_a_read_of_a_readmodel_defined_later_is_refused_with_the_move_fix(self):
        path = fixture("r7-read-before-defined")

        self.assert_single_finding(run_validate(path), path, "R7", "line 7",
                                   "`Unpaid orders` is defined later, in slice 2",
                                   "A model reads left to right in time")

    def test_r9_a_scenario_with_an_empty_then_is_refused_with_the_events_to_list(self):
        path = fixture("r9-empty-then")

        self.assert_single_finding(run_validate(path), path, "R9", "line 13",
                                   "`then` is an empty list", "List the events this scenario ends with")

    def test_r9_a_state_view_scenario_with_an_empty_then_mapping_is_refused_with_the_answer_to_write(self):
        path = fixture("r9-then-empty-mapping")

        self.assert_exact_finding(
            run_validate(path), path, "R9",
            "line 18, slice 2 `Amount due on the terminal`.scenarios[1].then",
            "`then` is an empty mapping",
            "Write the answer the view gives as a mapping, such as `{amount due: 38}`")

    def test_r10_a_step_naming_an_unknown_story_is_refused_with_the_titles_there(self):
        path = fixture("r10-unknown-board")

        self.assert_single_finding(run_validate(path, "--stories", STORIES / "coffee"), path, "R10", "line 6",
                                   "no story in", "Name one of the titles there (`Order coffee`)")


class NamesAreWordsTest(ValidatorCase):
    PROBLEM = "`{}` reads as a code identifier"
    FIX = "Write it in business words, and name the component in components.yml in a change folder"

    def finding(self, path, where, name):
        return f"{path}: {where}: {self.PROBLEM.format(name)}. {self.FIX}. [R12]"

    def test_r12_business_names_pass_including_one_word_and_tab_separated_names(self):
        path = fixture("r12-business-names")

        run = run_validate(path)

        self.assertEqual((0, ""), (run.returncode, run.stderr))
        self.assertTrue(run.stdout.startswith(f"ok: {path}"), run.stdout)

    def test_r12_a_code_name_is_refused_in_the_title_a_slice_name_and_every_element_kind(self):
        path = fixture("r12-code-names")

        run = run_validate(path)

        self.assertEqual(1, run.returncode)
        self.assertEqual([
            self.finding(path, "line 2, title", "zone_activation"),
            self.finding(path, "line 4, slice 1 `ZoneActivation.activate`", "ZoneActivation.activate"),
            self.finding(path, "line 6, slice 1 `ZoneActivation.activate`.screen", "iPhone"),
            self.finding(path, "line 7, slice 1 `ZoneActivation.activate`.command", "activateZone"),
            self.finding(path, "line 9, slice 1 `ZoneActivation.activate`.events[1]", "betalaÖrder"),
            self.finding(path, "line 12, slice 2 `Show the zone`.readmodel", "Zones(open)"),
            self.finding(path, "line 21, slice 3 `Activate by schedule`.automation", "zoneTimer"),
        ], run.lines)
        self.assertEqual("", run.stderr)

    def test_r12_code_names_in_action_scenario_name_to_stream_and_data_are_not_checked(self):
        path = fixture("r12-code-names-outside-names")

        run = run_validate(path)

        self.assertEqual((0, ""), (run.returncode, run.stderr))
        self.assertTrue(run.stdout.startswith(f"ok: {path}"), run.stdout)

    def test_r12_an_event_named_again_in_a_later_slice_is_reported_once_at_its_definition(self):
        path = fixture("r12-event-named-again")

        self.assert_exact_finding(run_validate(path), path, "R12", "line 9, slice 1 `Pay`.events[1]",
                                  self.PROBLEM.format("orderPaid"), self.FIX)

    def test_r12_each_single_word_shape_is_judged_on_its_own(self):
        names = {"Activate zone": False, "Order paid": False, "Operator": False, "Zone\tactivation": False,
                 "Zone activation.activate": False, "Done.": False, "Inc.": False, "v1.2": False,
                 "ZoneActivation.activate": True, "Zone.activate": True, "a.b": True, "activateZone": True,
                 "zone_activation": True, "iPhone": True, "PayPal": True, "betalaÖrder": True,
                 "Zones(open)": True}
        for name, refused in names.items():
            with self.subTest(name):
                path = self.write_model({"eventmodel": 1, "title": name, "slices": [{
                    "name": "Pay", "type": "stateChange", "screen": {"name": "Card terminal", "to": "Customer"},
                    "command": {"name": "Pay order"}, "events": [{"name": "Order paid", "stream": "Payments"}]}]})

                findings = [f.format(path) for f in model.check(path)[1]]

                self.assertEqual([self.finding(path, "line 3, title", name)] if refused else [], findings)


class EventClassTest(ValidatorCase):
    """`class` on an event is the published event's class name with its suffix, R14."""

    def with_class(self, value):
        return put(base_model(), ["slices", 0, "events", 0, "class"], value)

    def test_r14_a_domain_and_an_integration_class_pass(self):
        for value in ("OrderPaidEvent", "OrderPaidIntegrationEvent"):
            with self.subTest(value):
                self.assertEqual([], self.check(self.with_class(value)))

    def test_r14_a_class_with_whitespace_is_refused_naming_the_whitespace(self):
        for value in ("Order PaidEvent", "OrderPaidEvent ", "Order\tPaidEvent"):
            with self.subTest(repr(value)):
                findings = self.check(self.with_class(value))

                self.assertEqual([("R14", f"the class `{value}` holds whitespace")],
                                 [(f.rule, f.problem) for f in findings])
                self.assertIn("such as `OrderPaidEvent` or `OrderPaidIntegrationEvent`", findings[0].fix)

    def test_r14_a_class_without_the_event_suffix_is_refused_naming_the_suffix(self):
        for value in ("OrderPaid", "OrderPaidEvents", "event"):
            with self.subTest(value):
                findings = self.check(self.with_class(value))

                self.assertEqual([("R14", f"the class `{value}` does not end in `Event`")],
                                 [(f.rule, f.problem) for f in findings])

    def test_r14_a_class_that_is_not_text_goes_through_r3_alone(self):
        for value, problem in ((5, "class is a number, not text"), (None, "class has no value"),
                               (True, "class is a boolean, not text")):
            with self.subTest(repr(value)):
                findings = self.check(self.with_class(value))

                self.assertEqual([("R3", problem)], [(f.rule, f.problem) for f in findings])

    def test_r14_the_finding_points_at_the_class_line_of_the_event(self):
        path = self.write_model(self.with_class("OrderPaid"))

        findings = [f.format(path) for f in model.check(path)[1]]

        self.assertEqual(1, len(findings))
        self.assertRegex(findings[0], r"slice 1 `Ring up`\.events\[1\]\.class: the class `OrderPaid` does not end")
        self.assertTrue(findings[0].endswith("[R14]"), findings[0])

    def test_a_class_on_anything_but_an_event_is_an_r1_unknown_key(self):
        for path, kind in ((["slices", 0, "command", "class"], "command"),
                           (["slices", 0, "screen", "class"], "screen"),
                           (["slices", 1, "readmodel", "class"], "readmodel"),
                           (["slices", 2, "automation", "class"], "automation")):
            with self.subTest(kind):
                findings = self.check(put(base_model(), path, "OrderPaidEvent"))

                self.assertEqual([("R1", f"`class` is not a key in a {kind}")],
                                 [(f.rule, f.problem) for f in findings])

    def test_r12_ignores_a_class_that_reads_as_a_code_identifier(self):
        self.assertEqual([], self.check(self.with_class("com.example.OrderPaid_IntegrationEvent")))

    def test_event_kind_is_integration_for_a_class_ending_in_integration_event(self):
        self.assertEqual("integration", model.event_kind({"name": "x", "class": "OrderPaidIntegrationEvent"}))

    def test_event_kind_is_domain_for_any_other_event_class(self):
        for value in ("OrderPaidEvent", "Event", "IntegrationEventEvent"):
            with self.subTest(value):
                self.assertEqual("domain", model.event_kind({"class": value}))

    def test_event_kind_is_none_without_a_class_and_for_a_class_r14_refuses(self):
        for event in ({"name": "x"}, {"class": "OrderPaid"}, {"class": "Order PaidEvent"}, {"class": 5},
                      {"class": None}, {"class": ""}, {"class": "OrderPaidIntegrationEvent\n"}):
            with self.subTest(event):
                self.assertIsNone(model.event_kind(event))


# ----------------------------------------------------------------------------- fields and R13


class FieldsTest(ValidatorCase):
    """`fields` on a command, an event and a readmodel, and R13 (data completeness) over them."""

    ACTION = "Add it to `Ring up order` with the same name, type and `list`, or mark it `generated: true` when the system makes it"
    ON_ONE_OF = "Give it the same name, type and `list` on one of `Order rung up`, or drop it from the readmodel"

    def one_slice(self, command_fields=None, event_fields=None, **keys):
        command = {"name": "Ring up order"}
        event = {"name": "Order rung up", "stream": "Orders"}
        if command_fields is not None:
            command["fields"] = command_fields
        if event_fields is not None:
            event["fields"] = event_fields
        return {"eventmodel": 1, "title": "Ring up a coffee", "slices": [{
            "name": "Ring up the order", "type": "stateChange", "screen": {"name": "Till", "to": "Barista"},
            "command": command, "events": [event], **keys}]}

    def finding_tuples(self, data):
        return [(f.rule, f.where.split(", ", 1)[1], f.problem) for f in self.check(data)]

    # -- R13 on an event against its command

    def test_r13_an_event_field_of_another_type_is_refused_naming_the_type_the_command_has(self):
        path = fixture("r13-event-type-mismatch")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 15, slice 1 `Ring up the order`.events[1].fields[1]",
            "the field `drink`, `integer`, is not on the command `Ring up order`, which has it as `string`",
            self.ACTION)

    def test_r13_an_event_field_that_is_a_list_where_the_command_has_one_value_is_refused(self):
        path = fixture("r13-event-list-mismatch")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 15, slice 1 `Ring up the order`.events[1].fields[1]",
            "the field `drink`, a list of `string`, is not on the command `Ring up order`, which has it as `string`",
            self.ACTION)

    def test_r13_an_event_field_the_command_has_no_field_of_that_name_for_is_refused_without_a_namesake(self):
        for name in ("r13-event-name-mismatch", "r13-event-name-and-type-mismatch"):
            with self.subTest(name):
                path = fixture(name)
                field = "flavour" if name.endswith("name-mismatch") else "size"

                self.assert_exact_finding(
                    run_validate(path), path, "R13", "line 16, slice 1 `Ring up the order`.events[1].fields[2]",
                    f"the field `{field}`, `string`, is not on the command `Ring up order`", self.ACTION)

    def test_r13_an_event_recorded_by_two_commands_is_checked_against_each_that_declares_fields(self):
        path = fixture("r13-event-recorded-by-two-commands")

        run = run_validate(path)

        self.assertEqual(
            [f"{path}: line 16, slice 1 `Ring up the order`.events[1].fields[2]: the field `size`, `string`, is not "
             f"on the command `Ring up order`. {self.ACTION}. [R13]",
             f"{path}: line 15, slice 1 `Ring up the order`.events[1].fields[1]: the field `drink`, `string`, is not "
             f"on the command `Ring up by phone`. Add it to `Ring up by phone` with the same name, type and `list`, "
             "or mark it `generated: true` when the system makes it. [R13]"], run.lines)

    def test_r13_an_automation_slice_judges_its_event_against_the_command_it_runs(self):
        data = self.one_slice(command_fields=[{"name": "drink", "type": "string"}],
                              event_fields=[{"name": "drink", "type": "string"}])
        data["slices"].append({"name": "Print the receipt", "type": "automation",
                               "readmodel": {"name": "Receipts to print", "on": ["Order rung up"]},
                               "automation": {"name": "Receipt printer", "on": ["Order rung up"]},
                               "command": {"name": "Print receipt", "fields": [{"name": "drink", "type": "string"}]},
                               "events": [{"name": "Receipt printed", "stream": "Orders",
                                           "fields": [{"name": "drink", "type": "string"},
                                                      {"name": "copies", "type": "integer"}]}]})

        self.assertEqual(
            [("R13", "slice 2 `Print the receipt`.events[1].fields[2]",
              "the field `copies`, `integer`, is not on the command `Print receipt`")],
            self.finding_tuples(data))

    def test_r13_generated_exempts_an_event_field_from_the_command_and_nothing_else(self):
        path = fixture("r13-generated-exempt-and-source")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 2 slices, 3 lanes"]), (run.returncode, run.lines), run.stdout)

    def test_r13_generated_false_does_not_exempt_an_event_field_from_the_command(self):
        path = fixture("r13-generated-false-does-not-exempt")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 16, slice 1 `Ring up the order`.events[1].fields[2]",
            "the field `order`, `integer`, is not on the command `Ring up order`", self.ACTION)

    def test_r13_generated_exempts_only_the_field_it_sits_on(self):
        path = fixture("r13-generated-exempts-only-its-own-field")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 16, slice 1 `Ring up the order`.events[1].fields[2]",
            "the field `note`, `string`, is not on the command `Ring up order`", self.ACTION)

    def test_r13_a_command_with_an_empty_fields_list_still_judges_its_event(self):
        findings = self.finding_tuples(self.one_slice(
            command_fields=[],
            event_fields=[{"name": "drink", "type": "string"}, {"name": "size", "type": "string"}]))

        self.assertEqual(
            [("R13", "slice 1 `Ring up the order`.events[1].fields[1]",
              "the field `drink`, `string`, is not on the command `Ring up order`"),
             ("R13", "slice 1 `Ring up the order`.events[1].fields[2]",
              "the field `size`, `string`, is not on the command `Ring up order`")],
            findings)

    def test_r13_list_false_matches_a_field_with_no_list(self):
        path = fixture("r13-list-false-equals-omitted")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 1 slices, 3 lanes"]), (run.returncode, run.lines), run.stdout)

    def test_r13_optional_is_ignored_when_two_fields_are_matched(self):
        path = fixture("r13-optional-is-ignored")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 2 slices, 3 lanes"]), (run.returncode, run.lines), run.stdout)

    def test_r13_a_command_with_no_fields_leaves_its_event_unjudged(self):
        path = fixture("r13-event-skipped-when-its-command-has-no-fields")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 1 slices, 3 lanes"]), (run.returncode, run.lines), run.stdout)

    def test_r13_an_event_with_no_fields_is_not_judged_whatever_its_command_declares(self):
        findings = self.finding_tuples(self.one_slice(command_fields=[{"name": "drink", "type": "string"}]))

        self.assertEqual([], findings)

    # -- R13 on a readmodel against the events it is built on

    def test_r13_a_readmodel_field_of_another_type_is_refused_naming_the_type_the_event_has(self):
        path = fixture("r13-readmodel-type-mismatch")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 23, slice 2 `Unpaid orders on the till`.readmodel.fields[1]",
            "the field `drink`, `integer`, is on no event the readmodel is built `on`, and `Order rung up` has it "
            "as `string`", self.ON_ONE_OF)

    def test_r13_a_readmodel_field_that_is_a_list_where_the_event_has_one_value_is_refused(self):
        path = fixture("r13-readmodel-list-mismatch")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 23, slice 2 `Unpaid orders on the till`.readmodel.fields[1]",
            "the field `drink`, a list of `string`, is on no event the readmodel is built `on`, and "
            "`Order rung up` has it as `string`", self.ON_ONE_OF)

    def test_r13_a_readmodel_field_no_event_has_by_that_name_is_refused_without_a_namesake(self):
        path = fixture("r13-readmodel-name-mismatch")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 24, slice 2 `Unpaid orders on the till`.readmodel.fields[2]",
            "the field `flavour`, `string`, is on no event the readmodel is built `on`", self.ON_ONE_OF)

    def test_r13_the_namesake_is_found_on_whichever_on_event_holds_it_and_the_fix_lists_every_on_event(self):
        path = fixture("r13-readmodel-name-mismatch-across-events")

        self.assert_exact_finding(
            run_validate(path), path, "R13", "line 36, slice 3 `Unpaid orders on the till`.readmodel.fields[2]",
            "the field `amount`, `integer`, is on no event the readmodel is built `on`, and `Order paid` has it as "
            "`decimal`",
            "Give it the same name, type and `list` on one of `Order rung up`, `Order paid`, or drop it from the "
            "readmodel")

    def test_r13_a_readmodel_field_needs_to_match_only_one_of_its_on_events(self):
        path = fixture("r13-readmodel-field-on-any-on-event")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 3 slices, 5 lanes"]), (run.returncode, run.lines), run.stdout)

    def test_r13_a_generated_event_field_is_a_source_for_a_readmodel_but_only_when_name_type_and_list_match(self):
        with self.subTest("a generated field the readmodel repeats exactly is fine (fixture r13-generated-exempt-and-source)"):
            self.assertEqual(0, run_validate(fixture("r13-generated-exempt-and-source")).returncode)
        path = fixture("r13-generated-field-still-needs-a-matching-source")
        with self.subTest("a generated field of another type is not a source"):
            self.assert_exact_finding(
                run_validate(path), path, "R13", "line 24, slice 2 `Unpaid orders on the till`.readmodel.fields[1]",
                "the field `order`, `string`, is on no event the readmodel is built `on`, and `Order rung up` has it "
                "as `integer`", self.ON_ONE_OF)

    def test_r13_a_readmodel_is_not_judged_while_one_of_its_on_events_lists_no_fields(self):
        path = fixture("r13-readmodel-skipped-when-an-on-event-has-no-fields")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 3 slices, 5 lanes"]), (run.returncode, run.lines), run.stdout)

    def test_r13_a_readmodel_with_no_fields_is_not_judged(self):
        data = self.one_slice(command_fields=[{"name": "drink", "type": "string"}],
                              event_fields=[{"name": "drink", "type": "string"}])
        data["slices"].append({"name": "Unpaid orders", "type": "stateView", "screen": "Till",
                               "readmodel": {"name": "Unpaid orders", "on": ["Order rung up"]}})

        self.assertEqual([], self.finding_tuples(data))

    def test_r13_a_model_without_any_fields_validates_as_before(self):
        run = run_validate(fixture("valid-minimal"))

        self.assertEqual((0, [f"ok: {fixture('valid-minimal')}: 1 slices, 3 lanes"]), (run.returncode, run.lines))

    def test_r13_an_empty_fields_list_counts_as_declaring_so_each_readmodel_field_is_refused(self):
        data = self.one_slice(command_fields=[], event_fields=[])
        data["slices"].append({"name": "Unpaid orders", "type": "stateView", "screen": "Till",
                               "readmodel": {"name": "Unpaid orders", "on": ["Order rung up"],
                                             "fields": [{"name": "drink", "type": "string"},
                                                        {"name": "size", "type": "string"}]}})

        self.assertEqual(
            [("R13", "slice 2 `Unpaid orders`.readmodel.fields[1]",
              "the field `drink`, `string`, is on no event the readmodel is built `on`"),
             ("R13", "slice 2 `Unpaid orders`.readmodel.fields[2]",
              "the field `size`, `string`, is on no event the readmodel is built `on`")],
            self.finding_tuples(data))

    # -- a shape finding switches R13 off for that element

    def test_a_field_with_a_shape_finding_switches_off_r13_for_its_whole_element(self):
        path = fixture("r13-shape-finding-switches-off-the-element")

        self.assert_exact_finding(
            run_validate(path), path, "R3", "line 16, slice 1 `Ring up the order`.events[1].fields[2].optional",
            "`optional` is text, not true or false", "Write `true` or `false`")

    def test_a_shape_finding_on_the_command_leaves_its_event_unjudged_and_one_on_an_event_its_readmodel(self):
        bad = {"name": "drink", "type": "string", "optional": "yes"}
        with self.subTest("command"):
            data = self.one_slice(command_fields=[bad], event_fields=[{"name": "nowhere", "type": "string"}])
            self.assertEqual(["R3"], [f.rule for f in self.check(data)])
        with self.subTest("event"):
            data = self.one_slice(command_fields=[{"name": "drink", "type": "string"}], event_fields=[bad])
            data["slices"].append({"name": "Unpaid orders", "type": "stateView", "screen": "Till",
                                   "readmodel": {"name": "Unpaid orders", "on": ["Order rung up"],
                                                 "fields": [{"name": "nowhere", "type": "string"}]}})
            self.assertEqual(["R3"], [f.rule for f in self.check(data)])

    def test_a_shape_finding_on_one_element_does_not_switch_off_r13_for_another(self):
        data = self.one_slice(command_fields=[{"name": "drink", "type": "string"}],
                              event_fields=[{"name": "nowhere", "type": "string"}])
        data["slices"].append({"name": "Unpaid orders", "type": "stateView", "screen": "Till",
                               "readmodel": {"name": "Unpaid orders", "on": ["Order rung up"],
                                             "fields": [{"name": "drink", "type": "string", "list": 1}]}})

        self.assertEqual([("R13", "slice 1 `Ring up the order`.events[1].fields[1]"),
                          ("R3", "slice 2 `Unpaid orders`.readmodel.fields[1].list")],
                         sorted((f.rule, f.where.split(", ", 1)[1]) for f in self.check(data)))

    # -- R4

    def test_r4_a_field_name_used_twice_in_one_element_is_refused(self):
        path = fixture("r4-duplicate-field-name")

        self.assert_exact_finding(
            run_validate(path), path, "R4", "line 11, slice 1 `Ring up the order`.command.fields[2]",
            "two fields of the command are named `drink`", "Give each field its own name")

    def test_r4_field_names_that_differ_only_in_case_or_spelling_are_valid(self):
        path = fixture("r4-field-names-with-one-id")
        with self.subTest("Drink beside drink"):
            run = run_validate(path)
            self.assertEqual((0, [f"ok: {path}: 1 slices, 3 lanes"]), (run.returncode, run.lines), run.stdout)
        for names in (("orderId", "order_id"), ("数量", "量")):
            with self.subTest(names):
                fields = [{"name": n, "type": "string"} for n in names]
                self.assertEqual([], self.finding_tuples(self.one_slice(command_fields=fields)))

    def test_r4_the_same_field_name_in_two_elements_is_fine(self):
        field = [{"name": "drink", "type": "string"}]

        self.assertEqual([], self.finding_tuples(self.one_slice(command_fields=field, event_fields=field)))

    # -- R8

    def test_r8_generated_on_a_command_or_readmodel_field_is_refused(self):
        for name, where, kind in (
                ("r8-generated-on-a-command-field", "line 10, slice 1 `Ring up the order`.command.fields[1].generated",
                 "command"),
                ("r8-generated-on-a-readmodel-field",
                 "line 23, slice 2 `Unpaid orders on the till`.readmodel.fields[1].generated", "readmodel")):
            with self.subTest(kind):
                path = fixture(name)

                self.assert_exact_finding(
                    run_validate(path), path, "R8", where, f"a {kind}'s field is never `generated`",
                    "Drop `generated`, since only an event's field holds a value the system makes")

    # -- R3 and R1 on the shape of fields

    def test_r3_a_field_name_or_type_that_is_not_text_or_is_empty_is_refused(self):
        cases = {
            "name a number": ({"name": 5, "type": "string"}, "name", "field name is a number, not text"),
            "name empty": ({"name": "  ", "type": "string"}, "name", "field name is empty"),
            "type a number": ({"name": "drink", "type": 5}, "type", "field type is a number, not text"),
            "type empty": ({"name": "drink", "type": ""}, "type", "field type is empty"),
        }
        for label, (field, key, problem) in cases.items():
            with self.subTest(label):
                findings = self.finding_tuples(self.one_slice(command_fields=[field]))

                self.assertEqual([("R3", f"slice 1 `Ring up the order`.command.fields[1].{key}", problem)], findings)

    def test_r3_optional_list_and_generated_must_be_true_or_false(self):
        for key in ("optional", "list", "generated"):
            for value, what in (("yes", "text"), (1, "a number"), (None, "empty")):
                with self.subTest(key=key, value=value):
                    field = {"name": "drink", "type": "string", key: value}
                    data = self.one_slice(event_fields=[field])
                    data["slices"][0]["command"]["fields"] = [{"name": "drink", "type": "string"}]

                    self.assertEqual(
                        [("R3", f"slice 1 `Ring up the order`.events[1].fields[1].{key}",
                          f"`{key}` is {what}, not true or false")],
                        self.finding_tuples(data))

    def test_r1_fields_that_is_not_a_list_is_refused(self):
        for value, what in (("drink", "text"), ({"name": "drink"}, "a mapping")):
            with self.subTest(what):
                findings = self.finding_tuples(self.one_slice(command_fields=value))

                self.assertEqual([("R1", "slice 1 `Ring up the order`.command.fields", f"`fields` is {what}, not a list")],
                                 findings)

    def test_r1_a_field_that_is_not_a_mapping_is_refused(self):
        for entry, what in (("drink", "text"), (None, "empty"), (["drink"], "a list")):
            with self.subTest(what):
                findings = self.finding_tuples(self.one_slice(command_fields=[entry]))

                self.assertEqual([("R1", "slice 1 `Ring up the order`.command.fields[1]",
                                   f"field 1 is {what}, not a mapping")], findings)

    def test_r1_a_stray_key_or_a_missing_name_or_type_in_a_field_is_refused(self):
        cases = {
            "stray key": ({"name": "drink", "type": "string", "unit": "cl"}, ".unit", "`unit` is not a key in a field"),
            "no name": ({"type": "string"}, "", "no `name` in a field"),
            "no type": ({"name": "drink"}, "", "no `type` in a field"),
        }
        for label, (field, suffix, problem) in cases.items():
            with self.subTest(label):
                findings = self.finding_tuples(self.one_slice(command_fields=[field]))

                self.assertEqual([("R1", f"slice 1 `Ring up the order`.command.fields[1]{suffix}", problem)], findings)

    def test_r1_fields_on_a_screen_or_an_automation_is_refused(self):
        field = [{"name": "drink", "type": "string"}]
        with self.subTest("screen"):
            data = self.one_slice()
            data["slices"][0]["screen"]["fields"] = field
            self.assertEqual([("R1", "slice 1 `Ring up the order`.screen.fields", "`fields` is not a key in a screen")],
                             self.finding_tuples(data))
        with self.subTest("automation"):
            data = self.one_slice()
            data["slices"].append({"name": "Chase", "type": "automation",
                                   "readmodel": {"name": "Chase list", "on": ["Order rung up"]},
                                   "automation": {"name": "Chaser", "on": ["Order rung up"], "fields": field},
                                   "command": {"name": "Chase order"},
                                   "events": [{"name": "Order chased", "stream": "Reminders"}]})
            self.assertEqual([("R1", "slice 2 `Chase`.automation.fields", "`fields` is not a key in a automation")],
                             self.finding_tuples(data))


class AllFindingsInOneRunTest(unittest.TestCase):
    def test_a_model_breaking_every_rule_prints_one_line_per_violation(self):
        path = fixture("many-violations")

        run = run_validate(path, "--stories", STORIES / "coffee")

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("ten findings, one line each"):
            self.assertEqual(10, len(run.lines), run.stdout)
        with self.subTest("every line names the file"):
            self.assertTrue(all(line.startswith(f"{path}: ") for line in run.lines), run.stdout)
        with self.subTest("every rule from R1 to R10 appears exactly once"):
            tags = Counter(re.search(r"\[(R\d+)\]$", line).group(1) for line in run.lines)
            self.assertEqual({f"R{k}": 1 for k in range(1, 11)}, dict(tags))
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)


# ----------------------------------------------------------------------------- the loader


class LoaderKeepsYamlOneTwoCoreTypesTest(ValidatorCase):
    def load(self, text):
        return model.load(self.write("m.yml", text))

    def test_yaml_one_one_lookalikes_stay_strings(self):
        data = self.load("on: Yes\nno: No\noff: off\nuntil: 1:30\nday: 2026-10-13\nhex: 0x1F\n")

        self.assertEqual({"on": "Yes", "no": "No", "off": "off", "until": "1:30",
                          "day": "2026-10-13", "hex": "0x1F"}, dict(data))
        for key, value in data.items():
            with self.subTest(key):
                self.assertIs(str, type(value))
                self.assertIs(str, type(key))

    def test_the_core_schema_types_are_still_typed(self):
        data = self.load("t: true\nf: False\ni: 12\nneg: -3\nfl: 1.5\nsci: 1e3\nn: ~\ne:\nnl: null\n")

        self.assertEqual({"t": True, "f": False, "i": 12, "neg": -3, "fl": 1.5, "sci": 1000.0,
                          "n": None, "e": None, "nl": None}, dict(data))
        self.assertIs(int, type(data["i"]))
        self.assertIs(bool, type(data["t"]))

    def test_lookalikes_survive_a_whole_model_that_would_otherwise_fail_r3(self):
        path = fixture("yaml11-lookalikes")

        run = run_validate(path)
        data = model.load(path)

        with self.subTest("the model validates, so `until: 1:30` was kept as text"):
            self.assertEqual((0, [f"ok: {path}: 2 slices, 4 lanes"]), (run.returncode, run.lines))
        with self.subTest("an event data key `on` and values Yes, No and a date are strings"):
            payload = data["slices"][0]["scenarios"][0]["when"]["Open"]
            self.assertEqual({"on": "Yes", "off": "No", "day": "2026-10-13", "at": "1:30"}, dict(payload))
        with self.subTest("`wait.until: 1:30` is the text 1:30"):
            self.assertEqual("1:30", data["slices"][1]["automation"]["wait"]["until"])

    def test_not_a_number_and_infinity_are_refused_as_data_with_the_line(self):
        for literal in (".nan", ".NaN", ".inf", "-.inf", ".Inf"):
            with self.subTest(literal):
                path = self.write("m.yml", f"title: x\nvalue: {literal}\n")

                with self.assertRaises(model.LoadError) as caught:
                    model.load(path)
                finding = caught.exception.finding()
                self.assertEqual(("YAML", "line 2"), (finding.rule, finding.where))
                self.assertIn(f"`{literal}` is not a number JSON can hold", finding.problem)
                self.assertIn("quote it to keep it as text", finding.fix)

    def test_not_a_number_comes_out_of_check_as_a_yaml_finding_with_no_data(self):
        data, findings = model.check(self.write("m.yml", "title: x\nvalue: .nan\n"))

        self.assertIsNone(data)
        self.assertEqual([("YAML", "line 2")], [(f.rule, f.where) for f in findings])

    def test_tags_that_make_values_json_cannot_hold_are_refused(self):
        for text in ("x: !!timestamp 2026-10-13\n", "x: !!binary aGk=\n", "x: !!set {a, b}\n"):
            with self.subTest(text.strip()):
                with self.assertRaises(model.LoadError) as caught:
                    self.load(text)
                self.assertIn("makes a value JSON cannot hold", str(caught.exception))

    def test_a_python_object_tag_is_refused_and_runs_nothing(self):
        marker = self.tmp / "ran"

        with self.assertRaises(model.LoadError):
            self.load(f"x: !!python/object/apply:pathlib.Path.touch [!!python/object/apply:pathlib.Path [{marker}]]\n")

        self.assertFalse(marker.exists())

    def test_a_duplicate_key_is_refused_with_both_lines(self):
        with self.assertRaises(model.LoadError) as caught:
            self.load("a: 1\nb: 2\na: 3\n")

        finding = caught.exception.finding()
        self.assertEqual(("YAML", "line 3"), (finding.rule, finding.where))
        self.assertIn("`a` appears twice in one mapping, first at line 1", finding.problem)

    def test_a_duplicate_key_in_a_nested_mapping_is_refused(self):
        with self.assertRaises(model.LoadError) as caught:
            self.load("outer:\n  inner: 1\n  inner: 2\n")

        self.assertEqual("line 3", caught.exception.finding().where)

    def test_a_duplicate_key_in_a_model_file_is_refused_through_the_command_line(self):
        path = fixture("duplicate-key")

        self.assert_single_finding(run_validate(path), path, "YAML", "line 10",
                                   "`title` appears twice in one mapping, first at line 2", "Keep one of them")

    def test_an_alias_is_refused_with_its_line_column_and_the_write_it_out_fix(self):
        with self.assertRaises(model.LoadError) as caught:
            self.load("a: &x one\nb: *x\n")

        finding = caught.exception.finding()
        self.assertEqual(("YAML", "line 2, column 4"), (finding.rule, finding.where))
        self.assertEqual("the alias `*x` repeats another value", finding.problem)
        self.assertEqual("Write the value out where the alias stands", finding.fix)

    def test_an_alias_of_a_collection_is_refused_too(self):
        with self.assertRaises(model.LoadError) as caught:
            self.load("base: &b {k: v}\nuse: *b\n")

        self.assertEqual("line 2, column 6", caught.exception.finding().where)

    def test_a_self_referential_alias_is_refused_instead_of_building_a_cycle(self):
        path = self.write("loop.eventmodel.yml", "eventmodel: 1\ntitle: t\nslices: &a [*a]\n")

        run = run_validate(path)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("one YAML finding with line, column, problem and fix"):
            self.assertEqual([f"{path}: line 3, column 13: the alias `*a` repeats another value. "
                              "Write the value out where the alias stands. [YAML]"], run.lines)
        with self.subTest("no traceback"):
            self.assertEqual("", run.stderr)

    def test_deeply_nested_lists_are_a_yaml_finding_instead_of_a_traceback(self):
        path = self.write("deep.eventmodel.yml", "eventmodel: 1\ntitle: t\nslices: " + "[" * 500 + "\n")

        self.assert_exact_finding(run_validate(path), path, "YAML", "file",
                                  "YAML cannot read this, the nesting is too deep",
                                  "Flatten the nesting of the lists and mappings")

    def test_an_anchor_without_an_alias_still_loads(self):
        data = self.load("a: &x one\nb: two\n")

        self.assertEqual({"a": "one", "b": "two"}, dict(data))

    def test_a_key_that_is_not_text_is_refused_with_the_quote_fix(self):
        for text, shown in (("1: a\n", "1"), ("true: a\n", "true"), ("? [a]\n: b\n", "a collection")):
            with self.subTest(text.strip()):
                with self.assertRaises(model.LoadError) as caught:
                    self.load(text)
                finding = caught.exception.finding()
                self.assertEqual(f"the key `{shown}` is not text", finding.problem)
                self.assertEqual("Quote the key", finding.fix)

    def test_a_parse_error_gives_the_line_and_column(self):
        data, findings = model.check(self.write("m.yml", "slices:\n  - name: a: b\n"))

        self.assertIsNone(data)
        self.assertEqual(1, len(findings))
        self.assertEqual(("YAML", "line 2, column 12"), (findings[0].rule, findings[0].where))
        self.assertIn("mapping values are not allowed here", findings[0].problem)

    def test_a_parse_error_always_carries_the_quoting_hint(self):
        _, findings = model.check(self.write("m.yml", "a: [1, 2\nb: 3\n"))

        self.assertIn("Quote the value when it holds `: `", findings[0].fix)

    def test_an_unquoted_cron_value_gives_line_column_and_the_quoting_hint(self):
        path = fixture("schedule-unquoted")

        self.assert_single_finding(run_validate(path), path, "YAML", "line 6, column 51",
                                   "YAML cannot read this",
                                   "Quote the value when it holds `: ` or starts with one of `*`")

    def test_the_quoting_hint_names_a_cron_schedule_as_the_usual_case(self):
        run = run_validate(fixture("schedule-unquoted"))

        self.assertIn("a cron schedule being the usual case", run.stdout)

    def test_an_empty_file_is_refused_as_not_a_mapping(self):
        run = run_validate(self.write("empty.eventmodel.yml", ""))

        self.assertEqual(1, run.returncode)
        self.assertIn("the file holds empty, not a mapping", run.stdout)
        self.assertTrue(run.lines[0].endswith("[R1]"))

    def test_a_file_holding_a_list_is_refused_as_not_a_mapping(self):
        run = run_validate(self.write("list.eventmodel.yml", "- 1\n- 2\n"))

        self.assertEqual(1, run.returncode)
        self.assertIn("the file holds a list, not a mapping", run.stdout)


# ----------------------------------------------------------------------------- text slots and ids


def base_model():
    """A valid model with all three slice types and every element kind, to mutate one spot at a time."""
    return {
        "eventmodel": 1,
        "title": "Take orders",
        "slices": [
            {"name": "Ring up", "type": "stateChange",
             "screen": {"name": "Till", "to": "Barista"},
             "command": {"name": "Ring up order"},
             "events": [{"name": "Order rung up", "stream": "Orders"}],
             "scenarios": [{"name": "A drink is rung up", "then": ["Order rung up"]}]},
            {"name": "Amount due", "type": "stateView",
             "readmodel": {"name": "Unpaid orders", "on": ["Order rung up"]},
             "screen": {"name": "Card terminal", "to": "Customer"}},
            {"name": "Print the receipt", "type": "automation",
             "readmodel": {"name": "Receipts to print", "on": ["Order rung up"]},
             "automation": {"name": "Receipt printer", "on": ["Order rung up"]},
             "command": {"name": "Print receipt"},
             "events": [{"name": "Receipt printed", "stream": "Payments"}]},
        ],
    }


def put(data, path, value):
    """Set the value at a path of keys and indexes and hand back the whole model."""
    spot = data
    for step in path[:-1]:
        spot = spot[step]
    spot[path[-1]] = value
    return data


def second_slice(screen=None, command=None, event=None, name="Second"):
    """A stateChange slice whose own names collide with nothing, unless one is given."""
    return {"name": name, "type": "stateChange",
            "screen": screen or {"name": "Second screen", "to": "Barista"},
            "command": command or {"name": "Second command"},
            "events": [event or {"name": "Second event", "stream": "Second stream"}]}


class TextSlotsTest(ValidatorCase):
    def test_the_base_model_used_for_mutation_is_valid(self):
        self.assertEqual([], self.check(base_model()))

    def test_a_null_stream_is_refused_as_text_with_no_value(self):
        findings = self.check(put(base_model(), ["slices", 0, "events", 0, "stream"], None))

        self.assertEqual([("R3", "stream has no value", "Write the stream")],
                         [(f.rule, f.problem, f.fix) for f in findings])

    def test_a_boolean_step_number_is_refused_though_a_boolean_is_an_int_in_python(self):
        data = put(base_model(), ["slices", 0, "step"], {"board": "Order coffee", "n": True})

        findings = self.check(data)

        self.assertEqual([("R3", "`n` is a boolean, not a sentence number")],
                         [(f.rule, f.problem) for f in findings])

    def test_a_step_number_that_is_not_a_positive_whole_number_is_refused(self):
        for n, shown in ((0, "0"), (-2, "-2"), (1.5, "a number"), ("2", "text"), (None, "empty")):
            with self.subTest(repr(n)):
                findings = self.check(put(base_model(), ["slices", 0, "step"], {"board": "Order coffee", "n": n}))

                self.assertEqual([("R3", f"`n` is {shown}, not a sentence number")],
                                 [(f.rule, f.problem) for f in findings])

    def test_scalars_that_are_not_text_get_the_quote_it_fix(self):
        cases = {
            "title": (["title"], 5, "title is a number, not text"),
            "title boolean": (["title"], True, "title is a boolean, not text"),
            "slice name": (["slices", 0, "name"], 7, "slice name is a number, not text"),
            "screen to": (["slices", 0, "screen", "to"], False, "screen's `to` is a boolean, not text"),
            "shows item": (["slices", 0, "screen", "shows"], [5], "entry 1 of `shows` is a number, not text"),
            "error text": (["slices", 0, "scenarios", 0, "then"], {"error": 404}, "error is a number, not text"),
        }
        for label, (path, value, problem) in cases.items():
            with self.subTest(label):
                findings = [f for f in self.check(put(base_model(), path, value)) if f.rule != "R15"]

                self.assertEqual([("R3", problem, "Quote it")], [(f.rule, f.problem, f.fix) for f in findings])


class ActionKeyTest(ValidatorCase):
    BELONGS = "The button's words belong in the stateChange slice that sends the command"

    def test_a_stateChange_slice_may_give_the_words_on_its_button(self):
        self.assertEqual([], self.check(put(base_model(), ["slices", 0, "action"], "Tap to pay")))

    def test_an_action_that_is_not_text_fails_the_text_check_as_a_button_label(self):
        cases = {
            "number": (5, "button label is a number, not text", "Quote it"),
            "empty": ("", "button label is empty", "Write the button label"),
            "null": (None, "button label has no value", "Write the button label"),
            "list": (["Pay"], "button label is a list, not text", "Write the button label as text"),
        }
        for label, (value, problem, fix) in cases.items():
            with self.subTest(label):
                findings = self.check(put(base_model(), ["slices", 0, "action"], value))

                self.assertEqual([("R3", problem, fix)], [(f.rule, f.problem, f.fix) for f in findings])

    def test_an_action_on_any_other_typed_slice_is_an_r2_that_points_at_the_stateChange_slice(self):
        for label, index, problem in (("stateView", 1, "a stateView slice has no action"),
                                      ("automation", 2, "an automation slice has no action")):
            with self.subTest(label):
                findings = self.check(put(base_model(), ["slices", index, "action"], "Tap to pay"))

                self.assertEqual([("R2", problem, self.BELONGS)], [(f.rule, f.problem, f.fix) for f in findings])

    def test_an_action_on_another_typed_slice_is_refused_whatever_its_value(self):
        findings = self.check(put(base_model(), ["slices", 1, "action"], 5))

        self.assertEqual([("R2", "a stateView slice has no action", self.BELONGS)],
                         [(f.rule, f.problem, f.fix) for f in findings])

    def test_the_hint_for_an_unknown_slice_key_lists_action_only_where_a_slice_may_have_one(self):
        def hint(index, drop_type=False):
            data = put(base_model(), ["slices", index, "colour"], "red")
            if drop_type:
                del data["slices"][index]["type"]
            findings = [f for f in self.check(data) if f.rule == "R1"]
            self.assertEqual(1, len(findings))
            return findings[0].fix

        with self.subTest("stateChange"):
            self.assertIn("`action`", hint(0))
        with self.subTest("untyped"):
            self.assertIn("`action`", hint(0, drop_type=True))
        with self.subTest("stateView"):
            self.assertNotIn("action", hint(1))
        with self.subTest("automation"):
            self.assertNotIn("action", hint(2))


class CronFieldProblemTest(unittest.TestCase):
    def test_a_valid_five_field_schedule_has_no_problem(self):
        for cron in ("*/5 * * * *", "* * * * *", "0 9 * * MON-FRI", "0,30 8-17/2 1 JAN *", "0 0 * * sun",
                     "0 0 1 jan *", "59 23 31 12 7", "0 0 * * 0", "0 0 * * mon-fri,sat"):
            with self.subTest(cron):
                self.assertIsNone(model.cron_field_problem(cron))

    def test_an_invalid_field_is_named_with_its_field_and_what_is_wrong_with_it(self):
        cases = {
            "99 99 99 99 99": "`99` in its minute field, outside 0 to 59",
            "a b c d e": "`a` in its minute field",
            "*/0 * * * *": "the step `/0` in its minute field",
            "*/x * * * *": "the step `/x` in its minute field",
            "5-1 * * * *": "the backwards range `5-1` in its minute field",
            "0 0 * * 8": "`8` in its day of week field, outside 0 to 7",
            "1-2-3 * * * *": "`1-2-3` in its minute field",
            "0 0 0 * *": "`0` in its day of month field, outside 1 to 31",
            "60 * * * *": "`60` in its minute field, outside 0 to 59",
            "* 24 * * *": "`24` in its hour field, outside 0 to 23",
            "* * 32 * *": "`32` in its day of month field, outside 1 to 31",
            "* * * 13 *": "`13` in its month field, outside 1 to 12",
            "* * * 0 *": "`0` in its month field, outside 1 to 12",
            "* * * FOO *": "`FOO` in its month field",
            "1,x * * * *": "`x` in its minute field",
            "1-70 * * * *": "`1-70` in its minute field, outside 0 to 59",
            "*/ * * * *": "the step `/` in its minute field",
            "1-2/ * * * *": "the step `/` in its minute field",
            "\u00b2 * * * *": "`\u00b2` in its minute field",
            "\u0663 * * * *": "`\u0663` in its minute field",
            "*/\u0663 * * * *": "the step `/\u0663` in its minute field",
        }
        for cron, phrase in cases.items():
            with self.subTest(cron):
                self.assertEqual(phrase, model.cron_field_problem(cron))


class IdentTest(unittest.TestCase):
    def test_ident_folds_case_drops_accents_and_hyphenates_runs(self):
        cases = {
            "Order rung up": "order-rung-up",
            "  --Order,, RUNG!! up--  ": "order-rung-up",
            "Übersicht": "ubersicht",
            "Café au lait": "cafe-au-lait",
            "Straße": "strasse",
            "Smørrebrød": "sm-rrebr-d",
            "Mahnung 督促": "mahnung",
            "ＦＵＬＬ１２": "full12",
        }
        for spelling, expected in cases.items():
            with self.subTest(spelling):
                self.assertEqual(expected, model.ident(spelling))

    def test_ident_of_text_without_a_latin_letter_or_digit_is_empty(self):
        for spelling in ("!!!", "注文", "ø", " - "):
            with self.subTest(spelling):
                self.assertEqual("", model.ident(spelling))

    def test_every_non_empty_ident_matches_the_schema_pattern(self):
        for spelling in ("Order rung up", "Straße 通り", "Smørrebrød og 注文", "a--b", "ÅÄÖ 1", "x_y.z", "Ⅻ"):
            with self.subTest(spelling):
                result = model.ident(spelling)
                self.assertRegex(result, ID_PATTERN)


# (source, path in the base model, how the second spelling is added so only its id collides)
EMPTY_ID_SOURCES = {
    "title": ["title"],
    "slice name": ["slices", 0, "name"],
    "screen name": ["slices", 0, "screen", "name"],
    "command name": ["slices", 0, "command", "name"],
    "event name": ["slices", 0, "events", 0, "name"],
    "readmodel name": ["slices", 1, "readmodel", "name"],
    "automation name": ["slices", 2, "automation", "name"],
    "stream name": ["slices", 0, "events", 0, "stream"],
    "screen to": ["slices", 0, "screen", "to"],
    "scenario name": ["slices", 0, "scenarios", 0, "name"],
}


def collide_slice(data):
    data["slices"].append(second_slice(name="RING UP"))


def collide_screen(data):
    data["slices"].append(second_slice(screen={"name": "till", "to": "Barista"}))


def collide_command(data):
    data["slices"].append(second_slice(command={"name": "ring up ORDER"}))


def collide_event(data):
    data["slices"].append(second_slice(event={"name": "order RUNG up", "stream": "Second stream"}))


def collide_readmodel(data):
    data["slices"].append({"name": "Second view", "type": "stateView",
                           "readmodel": {"name": "UNPAID orders", "on": ["Order rung up"]},
                           "screen": "Card terminal"})


def collide_automation(data):
    data["slices"].append({"name": "Second automation", "type": "automation",
                           "readmodel": {"name": "Second list", "on": ["Order rung up"]},
                           "automation": {"name": "receipt PRINTER", "on": ["Order rung up"]},
                           "command": {"name": "Second command"},
                           "events": [{"name": "Second event", "stream": "Second stream"}]})


def collide_stream(data):
    data["slices"].append(second_slice(event={"name": "Second event", "stream": "orders"}))


def collide_actor(data):
    data["slices"].append(second_slice(screen={"name": "Second screen", "to": "barista"}))


def collide_scenario(data):
    data["slices"][0]["scenarios"].append({"name": "a DRINK is rung up", "then": ["Order rung up"]})


# what is named: (how the second spelling is added, first spelling, second spelling, problem, fix)
def spelled_twice(what):
    return (lambda first, second: f"two names for one {what}, `{first}` and `{second}`",
            f"Spell the {what} the same way everywhere")


def give_one_id(what):
    return (lambda first, second: f"`{first}` and `{second}` give one {what} id",
            f"Rename one of them so each {what} has its own id")


COLLISIONS = {
    "slice": (collide_slice, "Ring up", "RING UP", *give_one_id("slice")),
    "screen": (collide_screen, "Till", "till", *spelled_twice("screen")),
    "command": (collide_command, "Ring up order", "ring up ORDER", *spelled_twice("command")),
    "event": (collide_event, "Order rung up", "order RUNG up", *spelled_twice("event")),
    "readmodel": (collide_readmodel, "Unpaid orders", "UNPAID orders", *spelled_twice("readmodel")),
    "automation": (collide_automation, "Receipt printer", "receipt PRINTER", *spelled_twice("automation")),
    "stream": (collide_stream, "Orders", "orders", *spelled_twice("stream")),
    "actor": (collide_actor, "Barista", "barista", *spelled_twice("actor")),
    "scenario": (collide_scenario, "A drink is rung up", "a DRINK is rung up", *give_one_id("scenario")),
}


class IdsFromNamesTest(ValidatorCase):
    def test_a_name_that_gives_an_empty_id_is_an_r4_finding_in_each_of_the_six_sources(self):
        for source, path in EMPTY_ID_SOURCES.items():
            for spelling in ("!!!", "注文"):
                with self.subTest(source=source, spelling=spelling):
                    findings = self.check(put(base_model(), path, spelling))

                    empty = [f for f in findings if f.rule == "R4" and f"`{spelling}` gives an empty id" in f.problem]
                    self.assertEqual(1, len(empty), [f.format("m") for f in findings])
                    self.assertIn("at least one letter a to z or digit", empty[0].fix)

    def test_two_spellings_of_one_id_are_an_r4_finding_in_each_source_that_can_repeat(self):
        for what, (collide, first, second, problem, fix) in COLLISIONS.items():
            with self.subTest(what):
                data = base_model()
                collide(data)

                findings = self.check(data)

                self.assertEqual([("R4", problem(first, second), fix)], [(f.rule, f.problem, f.fix) for f in findings])

    def test_the_collision_finding_names_both_spellings(self):
        data = base_model()
        collide_stream(data)

        problem = self.check(data)[0].problem

        self.assertEqual("two names for one stream, `Orders` and `orders`", problem)

    def test_the_same_slice_name_twice_is_an_r4_finding_with_the_own_name_fix(self):
        data = base_model()
        data["slices"].append(second_slice(name="Ring up"))

        findings = self.check(data)

        self.assertEqual([("R4", "two slices are named `Ring up`", "Give each slice its own name")],
                         [(f.rule, f.problem, f.fix) for f in findings])

    def test_an_element_defined_twice_under_one_spelling_is_an_r5_finding(self):
        data = base_model()
        data["slices"].append(second_slice(screen={"name": "Till", "to": "Barista"}))

        findings = self.check(data)

        self.assertEqual(1, len(findings))
        self.assertEqual("R5", findings[0].rule)
        self.assertIn("the screen `Till` is defined twice", findings[0].problem)
        self.assertIn("Define it once and refer to it by name", findings[0].fix)

    def test_a_reference_in_another_spelling_is_pointed_at_the_defined_one(self):
        data = base_model()
        put(data, ["slices", 2, "automation", "on"], ["ORDER rung up"])

        findings = self.check(data)

        self.assertEqual([("R5", "Write it as `Order rung up`, the spelling it is defined with")],
                         [(f.rule, f.fix) for f in findings])


class UnicodeNamesTest(unittest.TestCase):
    PATH = fixture("ids-unicode")

    def test_a_model_with_sharp_s_slashed_o_and_cjk_in_every_source_validates(self):
        run = run_validate(self.PATH)

        self.assertEqual((0, [f"ok: {self.PATH}: 3 slices, 4 lanes"]), (run.returncode, run.lines))

    def test_every_id_the_model_gives_is_non_empty_and_matches_the_schema_pattern(self):
        data = model.load(self.PATH)
        parsed = model.Model(data)
        names = {"title": [data["title"]],
                 "slice": [s["name"] for s in parsed.slices],
                 "actor": [s["to"] for s in parsed.elements["screen"].values()],
                 "stream": [e["stream"] for e in parsed.elements["event"].values()],
                 "scenario": [sc["name"] for s in parsed.slices for sc in s.get("scenarios", [])]}
        for kind in model.KINDS:
            names[kind] = list(parsed.elements[kind])

        for source, spellings in names.items():
            self.assertTrue(spellings, source)
            for spelling in spellings:
                with self.subTest(source=source, spelling=spelling):
                    self.assertRegex(model.ident(spelling), ID_PATTERN)

    def test_the_ids_those_names_give_are_the_expected_ascii_ones(self):
        self.assertEqual(
            {"Smørrebrød og 注文": "sm-rrebr-d-og", "Straße 通り": "strasse", "Kasse Ø": "kasse",
             "Gæst 客": "g-st", "Bestelle ß": "bestelle-ss", "Zahlungen 支払い": "zahlungen",
             "Weiße Bestellung 注文": "weisse-bestellung", "Mahnung 督促": "mahnung", "Übersicht": "ubersicht"},
            {spelling: model.ident(spelling) for spelling in (
                "Smørrebrød og 注文", "Straße 通り", "Kasse Ø", "Gæst 客", "Bestelle ß", "Zahlungen 支払い",
                "Weiße Bestellung 注文", "Mahnung 督促", "Übersicht")})


# ----------------------------------------------------------------------------- wait, then


class AutomationAndScenarioTest(ValidatorCase):
    def test_a_repeated_unless_is_refused_with_the_name_each_event_once_fix(self):
        path = fixture("wait-unless-repeated")

        self.assert_single_finding(run_validate(path), path, "R6", "line 17",
                                   "`unless` names `Order paid` more than once", "Name each event once")

    def test_a_repeated_then_event_is_refused_with_the_name_each_event_once_fix(self):
        path = fixture("r6-then-repeated")

        self.assert_exact_finding(run_validate(path), path, "R6", "line 13, slice 1 `Pay`.scenarios[1].then",
                                  "`then` names `Order paid` more than once", "Name each event once")

    def test_two_repeated_then_events_are_listed_together_in_one_finding(self):
        data = base_model()
        data["slices"][0]["events"].append({"name": "Order cancelled", "stream": "Orders"})
        data["slices"][0]["scenarios"][0]["then"] = ["Order rung up", "Order cancelled",
                                                      "Order rung up", "Order cancelled"]

        findings = self.check(data)

        self.assertEqual([("R6", "`then` names `Order cancelled`, `Order rung up` more than once",
                           "Name each event once")],
                         [(f.rule, f.problem, f.fix) for f in findings])

    def test_a_readmodel_on_naming_one_event_twice_is_refused_at_the_on_with_the_name_each_event_once_fix(self):
        data = put(base_model(), ["slices", 1, "readmodel", "on"], ["Order rung up", "Order rung up"])

        findings = self.check(data)

        self.assertEqual([("R6", "slice 2 `Amount due`.readmodel.on",
                           "`on` names `Order rung up` more than once", "Name each event once")],
                         [(f.rule, f.where.split(", ", 1)[1], f.problem, f.fix) for f in findings])

    def test_an_automation_on_naming_one_event_twice_is_refused_at_the_on_with_the_name_each_event_once_fix(self):
        data = put(base_model(), ["slices", 2, "automation", "on"], ["Order rung up", "Order rung up"])

        findings = self.check(data)

        self.assertEqual([("R6", "slice 3 `Print the receipt`.automation.on",
                           "`on` names `Order rung up` more than once", "Name each event once")],
                         [(f.rule, f.where.split(", ", 1)[1], f.problem, f.fix) for f in findings])

    def test_an_automation_on_naming_one_unknown_event_twice_is_one_r5_finding(self):
        data = put(base_model(), ["slices", 2, "automation", "on"], ["Ghost", "Ghost"])

        findings = self.check(data)

        self.assertEqual(1, len([f for f in findings if f.rule == "R5"]), [f.problem for f in findings])

    def test_a_readmodel_on_naming_one_command_twice_is_one_r6_is_a_command_finding(self):
        data = put(base_model(), ["slices", 1, "readmodel", "on"], ["Ring up order", "Ring up order"])

        findings = self.check(data)

        self.assertEqual(1, len([f for f in findings if "is a command" in f.problem]), [f.problem for f in findings])

    def test_an_unless_naming_one_unknown_event_twice_is_one_r5_finding(self):
        data = base_model()
        data["slices"][2]["automation"]["wait"] = {"until": "a minute later", "unless": ["Ghost", "Ghost"]}

        findings = self.check(data)

        self.assertEqual(1, len([f for f in findings if f.rule == "R5"]), [f.problem for f in findings])

    def test_two_repeated_on_events_are_listed_sorted_in_one_finding(self):
        data = base_model()
        data["slices"][0]["events"].append({"name": "Order cancelled", "stream": "Orders"})
        put(data, ["slices", 1, "readmodel", "on"],
            ["Order rung up", "Order cancelled", "Order rung up", "Order cancelled"])

        findings = self.check(data)

        self.assertEqual([("R6", "`on` names `Order cancelled`, `Order rung up` more than once",
                           "Name each event once")],
                         [(f.rule, f.problem, f.fix) for f in findings])

    def test_an_empty_unless_is_refused(self):
        data = base_model()
        data["slices"][2]["automation"]["wait"] = {"until": "a minute later", "unless": []}

        findings = self.check(data)

        self.assertEqual([("R6", "`unless` is empty")], [(f.rule, f.problem) for f in findings])

    def test_a_schedule_with_five_fields_that_are_out_of_range_is_one_r6_finding(self):
        path = fixture("r6-schedule-out-of-range")

        self.assert_single_finding(
            run_validate(path), path, "R6", "line 6",
            "the schedule `99 99 99 99 99` has `99` in its minute field, outside 0 to 59",
            "Write each field as `*`, a number, a range `a-b` or a list of them, with an optional `/step`, "
            "such as `\"*/5 * * * *\"`")

    def test_a_schedule_with_a_slash_and_no_step_is_one_r6_finding(self):
        path = fixture("r6-schedule-empty-step")

        self.assert_single_finding(
            run_validate(path), path, "R6", "line 6",
            "the schedule `*/ * * * *` has the step `/` in its minute field",
            "Write each field as `*`, a number, a range `a-b` or a list of them, with an optional `/step`, "
            "such as `\"*/5 * * * *\"`")

    def test_a_schedule_with_a_superscript_digit_is_one_r6_finding_and_no_traceback(self):
        path = fixture("r6-schedule-superscript-digit")

        run = run_validate(path)

        self.assert_single_finding(
            run, path, "R6", "line 6", "the schedule `\u00b2 * * * *` has `\u00b2` in its minute field",
            "Write each field as `*`, a number, a range `a-b` or a list of them, with an optional `/step`, "
            "such as `\"*/5 * * * *\"`")
        self.assertNotIn("Traceback", run.stdout + run.stderr)

    def test_a_schedule_with_four_fields_is_refused_with_the_count(self):
        data = base_model()
        data["slices"][2]["automation"] = {"name": "Receipt printer", "schedule": "* * * *"}

        findings = self.check(data)

        self.assertEqual([("R6", "the schedule `* * * *` has 4 fields, not 5")],
                         [(f.rule, f.problem) for f in findings])

    def test_a_schedule_using_names_ranges_lists_and_steps_validates(self):
        data = base_model()
        data["slices"][2]["automation"] = {"name": "Receipt printer", "schedule": "0,30 8-17/2 1 JAN MON-FRI"}

        self.assertEqual([], self.check(data))

    def test_an_automation_with_both_on_and_schedule_is_refused(self):
        data = base_model()
        data["slices"][2]["automation"]["schedule"] = "*/5 * * * *"

        findings = self.check(data)

        self.assertEqual([("R6", "an automation has both `on` and `schedule`")],
                         [(f.rule, f.problem) for f in findings])

    def test_an_empty_then_list_is_refused_with_the_events_to_list_fix(self):
        data = base_model()
        data["slices"][0]["scenarios"][0]["then"] = []

        findings = self.check(data)

        self.assertEqual([("R9", "`then` is an empty list", "List the events this scenario ends with, or write `{error: <text>}`")],
                         [(f.rule, f.problem, f.fix) for f in findings])

    def test_a_stray_slice_key_does_not_hide_the_findings_of_its_scenarios(self):
        path = fixture("r1-stray-slice-key-with-scenario-finding")

        run = run_validate(path)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("two findings, one line each"):
            self.assertEqual(2, len(run.lines), run.stdout)
        with self.subTest("the stray key is an R1 finding"):
            self.assertIn("`colour` is not a slice key", run.lines[0])
            self.assertTrue(run.lines[0].endswith("[R1]"), run.lines[0])
        with self.subTest("the empty then in the same slice is still an R9 finding"):
            self.assertIn("line 13", run.lines[1])
            self.assertIn("`then` is an empty list", run.lines[1])
            self.assertTrue(run.lines[1].endswith("[R9]"), run.lines[1])
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)

    def findings_of(self, run):
        """Each output line as (rule, location, problem), so a run is asserted as the exact set of findings."""
        parsed = []
        for line in run.lines:
            m = re.match(r"^.*?: (line \d+), [^:]*: (.*?)\. .*\[(R\d+)\]$", line)
            self.assertIsNotNone(m, line)
            parsed.append((m.group(3), m.group(1), m.group(2)))
        return sorted(parsed)

    def test_an_unresolved_screen_does_not_hide_an_empty_then_in_the_same_slice(self):
        path = fixture("r5-unknown-screen-with-scenario-finding")

        run = run_validate(path)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("exactly the unresolved screen and the empty then"):
            self.assertEqual([("R5", "line 6", "no screen is named `Missing`"),
                              ("R9", "line 13", "`then` is an empty list")],
                             self.findings_of(run), run.stdout)
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)

    def test_an_unresolved_command_and_no_events_hide_only_the_checks_that_read_them(self):
        path = fixture("r5-unknown-command-with-independent-scenario-findings")

        run = run_validate(path)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("exactly the four findings, none about `when` or `Rung up`"):
            self.assertEqual(
                [("R4", "line 13", "two scenarios in slice 1 `Ring up the order` are named `S`"),
                 ("R5", "line 7", "no command is named `Nope`"),
                 ("R6", "line 8", "slice 1 `Ring up the order` records no event"),
                 ("R9", "line 14", "`then` is a mapping without exactly the key `error`")],
                self.findings_of(run), run.stdout)
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)

    def test_an_unresolved_readmodel_hides_only_the_given_check_of_a_state_view_scenario(self):
        path = fixture("r5-unknown-readmodel-with-scenario-findings")

        run = run_validate(path)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("exactly the unresolved readmodel and the two shape findings, none about `given`"):
            self.assertEqual([("R5", "line 6", "no readmodel is named `Gone`"),
                              ("R9", "line 11", "a stateView scenario has no `when`"),
                              ("R9", "line 12", "`then` is a list, not a mapping")],
                             self.findings_of(run), run.stdout)
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)

    def test_a_slice_without_a_type_reports_only_the_missing_type_and_no_scenario_finding(self):
        path = fixture("r2-no-type-with-empty-then")

        self.assert_single_finding(run_validate(path), path, "R2", "line 4",
                                   "slice 1 `Ring up the order` has no `type`", "Add `type`, one of")

    def test_a_when_with_an_empty_key_is_refused_with_the_name_as_key_fix(self):
        data = base_model()
        data["slices"][0]["scenarios"][0]["when"] = {"": {"drink": "tea"}}

        findings = self.check(data)

        self.assertEqual(
            [("R9", "the key of `when` is empty",
              "Write the name as the key, such as `{Ring up order: {drink: flat white}}`")],
            [(f.rule, f.problem, f.fix) for f in findings])

    def test_a_given_entry_with_an_empty_key_is_refused(self):
        data = base_model()
        data["slices"][0]["scenarios"][0]["given"] = [{"": {"drink": "tea"}}]

        findings = self.check(data)

        self.assertEqual([("R9", "the key of given entry 1 is empty")], [(f.rule, f.problem) for f in findings])

    def test_a_then_entry_with_a_blank_key_is_refused(self):
        data = base_model()
        data["slices"][0]["scenarios"][0]["then"] = [{"  ": {"drink": "tea"}}]

        findings = self.check(data)

        self.assertEqual([("R9", "the key of then entry 1 is empty")], [(f.rule, f.problem) for f in findings])


# ----------------------------------------------------------------------------- R10, the stories


class StepsAgainstStoriesTest(ValidatorCase):
    def test_a_step_naming_a_sentence_of_the_story_validates(self):
        path = fixture("step-order-coffee")

        run = run_validate(path, "--stories", STORIES / "coffee")

        self.assertEqual((0, [f"ok: {path}: 1 slices, 3 lanes"]), (run.returncode, run.lines))

    def test_a_step_naming_a_story_missing_from_the_directory_lists_the_titles_there(self):
        path = fixture("r10-unknown-board")
        directory = STORIES / "coffee"

        self.assert_single_finding(
            run_validate(path, "--stories", directory), path, "R10", "line 6",
            f"no story in `{directory}` is titled `The story nobody wrote`",
            "Name one of the titles there (`Order coffee`), or pass the right directory with `--stories`")

    def test_a_step_number_the_story_lacks_names_the_directory_and_lists_the_numbers_that_exist(self):
        path = fixture("r10-unknown-number")
        directory = STORIES / "coffee"

        self.assert_single_finding(
            run_validate(path, "--stories", directory), path, "R10", "line 6",
            f"the story `Order coffee` in `{directory}` has no sentence 9",
            "Use one of its sentence numbers, 1, 2, 3, 4, 5")

    def test_a_story_with_a_repeated_number_accepts_it_and_lists_it_once_when_another_is_missing(self):
        path = fixture("steps-repeated-n")
        directory = STORIES / "repeated-n"

        run = run_validate(path, "--stories", directory)

        with self.subTest("only the missing number 5 is a finding"):
            self.assertEqual(1, len(run.lines), run.stdout)
            self.assertIn("has no sentence 5", run.lines[0])
        with self.subTest("the repeated number 3 is accepted and appears once in the list"):
            self.assertTrue(run.lines[0].endswith("Use one of its sentence numbers, 1, 2, 3, 4. [R10]"), run.lines[0])
        with self.subTest("the finding points at the second slice"):
            self.assertIn("line 13, slice 2 `Mail the notice`", run.lines[0])
        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)

    def test_a_story_without_numbers_is_numbered_by_position(self):
        path = fixture("steps-implicit")
        directory = STORIES / "implicit"

        run = run_validate(path, "--stories", directory)

        with self.subTest("position 2 is accepted, only position 4 is a finding"):
            self.assertEqual(1, len(run.lines), run.stdout)
            self.assertIn("has no sentence 4", run.lines[0])
        with self.subTest("the positions that exist are 1, 2, 3"):
            self.assertTrue(run.lines[0].endswith("Use one of its sentence numbers, 1, 2, 3. [R10]"), run.lines[0])
        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)

    def test_a_malformed_spec_in_the_directory_is_a_finding_naming_the_file_and_no_traceback(self):
        path = fixture("step-order-coffee")
        directory = STORIES / "malformed"

        run = run_validate(path, "--stories", directory)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode)
        with self.subTest("one finding, tagged R10"):
            self.assertEqual(1, len(run.lines), run.stdout)
            self.assertTrue(run.lines[0].endswith("[R10]"), run.lines[0])
        with self.subTest("it names the broken file and why story2egn refuses it"):
            self.assertIn(f"{directory / 'broken.story.json'}: story2egn refuses this story, "
                          "sentence 1: 'from' names undeclared actor 'Ghost'", run.lines[0])
        with self.subTest("it carries the fix"):
            self.assertIn(f"Fix the story, or move it out of `{directory}`", run.lines[0])
        with self.subTest("no traceback"):
            self.assertNotIn("Traceback", run.stdout + run.stderr)

    def test_a_spec_that_is_not_json_is_a_finding_naming_the_file_and_no_traceback(self):
        path = fixture("step-order-coffee")
        directory = STORIES / "unparseable"

        run = run_validate(path, "--stories", directory)

        with self.subTest("exit status is 1 with one R10 finding"):
            self.assertEqual(1, run.returncode)
            self.assertEqual(1, len(run.lines), run.stdout)
            self.assertTrue(run.lines[0].endswith("[R10]"), run.lines[0])
        with self.subTest("it names the garbled file and the JSON error"):
            self.assertIn(f"{directory / 'garbled.story.json'}: story2egn refuses this story", run.lines[0])
            self.assertIn("invalid JSON", run.lines[0])
        with self.subTest("no traceback"):
            self.assertNotIn("Traceback", run.stdout + run.stderr)

    def test_two_specs_with_one_title_are_a_finding_naming_both_files(self):
        path = fixture("step-order-coffee")
        directory = STORIES / "twin-titles"

        self.assert_single_finding(
            run_validate(path, "--stories", directory), path, "R10", "line 6",
            f"2 stories in `{directory}` share the title `Order coffee`, `coffee-a.story.json` and `coffee-b.story.json`",
            "Give each story its own title")

    def test_a_stories_directory_that_does_not_exist_is_a_finding(self):
        path = fixture("step-order-coffee")
        directory = self.tmp / "nowhere"

        self.assert_single_finding(
            run_validate(path, "--stories", directory), path, "R10", "line 6",
            f"the stories directory `{directory}` does not exist",
            "Pass the directory holding the story with `--stories DIR`")

    def test_without_stories_the_directory_holding_the_model_is_searched(self):
        shutil.copy(fixture("step-order-coffee"), self.tmp / "step.eventmodel.yml")
        shutil.copy(STORIES / "coffee" / "order-coffee.story.json", self.tmp)

        run = run_validate(self.tmp / "step.eventmodel.yml")

        self.assertEqual((0, [f"ok: {self.tmp / 'step.eventmodel.yml'}: 1 slices, 3 lanes"]),
                         (run.returncode, run.lines))

    def test_without_stories_and_without_a_story_beside_the_model_the_step_is_a_finding(self):
        path = fixture("step-order-coffee")

        run = run_validate(path)

        self.assertEqual(1, run.returncode)
        self.assertIn(f"no story in `{FIXTURES}` is titled `Order coffee`", run.stdout)


# ----------------------------------------------------------------------------- the command line


class ExitCodesTest(ValidatorCase):
    def test_exit_0_for_a_valid_model(self):
        self.assertEqual(0, run_validate(fixture("valid-minimal")).returncode)

    def test_exit_1_for_findings(self):
        self.assertEqual(1, run_validate(fixture("r1-stray-key")).returncode)

    def test_exit_1_for_a_yaml_parse_error(self):
        self.assertEqual(1, run_validate(fixture("schedule-unquoted")).returncode)

    def test_exit_1_and_usage_on_stderr_when_no_model_is_given(self):
        run = run_validate()

        with self.subTest("exit status is 1, not argparse's 2"):
            self.assertEqual(1, run.returncode)
        with self.subTest("the usage and the error are on stderr"):
            self.assertIn("usage: validate.py", run.stderr)
            self.assertIn("the following arguments are required: MODEL", run.stderr)
        with self.subTest("stdout stays empty"):
            self.assertEqual("", run.stdout)

    def test_exit_1_for_an_unknown_option(self):
        run = run_validate(fixture("valid-minimal"), "--colour")

        self.assertEqual(1, run.returncode)
        self.assertIn("unrecognized arguments: --colour", run.stderr)

    def test_exit_1_for_stories_without_a_directory(self):
        run = run_validate(fixture("valid-minimal"), "--stories")

        self.assertEqual(1, run.returncode)
        self.assertIn("expected one argument", run.stderr)

    def test_exit_2_for_a_model_file_that_does_not_exist(self):
        missing = self.tmp / "missing.eventmodel.yml"

        run = run_validate(missing)

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode)
        with self.subTest("stderr says it cannot read the file"):
            self.assertIn(f"{missing}: cannot read:", run.stderr)
        with self.subTest("no stdout and no traceback"):
            self.assertEqual("", run.stdout)
            self.assertNotIn("Traceback", run.stderr)

    def test_exit_2_for_a_model_file_that_is_not_utf_8(self):
        path = self.tmp / "latin1.eventmodel.yml"
        path.write_bytes("title: Caf\xe9\n".encode("latin-1"))

        run = run_validate(path)

        self.assertEqual(2, run.returncode)
        self.assertIn("cannot read", run.stderr)
        self.assertNotIn("Traceback", run.stderr)

    def test_help_documents_the_exit_codes(self):
        run = run_validate("--help")

        self.assertEqual(0, run.returncode)
        self.assertIn("exit codes:", run.stdout)
        self.assertIn("--stories DIR", run.stdout)


# ----------------------------------------------------------------------------- without PyYAML


class WithoutPyYamlTest(unittest.TestCase):
    """-S starts the interpreter without site-packages, which hides PyYAML the way a bare python3 does."""

    CHILD = (
        "import json, os, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "calls = []\n"
        "os.execv = lambda *args: calls.append(args)\n"
        "import model\n"
        "try:\n"
        "    model.load(sys.argv[2])\n"
        "    raised = None\n"
        "except model.NoYaml as error:\n"
        "    raised = str(error)\n"
        "print(json.dumps({'raised': raised, 'execv_calls': len(calls)}))\n"
    )

    def run_child(self, *args, flags=("-S",), env=None):
        return Run(subprocess.run([sys.executable, *flags, *args], capture_output=True, text=True,
                                  env=env or child_env(isolated=True), timeout=60))

    def test_importing_model_does_not_import_pyyaml(self):
        run = self.run_child("-c", "import sys; sys.path.insert(0, sys.argv[1]); import model; "
                                   "print('yaml' in sys.modules)", str(HERE), flags=())

        self.assertEqual(("False", 0), (run.stdout.strip(), run.returncode), run.stderr)

    def test_load_without_pyyaml_raises_no_yaml_and_never_execs(self):
        run = self.run_child("-c", self.CHILD, str(HERE), str(fixture("valid-minimal")))

        self.assertEqual(0, run.returncode, run.stderr)
        report = json.loads(run.stdout)
        with self.subTest("NoYaml was raised with the UNSUPPORTED text"):
            self.assertEqual(UNSUPPORTED_LINE, report["raised"])
        with self.subTest("os.execv was not called"):
            self.assertEqual(0, report["execv_calls"])

    def test_help_works_without_pyyaml_even_when_the_relaunch_is_spent(self):
        env = child_env(isolated=True, **{model.RELAUNCH_GUARD: "1"})

        run = self.run_child(str(VALIDATE), "--help", env=env)

        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the usage is printed"):
            self.assertIn("usage: validate.py", run.stdout)
        with self.subTest("it did not reach the UNSUPPORTED line"):
            self.assertNotIn("UNSUPPORTED", run.stdout)

    def test_with_the_relaunch_spent_a_missing_pyyaml_exits_2_with_the_unsupported_line(self):
        env = child_env(isolated=True, **{model.RELAUNCH_GUARD: "1"})

        run = self.run_child(str(VALIDATE), str(fixture("valid-minimal")), env=env)

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode)
        with self.subTest("stdout is exactly the UNSUPPORTED line"):
            self.assertEqual([UNSUPPORTED_LINE], run.lines)
        with self.subTest("no traceback anywhere"):
            self.assertNotIn("Traceback", run.stdout + run.stderr)

    def test_without_site_packages_the_script_recovers_through_the_launcher(self):
        path = fixture("valid-minimal")

        run = self.run_child(str(VALIDATE), str(path))

        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the relaunched run validates the model"):
            self.assertEqual([f"ok: {path}: 1 slices, 3 lanes"], run.lines)
        with self.subTest("no traceback and no UNSUPPORTED line"):
            self.assertNotIn("Traceback", run.stderr)
            self.assertNotIn("UNSUPPORTED", run.stdout)

    def test_the_relaunch_carries_the_arguments_and_the_exit_status_of_a_finding(self):
        path = fixture("r10-unknown-number")

        run = self.run_child(str(VALIDATE), str(path), "--stories", str(STORIES / "coffee"))

        self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        self.assertEqual(1, len(run.lines))
        self.assertIn("has no sentence 9", run.lines[0])
        self.assertTrue(run.lines[0].endswith("[R10]"))


    RELAUNCH_CHILD = (
        "import json, os, sys\n"
        "here, argv0, script = sys.argv[1:4]\n"
        "sys.path.insert(0, here)\n"
        "sys.argv = [argv0]\n"
        "calls = []\n"
        "os.execv = lambda *args: calls.append(args)\n"
        "import model\n"
        "model.ensure_yaml(script, ['m.yml', '--stories', 'dir'])\n"
        "print(json.dumps({'calls': calls, 'launcher': str(model.LAUNCHER)}))\n"
    )

    def test_ensure_yaml_relaunches_the_script_it_is_given_and_not_argv_zero(self):
        script = str(HERE / "other.py")

        run = self.run_child("-c", self.RELAUNCH_CHILD, str(HERE), "/nowhere/argv0.py", script)

        self.assertEqual(0, run.returncode, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(
            [[sys.executable, [sys.executable, report["launcher"], os.path.realpath(script),
                               "m.yml", "--stories", "dir"]]],
            report["calls"])


# ----------------------------------------------------------------------------- regressions from review


def minimal_story(title="B", **sentence):
    """The smallest spec story2egn accepts, one sentence, with extra keys for that sentence."""
    return {"title": title, "actors": [{"name": "P", "icon": "Person"}],
            "sentences": [{"from": "P", "verb": "writes", "object": {"name": "O", "icon": "Document"}, **sentence}]}


class NoCrashOnOddInputTest(ValidatorCase):
    def test_a_slice_that_is_not_a_mapping_does_not_shift_the_scenarios_of_the_slices_after_it(self):
        path = self.write("shifted.eventmodel.yml", (
            "eventmodel: 1\ntitle: t\nslices:\n  - oops\n"
            "  - name: A\n    type: stateChange\n    screen: {name: S, to: P}\n    command: {name: C}\n"
            "    events:\n      - {name: E, stream: X}\n    scenarios:\n      - {name: s, then: [E]}\n"
            "  - name: B\n    type: stateChange\n    screen: S\n    command: {name: C2}\n"
            "    events:\n      - {name: E2, stream: X}\n"))

        self.assert_single_finding(run_validate(path), path, "R1", "line 4, slice 1",
                                   "slice 1 is text, not a mapping",
                                   "Write each slice as a mapping with `name` and `type`")

    def test_an_event_with_an_empty_id_stays_registered_so_a_reference_to_it_is_not_an_r5(self):
        path = self.write("registered.eventmodel.yml", (
            "eventmodel: 1\ntitle: t\nslices:\n  - name: A\n    type: stateChange\n"
            "    screen: {name: S, to: P}\n    command: {name: C}\n    events:\n"
            "      - {name: 注文, stream: X}\n"
            "  - name: V\n    type: stateView\n    readmodel: {name: R, on: [注文]}\n    screen: S\n"))

        self.assert_single_finding(run_validate(path), path, "R4", "line 9, slice 1 `A`.events[1]",
                                   "event `注文` gives an empty id",
                                   "Use at least one letter a to z or digit in the name")


class YamlTagsAndCharactersTest(ValidatorCase):
    def one_line_file(self, text, name="tagged.eventmodel.yml"):
        return self.write(name, text + "\n")

    def test_a_collection_tag_on_the_wrong_kind_of_value_is_a_yaml_finding_not_a_traceback(self):
        for text, tag in (("x: !!map abc", "!!map"), ("x: !!seq ab", "!!seq"),
                          ("x: !!map [a, b]", "!!map"), ("x: !!seq {a: b}", "!!seq")):
            with self.subTest(text):
                path = self.one_line_file(text)

                self.assert_single_finding(run_validate(path), path, "YAML", "line 1",
                                           f"the tag `{tag}` does not fit the value after it", "Remove the tag")

    def test_a_bool_tag_on_a_value_that_is_not_true_or_false_is_a_yaml_finding(self):
        for text, shown in (("x: !!bool maybe", "maybe"), ("x: !!bool yes", "yes"), ("x: !!bool [a]", "a collection")):
            with self.subTest(text):
                path = self.one_line_file(text)

                self.assert_single_finding(
                    run_validate(path), path, "YAML", "line 1", f"`{shown}` is not a boolean",
                    "Write `true` or `false`, or quote the value to keep it as text")

    def test_a_bool_tag_on_true_or_false_still_loads_as_a_boolean(self):
        for text, expected in (("x: !!bool true", True), ("x: !!bool False", False)):
            with self.subTest(text):
                data = model.load(self.one_line_file(text))

                self.assertIs(expected, data["x"])

    def test_a_control_character_is_one_yaml_finding_with_the_line_and_the_escape_fix(self):
        path = self.write("bell.eventmodel.yml", "eventmodel: 1\ntitle: a\x07b\n")

        run = run_validate(path)

        self.assertEqual([f"{path}: line 2: YAML cannot read the character U+0007, special characters are not "
                          "allowed. Remove the character, or write it as an escape inside double quotes. [YAML]"],
                         run.lines)
        self.assertEqual((1, ""), (run.returncode, run.stderr))


class RefusedStoriesTest(ValidatorCase):
    BOARD_B = fixture("step-board-b")

    def stories(self, spec):
        directory = self.tmp / "stories"
        directory.mkdir()
        (directory / "b.story.json").write_text(json.dumps(spec), encoding="utf-8")
        return directory

    def test_a_story_with_a_list_as_its_title_is_refused_by_name(self):
        directory = self.stories(minimal_story(title=["x"]))

        run = run_validate(self.BOARD_B, "--stories", directory)

        with self.subTest("exit status is 1 and stderr is empty"):
            self.assertEqual((1, ""), (run.returncode, run.stderr))
        with self.subTest("the story is refused once, by file and reason, with the fix"):
            refusals = [line for line in run.lines if "b.story.json" in line]
            self.assertEqual([f"{self.BOARD_B}: {directory / 'b.story.json'}: the story's `title` is a list, not text. "
                              f"Fix the story, or move it out of `{directory}`. [R10]"], refusals)
        with self.subTest("the board B, which no title can match, is a second finding"):
            self.assertEqual(2, len(run.lines), run.stdout)
            self.assertIn("no story in", run.lines[1])

    def test_a_story_with_a_list_as_a_sentence_number_is_one_finding_and_no_missing_title_line(self):
        directory = self.stories(minimal_story(n=[1]))

        self.assert_single_finding(run_validate(self.BOARD_B, "--stories", directory), self.BOARD_B, "R10",
                                   str(directory / "b.story.json"),
                                   "the story's sentence number `[1]` is not a whole number from 1",
                                   f"Fix the story, or move it out of `{directory}`")

    def test_a_story_story2egn_refuses_is_one_finding_and_no_missing_title_line(self):
        spec = minimal_story()
        spec["sentences"][0]["from"] = "Q"
        directory = self.stories(spec)

        self.assert_single_finding(run_validate(self.BOARD_B, "--stories", directory), self.BOARD_B, "R10",
                                   str(directory / "b.story.json"),
                                   "story2egn refuses this story, sentence 1: 'from' names undeclared actor 'Q'",
                                   f"Fix the story, or move it out of `{directory}`")

    def test_the_minimal_story_used_here_is_valid(self):
        directory = self.stories(minimal_story(n=2))

        run = run_validate(self.BOARD_B, "--stories", directory)

        self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout)


class FindingStaysOnOneLineTest(ValidatorCase):
    def model_with_read(self, yaml_name):
        return self.write("break.eventmodel.yml", (
            "eventmodel: 1\ntitle: T\nslices:\n  - name: A\n    type: automation\n"
            "    automation: {name: Chaser, schedule: \"0 * * * *\"}\n"
            f"    readmodel: {yaml_name}\n"
            "    command: {name: Ring up}\n"
            "    events:\n      - {name: Rung up, stream: Orders}\n"))

    def test_a_name_holding_a_line_break_keeps_its_finding_on_one_line(self):
        for label, yaml_name, escaped in (("a newline", r'"Un\npaid"', r"Un\npaid"),
                                          ("a line separator", r'"Un\u2028paid"', r"Un\u2028paid")):
            with self.subTest(label):
                path = self.model_with_read(yaml_name)

                run = run_validate(path)

                self.assert_single_finding(
                    run, path, "R5", "line 7, slice 1 `A`.readmodel",
                    f"no readmodel is named `{escaped}`",
                    f"Define the readmodel `{escaped}` in a slice, or fix the spelling")
                with self.subTest(f"{label}: the stdout is the one line and nothing more"):
                    self.assertEqual(1, len(run.stdout.splitlines()), run.stdout)
                    self.assertEqual(1, run.stdout.count("\n"), run.stdout)


class RefusedStoryKeepsItsReasonReadableTest(ValidatorCase):
    def test_a_story2egn_semicolon_becomes_a_comma_so_the_finding_keeps_its_full_stops(self):
        path = fixture("step-order-coffee")
        directory = STORIES / "duplicate-actor"

        run = run_validate(path, "--stories", directory)

        with self.subTest("one R10 finding naming the refused file"):
            self.assertEqual((1, 1), (run.returncode, len(run.lines)), run.stdout)
            self.assertTrue(run.lines[0].startswith(f"{path}: {directory / 'twice.story.json'}: "), run.lines[0])
            self.assertTrue(run.lines[0].endswith("[R10]"), run.lines[0])
        with self.subTest("the reason keeps story2egn's words with a comma where its semicolon was"):
            self.assertIn("story2egn refuses this story, actor 'Barista' is declared twice, "
                          "actors appear once per story", run.lines[0])
        with self.subTest("no semicolon is left in the finding"):
            self.assertNotIn(";", run.lines[0])


# ----------------------------------------------------------------------------- R11, placeholders


class PlaceholderRuleTest(ValidatorCase):
    """R11 reports each string value that is exactly `TODO screen N`, `TODO command N` or `TODO event N`,
    the text from_story.py writes for a name it cannot know. Keys, other text and values of other types
    are left alone, however much they start with TODO."""

    @staticmethod
    def finding(path, line, where, value):
        return (f"{path}: line {line}, {where}: `{value}` is a from_story placeholder. "
                "Replace it with the real name or text. [R11]")

    def test_each_placeholder_value_gets_one_finding_with_its_own_line_and_place(self):
        path = fixture("r11-todo-placeholders")

        run = run_validate(path)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        with self.subTest("one line per value in file order, a screen name, a shows item, a command name, "
                          "two event names and a scenario then item, each with its own number"):
            self.assertEqual([
                self.finding(path, 7, "slices[1].screen.name", "TODO screen 1"),
                self.finding(path, 9, "slices[1].screen.asks[2]", "TODO screen 3"),
                self.finding(path, 11, "slices[1].command.name", "TODO command 1"),
                self.finding(path, 13, "slices[1].events[1].name", "TODO event 1"),
                self.finding(path, 14, "slices[1].events[2].name", "TODO event 12"),
                self.finding(path, 18, "slices[1].scenarios[1].then[1]", "TODO event 12"),
            ], run.lines)
        with self.subTest("the scenario key `TODO command 1` and the data value `TODO` are not findings"):
            self.assertFalse([line for line in run.lines if "when" in line], run.stdout)
        with self.subTest("nothing on stderr"):
            self.assertEqual("", run.stderr)

    def test_a_model_whose_only_findings_are_r11_prints_only_r11_lines(self):
        run = run_validate(fixture("r11-todo-placeholders"))

        self.assertEqual((1, 6), (run.returncode, len(run.lines)))
        self.assertTrue(all(line.endswith(" [R11]") for line in run.lines), run.stdout)

    def test_three_placeholders_in_three_places_give_exactly_three_findings(self):
        path = fixture("r11-three-placeholders")

        run = run_validate(path)

        with self.subTest("exit status is 1 and nothing on stderr"):
            self.assertEqual((1, ""), (run.returncode, run.stderr))
        with self.subTest("a screen name, a command name and an event name, each on its own line"):
            self.assertEqual([
                self.finding(path, 6, "slices[1].screen.name", "TODO screen 1"),
                self.finding(path, 7, "slices[1].command.name", "TODO command 1"),
                self.finding(path, 9, "slices[1].events[1].name", "TODO event 1"),
            ], run.lines)

    def test_text_that_only_looks_like_a_placeholder_gets_no_finding(self):
        path = fixture("r11-todo-lookalikes")

        run = run_validate(path)

        with self.subTest("exit status is 0 and the model is valid"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            self.assertEqual([f"ok: {path}: 1 slices, 3 lanes"], run.lines)
        with self.subTest("it holds todo, Todo list, TOdO, a TODO in the middle, at the end and after a space, "
                          "a bare TODO, TODOS, a colon title, near misses of the placeholder shape "
                          "(a capital S and a trailing newline included), "
                          "TODO actor and TODO menu item, a key named TODO and values of other types"):
            self.assertEqual([], model.check(path)[1])
            text = path.read_text(encoding="utf-8")
            for sample in ("to: todo", "name: Todo list", "Fix TODO later", "Needs TODO", '" TODO after a space"',
                           "TOdO", ", TODO,", "TODOS", '"TODO: refund flow"', '"TODO screen"', '"TODO screen 1a"',
                           '"TODO screens 1"', '"TODO Screen 1"', '"TODO screen 1\\n"', '"TODO command  1"',
                           '"todo event 1"', '"TODO event 1 "',
                           "TODO actor", "TODO menu item", "drink: TODO drink", "size: TODO", "TODO: 1", "{TODO: 2}",
                           "ratio: 0.5", "flag: true", "nothing: null"):
                self.assertIn(sample, text)

    def test_a_title_starting_with_todo_passes_also_as_a_step_board_linked_to_a_story_with_that_title(self):
        path = fixture("r11-todo-title-board")

        run = run_validate(path, "--stories", STORIES / "todo-title")

        with self.subTest("exit status is 0 and the model is valid"):
            self.assertEqual((0, [f"ok: {path}: 1 slices, 3 lanes"], ""), (run.returncode, run.lines, run.stderr))
        with self.subTest("the fixture has the colon title and the step board"):
            text = path.read_text(encoding="utf-8")
            self.assertIn('title: "TODO: refund flow"', text)
            self.assertIn('step: {board: "TODO: refund flow", n: 1}', text)

    def test_a_placeholder_does_not_hide_another_rule_and_another_rule_does_not_hide_it(self):
        path = self.write_model({
            "eventmodel": 1, "title": "Two rules",
            "slices": [{"name": "Ring up", "type": "stateChange", "screen": {"name": "TODO screen 2", "to": "Barista"},
                        "command": {"name": "Ring up order"},
                        "events": [{"name": "Order rung up", "stream": "Orders"}]},
                       {"name": "Chase", "type": "automation",
                        "automation": {"name": "Chaser", "schedule": "0 * * * *"},
                        "readmodel": "Nothing here", "command": "Ring up order", "events": ["Order rung up"]}]})

        run = run_validate(path)

        self.assertEqual((1, 2, {"R5", "R11"}),
                         (run.returncode, len(run.lines), {line.rsplit("[", 1)[1][:-1] for line in run.lines}),
                         run.stdout)


class DeeplyNestedStoryTest(ValidatorCase):
    """A story file nested deeper than the interpreter recurses is a finding for the story, not a traceback."""

    LEVELS = 1_000_000

    def test_a_story_nested_a_million_levels_deep_is_an_r10_finding_and_no_traceback(self):
        directory = self.tmp / "stories"
        directory.mkdir()
        story = directory / "deep.story.json"
        story.write_text('{"title":' + "[" * self.LEVELS + "]" * self.LEVELS + "}", encoding="utf-8")
        path = self.write_model({
            "eventmodel": 1, "title": "Deep",
            "slices": [{"name": "Ring up", "type": "stateChange", "step": {"board": "Deep", "n": 1},
                        "screen": {"name": "Till", "to": "Barista"}, "command": {"name": "Ring up order"},
                        "events": [{"name": "Order rung up", "stream": "Orders"}]}]})

        run = run_validate(path, "--stories", directory)

        with self.subTest("exit status is 1"):
            self.assertEqual(1, run.returncode, run.stdout + run.stderr)
        with self.subTest("no traceback on stderr"):
            self.assertNotIn("Traceback", run.stderr)
            self.assertEqual("", run.stderr)
        with self.subTest("an R10 finding names the story"):
            refusals = [line for line in run.lines if str(story) in line]
            self.assertEqual(1, len(refusals), run.stdout)
            self.assertTrue(refusals[0].startswith(f"{path}: {story}: "), refusals[0])
            self.assertTrue(refusals[0].endswith("[R10]"), refusals[0])
        with self.subTest("every finding is an R10"):
            self.assertTrue(all(line.endswith("[R10]") for line in run.lines), run.stdout)

    def test_a_story_whose_parse_hits_the_recursion_limit_is_an_r10_finding_and_no_traceback(self):
        directory = self.tmp / "stories"
        directory.mkdir()
        story = directory / "deep.story.json"
        story.write_text('{"title": "Too deep to parse"}', encoding="utf-8")
        path = self.write_model({
            "eventmodel": 1, "title": "Deep",
            "slices": [{"name": "Ring up", "type": "stateChange", "step": {"board": "Deep", "n": 1},
                        "screen": {"name": "Till", "to": "Barista"}, "command": {"name": "Ring up order"},
                        "events": [{"name": "Order rung up", "stream": "Orders"}]}]})
        real_loads = json.loads

        def loads(text, *args, **kwargs):
            if "Too deep to parse" in text:
                raise RecursionError("maximum recursion depth exceeded")
            return real_loads(text, *args, **kwargs)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(model.json, "loads", side_effect=loads):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                returncode = validate.main([str(path), "--stories", str(directory)])
        lines = out.getvalue().splitlines()

        with self.subTest("exit status is 1"):
            self.assertEqual(1, returncode, out.getvalue() + err.getvalue())
        with self.subTest("nothing on stderr"):
            self.assertEqual("", err.getvalue())
        with self.subTest("an R10 finding names the story"):
            refusals = [line for line in lines if str(story) in line]
            self.assertEqual(1, len(refusals), out.getvalue())
            self.assertTrue(refusals[0].startswith(f"{path}: {story}: "), refusals[0])
            self.assertTrue(refusals[0].endswith("[R10]"), refusals[0])
        with self.subTest("every finding is an R10"):
            self.assertTrue(all(line.endswith("[R10]") for line in lines), out.getvalue())


class FlowsOfTest(unittest.TestCase):
    """flows_of reads raw, unvalidated YAML, ahead of a grammar that still refuses `flows` under R1."""

    A, B, C = [{"name": "a"}], [{"name": "b"}, {"name": "c"}], [{"name": "d"}]

    def test_a_slices_model_is_one_flow_named_after_its_title(self):
        self.assertEqual([model.Flow("Order coffee", "order-coffee", self.A)],
                         model.flows_of({"title": "Order coffee", "slices": self.A}))

    def test_a_slices_model_whose_title_is_not_text_is_one_flow_without_name_or_id(self):
        for title in (None, 7, ["x"]):
            with self.subTest(title=title):
                self.assertEqual([model.Flow(None, None, self.A)], model.flows_of({"title": title, "slices": self.A}))
        self.assertEqual([model.Flow(None, None, self.A)], model.flows_of({"slices": self.A}))

    def test_a_flows_model_is_one_flow_per_entry_in_file_order(self):
        data = {"flows": [{"name": "Happy path", "slices": self.A}, {"name": "Card declined", "slices": self.B}]}
        self.assertEqual([model.Flow("Happy path", "happy-path", self.A), model.Flow("Card declined", "card-declined", self.B)],
                         model.flows_of(data))

    def test_a_flow_name_that_is_not_text_gives_no_name_or_id_and_keeps_the_flow(self):
        data = {"flows": [{"name": 7, "slices": self.A}, {"slices": self.B}, {"name": "Ok", "slices": self.C}]}
        self.assertEqual([model.Flow(None, None, self.A), model.Flow(None, None, self.B), model.Flow("Ok", "ok", self.C)], model.flows_of(data))

    def test_an_empty_slices_list_and_an_empty_flows_list_are_read_as_they_are(self):
        self.assertEqual([model.Flow("T", "t", [])], model.flows_of({"title": "T", "slices": []}))
        self.assertIsNone(model.flows_of({"flows": []}))

    def test_slices_wins_when_both_keys_are_there(self):
        data = {"title": "T", "slices": self.A, "flows": [{"name": "F", "slices": self.B}]}
        self.assertEqual([model.Flow("T", "t", self.A)], model.flows_of(data))

    def test_slices_that_is_not_a_list_is_none_even_when_flows_is_fine(self):
        for slices in (None, "x", {"a": 1}, 3):
            with self.subTest(slices=slices):
                self.assertIsNone(model.flows_of({"title": "T", "slices": slices}))
                self.assertIsNone(model.flows_of({"slices": slices, "flows": [{"name": "F", "slices": self.A}]}))

    def test_none_for_what_is_not_a_mapping(self):
        for data in (None, [], [{"slices": []}], "slices", 3):
            with self.subTest(data=data):
                self.assertIsNone(model.flows_of(data))

    def test_none_for_neither_key(self):
        self.assertIsNone(model.flows_of({}))
        self.assertIsNone(model.flows_of({"title": "T"}))

    def test_none_for_a_flows_that_is_not_a_list(self):
        for flows in (None, "x", {"name": "F", "slices": self.A}):
            with self.subTest(flows=flows):
                self.assertIsNone(model.flows_of({"flows": flows}))

    def test_none_when_one_flows_entry_is_not_a_mapping(self):
        good = {"name": "F", "slices": self.A}
        for bad in ("text", None, [good], 4):
            with self.subTest(bad=bad):
                self.assertIsNone(model.flows_of({"flows": [good, bad]}))

    def test_none_when_one_flows_entry_has_no_slices_list(self):
        good = {"name": "F", "slices": self.A}
        for bad in ({"name": "G"}, {"name": "G", "slices": None}, {"name": "G", "slices": {"a": 1}},
                    {"name": "G", "slices": "x"}):
            with self.subTest(bad=bad):
                self.assertIsNone(model.flows_of({"flows": [good, bad]}))


class ModelFlowsTest(unittest.TestCase):
    def test_a_slices_model_has_one_flow_named_after_its_title_holding_the_slice_list(self):
        slices = [{"name": "x"}, {"name": "y"}]
        m = model.Model({"title": "Order coffee", "slices": slices})
        self.assertEqual([model.Flow("Order coffee", "order-coffee", slices)], m.flows())
        self.assertEqual(slices, m.slices)

    def test_slices_is_every_slice_of_every_flow_in_file_order(self):
        x, y, z = {"name": "x"}, {"name": "y"}, {"name": "z"}
        m = model.Model({"title": "T", "flows": [{"name": "A b", "slices": [x, y]}, {"name": "C", "slices": [z]}]})
        self.assertEqual([("A b", "a-b", [x, y]), ("C", "c", [z])], [(f.name, f.id, f.slices) for f in m.flows()])
        self.assertEqual([x, y, z], m.slices)

    def test_a_flow_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            model.Flow("n", "n", []).name = "x"


class WroteLinesTest(unittest.TestCase):
    """wrote_paths reads render.py's `wrote:` lines, which are untrusted, against the directory the caller passed as -o's parent."""

    def setUp(self):
        self.scratch = tempfile.mkdtemp(prefix="wrote-")
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)

    def touch(self, *names):
        for name in names:
            Path(self.scratch, name).write_text("<svg/>")
        return [os.path.join(self.scratch, name) for name in names]

    def lines(self, *pairs):
        out = []
        for model_path, scenarios_path in pairs:
            out += [f"wrote: {model_path}: 3 slices, 4 lanes", f"wrote: {scenarios_path}: 2 scenarios"]
        return "\n".join(out) + "\n"

    def test_reads_one_pair_per_flow_in_order(self):
        m1, s1, m2, s2 = self.touch("m1.svg", "s1.svg", "m2.svg", "s2.svg")
        self.assertEqual([(m1, s1), (m2, s2)], model.wrote_paths(self.lines((m1, s1), (m2, s2)), self.scratch, 2))

    def test_takes_a_relative_path_against_the_scratch_directory(self):
        m1, s1 = self.touch("m1.svg", "s1.svg")
        self.assertEqual([(m1, s1)], model.wrote_paths(self.lines(("m1.svg", "s1.svg")), self.scratch, 1))

    def test_a_flow_count_of_none_accepts_any_number_of_pairs(self):
        names = self.touch("a.svg", "b.svg", "c.svg", "d.svg")
        self.assertEqual(2, len(model.wrote_paths(self.lines(names[:2], names[2:]), self.scratch, None)))

    def test_refuses_a_pair_count_that_is_not_the_flow_count(self):
        m1, s1, m2, s2 = self.touch("m1.svg", "s1.svg", "m2.svg", "s2.svg")
        for flows, pairs in ((2, [(m1, s1)]), (1, [(m1, s1), (m2, s2)])):
            with self.subTest(flows=flows, pairs=len(pairs)):
                got = model.wrote_paths(self.lines(*pairs), self.scratch, flows)
                self.assertEqual("render.py's wrote lines are not one model and one scenario picture per flow", got)

    def test_the_most_cap_refuses_more_pairs_than_it_allows_and_only_then(self):
        names = self.touch("a.svg", "b.svg", "c.svg", "d.svg", "e.svg", "f.svg")
        three = self.lines(names[:2], names[2:4], names[4:])
        with self.subTest("at the cap"):
            self.assertEqual(3, len(model.wrote_paths(three, self.scratch, None, 3)))
        with self.subTest("one over the cap"):
            self.assertIsInstance(model.wrote_paths(three, self.scratch, None, 2), str)
        with self.subTest("no cap given"):
            self.assertEqual(3, len(model.wrote_paths(three, self.scratch, None)))
        with self.subTest("the cap refuses even when the flow count agrees"):
            self.assertIsInstance(model.wrote_paths(three, self.scratch, 3, 2), str)

    def test_refuses_lines_that_are_not_alternating_model_and_scenario_lines(self):
        m1, s1 = self.touch("m1.svg", "s1.svg")
        swapped = f"wrote: {s1}: 2 scenarios\nwrote: {m1}: 3 slices, 4 lanes\n"
        for label, text in (("no output", ""), ("blank output", "\n\n"), ("an odd line count", f"wrote: {m1}: 3 slices, 4 lanes\n"),
                            ("scenario line first", swapped), ("no wrote prefix", f"{m1}: 3 slices, 4 lanes\nwrote: {s1}: 2 scenarios\n"),
                            ("no count", f"wrote: {m1}: 3 slices, 4 lanes\nwrote: {s1}\n")):
            with self.subTest(label):
                self.assertEqual("render.py's wrote lines are not one model and one scenario picture per flow",
                                 model.wrote_paths(text, self.scratch, 1))

    def test_refuses_a_path_outside_the_scratch_directory(self):
        m1, s1 = self.touch("m1.svg", "s1.svg")
        elsewhere = tempfile.mkdtemp(prefix="elsewhere-")
        self.addCleanup(shutil.rmtree, elsewhere, ignore_errors=True)
        outside = os.path.join(elsewhere, "m.svg")
        Path(outside).write_text("<svg/>")
        Path(self.scratch, "sub").mkdir()
        Path(self.scratch, "sub", "m.svg").write_text("<svg/>")
        for label, path in (("another directory", outside), ("a subdirectory", "sub/m.svg"),
                            ("a climb out with ..", self.scratch + "/../m1.svg")):
            with self.subTest(label):
                self.assertEqual("render.py named a picture outside its scratch directory",
                                 model.wrote_paths(self.lines((path, s1)), self.scratch, 1))

    def test_refuses_a_symlink_a_missing_file_and_a_directory(self):
        m1, s1 = self.touch("m1.svg", "s1.svg")
        os.symlink(m1, os.path.join(self.scratch, "link.svg"))
        os.mkdir(os.path.join(self.scratch, "dir.svg"))
        for label, name in (("a symlink", "link.svg"), ("a missing file", "gone.svg"), ("a directory", "dir.svg")):
            with self.subTest(label):
                self.assertEqual("render.py named a picture that is not a regular file",
                                 model.wrote_paths(self.lines((name, s1)), self.scratch, 1))

    def test_refuses_a_picture_named_twice(self):
        m1, = self.touch("m1.svg")
        self.assertEqual("render.py named one picture twice", model.wrote_paths(self.lines((m1, m1)), self.scratch, 1))


class FlowsGrammarTest(ValidatorCase):
    """The format accepts `flows`, one picture each, and holds its rules across the file or within a flow."""

    @staticmethod
    def flows_model(*flows, **extra):
        data = {key: value for key, value in base_model().items() if key != "slices"}
        data["flows"] = list(flows)
        return {**data, **extra}

    @staticmethod
    def flow(name, slices, **extra):
        return {"name": name, "slices": slices, **extra}

    def found(self, data):
        return [(f.rule, f.where.split(", ", 1)[-1] if f.where.startswith("line ") else f.where, f.problem, f.fix)
                for f in self.check(data)]

    def split_base(self):
        ring, due, receipt = base_model()["slices"]
        return ring, due, receipt

    def test_a_model_with_two_flows_is_valid_and_its_ok_line_counts_every_flow(self):
        path = fixture("flows-two")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 7 slices, 6 lanes"]), (run.returncode, run.lines))

    def test_r1_both_slices_and_flows_at_the_top_level_is_refused(self):
        ring, due, receipt = self.split_base()
        data = {**base_model(), "flows": [self.flow("Pay", [ring])]}

        self.assertEqual([("R1", "flows", "the top level has both `slices` and `flows`",
                           "Keep `slices` for a model of one flow, or move those slices into a flow under `flows`")],
                         self.found(data))

    def test_r1_neither_slices_nor_flows_is_refused(self):
        data = {key: value for key, value in base_model().items() if key != "slices"}

        self.assertEqual([("R1", "top level", "no `slices` or `flows` at the top level",
                           "Add `slices`, or `flows` for a model of more than one flow")], self.found(data))

    def test_r1_an_empty_flows_list_is_refused(self):
        self.assertEqual([("R1", "flows", "`flows` is an empty list",
                           "List at least one flow under `flows`, each with `name` and `slices`")],
                         self.found(self.flows_model()))

    def test_r1_flows_that_is_not_a_list_is_refused_with_what_it_is(self):
        findings = self.found(self.flows_model() | {"flows": "Pay"})

        self.assertEqual([("R1", "flows", "`flows` is text",
                           "List at least one flow under `flows`, each with `name` and `slices`")], findings)

    def test_r1_a_flow_that_is_not_a_mapping_is_refused_by_its_position(self):
        ring, _, _ = self.split_base()

        findings = self.found(self.flows_model(self.flow("Pay", [ring]), "Refund"))

        self.assertEqual([("R1", "flow 2", "flow 2 is text, not a mapping",
                           "Write each flow as a mapping with `name` and `slices`")], findings)

    def test_r1_a_flow_without_a_name_or_without_slices_is_refused(self):
        ring, _, _ = self.split_base()

        findings = self.found(self.flows_model({"slices": [ring]}, {"name": "Refund"}))

        with self.subTest("each names what it lacks and where"):
            self.assertEqual(["flow 1", "flow 2"], [where for _, where, _, _ in findings])
            self.assertEqual(["R1", "R1"], [rule for rule, _, _, _ in findings])
        with self.subTest("the problems say which key"):
            self.assertIn("`name`", findings[0][2])
            self.assertIn("`slices`", findings[1][2])

    def test_r1_empty_or_non_list_slices_in_a_flow_are_refused_with_the_flow_label(self):
        for label, slices, problem in (("empty", [], "`slices` of flow 1 is an empty list"),
                                       ("text", "Ring up", "`slices` of flow 1 is text"),
                                       ("a mapping", {"name": "Ring up"}, "`slices` of flow 1 is a mapping")):
            with self.subTest(label):
                findings = self.found(self.flows_model(self.flow("Pay", slices)))

                self.assertEqual([("R1", "flow 1.slices", problem,
                                   "List at least one slice under the flow's `slices`")], findings)

    def test_r1_a_stray_key_in_a_flow_is_refused_with_the_keys_a_flow_takes(self):
        ring, _, _ = self.split_base()

        findings = self.found(self.flows_model(self.flow("Pay", [ring], colour="red")))

        self.assertEqual([("R1", "flow 1.colour", "`colour` is not a key in a flow",
                           "Use only `name`, `slices`, `description`")], findings)

    def test_r3_a_flow_description_that_is_not_text_is_refused(self):
        ring, _, _ = self.split_base()

        findings = self.found(self.flows_model(self.flow("Pay", [ring], description=5)))

        self.assertEqual([("R3", "flow 1.description", "flow description is a number, not text", "Quote it")],
                         findings)

    def test_r4_two_flows_with_one_id_are_refused_at_the_second(self):
        ring, due, _ = self.split_base()

        findings = self.found(self.flows_model(self.flow("Pay", [ring]), self.flow("pay", [due])))

        self.assertEqual([("R4", "flow 2", "`Pay` and `pay` give one flow id",
                           "Rename one of them so each flow has its own id")], findings)

    def test_r4_a_flow_id_a_picture_file_name_keeps_is_refused(self):
        ring, _, _ = self.split_base()
        for name, key in (("scenarios", "scenarios"), ("Board", "board"), ("egn", "egn"),
                          ("Order scenarios", "order-scenarios"), ("Refund-Scenarios", "refund-scenarios")):
            with self.subTest(name):
                findings = self.found(self.flows_model(self.flow(name, [ring])))

                self.assertEqual([("R4", "flow 1",
                                   f"the flow `{name}` gives the id `{key}`, which a picture's file name keeps",
                                   "Rename the flow, since `scenarios`, an id ending in `-scenarios`, `board` and "
                                   "`egn` name the scenario grids and the story boards")], findings)

    def test_r4_ids_that_merely_contain_a_reserved_word_are_accepted(self):
        ring, _, _ = self.split_base()
        for name in ("Scenarios of the day", "Boarding", "Egnyte"):
            with self.subTest(name):
                self.assertEqual([], self.check(self.flows_model(self.flow(name, [ring]))))

    def test_r12_a_flow_named_like_a_code_identifier_is_refused(self):
        ring, _, _ = self.split_base()
        for name in ("OrderService", "order_service"):
            with self.subTest(name):
                findings = self.found(self.flows_model(self.flow(name, [ring])))

                self.assertEqual([("R12", "flow 1", f"`{name}` reads as a code identifier",
                                   "Write it in business words, and name the component in components.yml in a change folder")], findings)

    def test_r7_a_read_of_something_defined_in_a_later_flow_is_fine(self):
        path = fixture("r7-read-across-flows")

        run = run_validate(path)

        self.assertEqual((0, [f"ok: {path}: 2 slices, 4 lanes"]), (run.returncode, run.lines))

    def test_r7_a_read_of_something_defined_later_in_the_same_flow_is_refused_with_the_flow_label(self):
        path = fixture("r7-read-before-defined-in-flow")

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            "line 9, flow 1 slice 1 `Pay a due order`.readmodel",
            "`Unpaid orders` is defined later, in flow 1 slice 2 `Amount due on the terminal`",
            "A model reads left to right in time, so move that slice before this slice")

    def test_r5_a_flow_may_name_an_element_another_flow_defines(self):
        ring, due, _ = self.split_base()
        pay = {"name": "Pay", "type": "automation", "automation": {"name": "Payer", "schedule": "0 * * * *"},
               "readmodel": "Unpaid orders", "command": {"name": "Pay order"},
               "events": [{"name": "Order paid", "stream": "Payments"}]}

        data = self.flows_model(self.flow("Ring up", [ring, due]), self.flow("Pay", [pay]))

        self.assertEqual([], self.check(data))

    def test_r5_a_name_no_flow_defines_is_refused_whichever_flow_names_it(self):
        _, due, _ = self.split_base()

        findings = self.found(self.flows_model(self.flow("Show", [due])))

        self.assertEqual(
            [("R5", "flow 1 slice 1 `Amount due`.readmodel.on[1]", "no event is named `Order rung up`",
              "Define the event `Order rung up` in a slice, or fix the spelling")], findings)

    def test_r5_an_element_defined_in_two_flows_is_refused_naming_the_first_flow(self):
        ring, _, _ = self.split_base()
        again = {**second_slice(name="Ring up again"), "screen": ring["screen"]}

        findings = self.found(self.flows_model(self.flow("One", [ring]), self.flow("Two", [again])))

        self.assertEqual(
            [("R5", "flow 2 slice 1 `Ring up again`.screen",
              "the screen `Till` is defined twice, here and in flow 1 slice 1 `Ring up`",
              "Define it once and refer to it by name in other slices")], findings)

    def test_r4_two_slices_with_one_name_in_different_flows_are_refused(self):
        ring, _, _ = self.split_base()
        same = second_slice(name="Ring up")

        findings = self.found(self.flows_model(self.flow("One", [ring]), self.flow("Two", [same])))

        self.assertEqual([("R4", "flow 2 slice 1 `Ring up`", "two slices are named `Ring up`",
                           "Give each slice its own name")], findings)

    def test_the_slices_form_keeps_its_slice_labels_without_a_flow(self):
        data = put(base_model(), ["slices", 1, "type"], "nonsense")

        wheres = [where for _, where, _, _ in self.found(data)]

        self.assertTrue(wheres and all(where.startswith("slice 2 ") for where in wheres), wheres)


# ----------------------------------------------------------------------------- R10, the workshop's steps file


PARKING_MODEL = FIXTURES / "workshop" / "book-a-parking-space.eventmodel.yml"
PARKING_STEPS = FIXTURES / "workshop" / "book-a-parking-space.steps.json"


def take_orders_story(*extra, title="Take orders", key="take-orders"):
    """One entry of a steps file with three sentences."""
    return {"title": title, "key": key, "sentences": [
        {"n": 1, "text": "Barista rings up Order in Till"},
        {"n": 2, "text": "Customer pays Order at Card terminal"},
        {"n": 3, "text": "Till prints Receipt for Customer"}, *extra]}


def with_steps(data, *numbers, board="Take orders"):
    """The model with a step on each slice, the first slice naming sentence numbers[0] and so on."""
    for sl, n in zip(data["slices"], numbers):
        sl["step"] = {"board": board, "n": n}
    return data


class StepsFileTest(ValidatorCase):
    """`validate.py --steps FILE` reads R10's titles, sentence numbers and texts from the workshop's JSON list."""

    def steps_file(self, entries=None, name="steps.json"):
        return self.write(name, json.dumps([take_orders_story()] if entries is None else entries))

    def lonely_model(self, *numbers):
        """The model in a folder with no story file, so only the steps file can be where the stories are."""
        folder = self.tmp / "lonely"
        folder.mkdir(exist_ok=True)
        return self.write_model(with_steps(base_model(), *numbers), "lonely/model.eventmodel.yml")

    def test_a_model_whose_every_slice_names_a_sentence_of_the_steps_file_validates(self):
        path = self.lonely_model(1, 2, 3)

        run = run_validate(path, "--steps", self.steps_file())

        self.assertEqual((0, [f"ok: {path}: 3 slices, 6 lanes"], ""), (run.returncode, run.lines, run.stderr))

    def test_no_story2egn_and_no_domain_storytelling_checkout_is_needed(self):
        path = self.lonely_model(1, 2, 3)

        run = run_validate(path, "--steps", self.steps_file(), script=lone_validate(self.tmp))

        self.assertEqual((0, ""), (run.returncode, run.stderr))

    def test_the_parking_story_validates_with_its_steps_file(self):
        run = run_validate(PARKING_MODEL, "--steps", PARKING_STEPS)

        self.assertEqual((0, [f"ok: {PARKING_MODEL}: 4 slices, 5 lanes"], ""), (run.returncode, run.lines, run.stderr))

    def test_a_step_naming_a_title_missing_from_the_steps_file_lists_the_titles_there(self):
        steps = self.steps_file([take_orders_story(), take_orders_story(title="Pay later", key="pay-later")])
        path = self.write_model(with_steps(base_model(), 1, 2, 3, board="The story nobody wrote"))

        run = run_validate(path, "--steps", steps)

        self.assertEqual(1, run.returncode)
        self.assertEqual(3, len(run.lines), run.stdout)
        for line in run.lines:
            self.assertTrue(line.startswith(f"{path}: "), line)
            self.assertIn(f"no story in the steps file `{steps}` is titled `The story nobody wrote`", line)
            self.assertIn("Name one of the titles there (`Pay later`, `Take orders`), or export the steps again "
                          "from the workshop tool", line)
            self.assertTrue(line.endswith("[R10]"), line)

    def test_a_step_number_the_story_lacks_names_the_steps_file_and_lists_the_numbers_that_exist(self):
        steps = self.steps_file()
        data = with_steps(base_model(), 1, 2, 9)
        path = self.write_model(data)

        self.assert_single_finding(
            run_validate(path, "--steps", steps), path, "R10", "slice 3 `Print the receipt`",
            f"the story `Take orders` in the steps file `{steps}` has no sentence 9",
            "Use one of its sentence numbers, 1, 2, 3")

    def test_two_stories_with_one_title_are_a_finding_when_a_slice_names_that_title(self):
        steps = self.steps_file([take_orders_story(key="take-orders-a"), take_orders_story(key="take-orders-b")])
        path = self.write_model(with_steps(base_model(), 1, 2, 3))

        run = run_validate(path, "--steps", steps)

        self.assertEqual(1, run.returncode, run.stdout)
        self.assertEqual(3, len(run.lines), run.stdout)
        for line in run.lines:
            self.assertIn(f"2 stories in the steps file `{steps}` share the title `Take orders`, "
                          "`take-orders-a` and `take-orders-b`", line)
            self.assertIn("Give each story its own title in the workshop", line)
            self.assertTrue(line.endswith("[R10]"), line)

    def test_two_stories_with_one_title_are_no_finding_when_no_slice_names_that_title(self):
        steps = self.steps_file([take_orders_story(title="Pay later", key="pay-later-a"),
                                 take_orders_story(title="Pay later", key="pay-later-b"), take_orders_story()])
        path = self.write_model(with_steps(base_model(), 1, 2, 3))

        run = run_validate(path, "--steps", steps)

        self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout)

    def test_a_slice_without_a_step_is_an_r10_finding_that_names_the_slice(self):
        steps = self.steps_file()
        data = with_steps(base_model(), 1, 2)
        path = self.write_model(data)

        run = run_validate(path, "--steps", steps)

        with self.subTest("exit status is 1 with one finding"):
            self.assertEqual(1, run.returncode)
            self.assertEqual(1, len(run.lines), run.stdout)
        with self.subTest("it names the slice, the rule and the missing key"):
            self.assertIn("slice 3 `Print the receipt`", run.lines[0])
            self.assertIn("has no `step`", run.lines[0])
            self.assertTrue(run.lines[0].endswith("[R10]"), run.lines[0])
        with self.subTest("the fix says never to take a step out"):
            self.assertIn("Add `step: {board: <story title>, n: <sentence number>}`", run.lines[0])

    def test_a_model_with_no_step_at_all_is_valid_without_the_flag_and_refused_with_it_once_per_slice(self):
        path = self.write_model(base_model())

        plain = run_validate(path)
        run = run_validate(path, "--steps", self.steps_file())

        with self.subTest("without the flag"):
            self.assertEqual((0, ""), (plain.returncode, plain.stderr))
        with self.subTest("with the flag"):
            self.assertEqual(1, run.returncode)
            self.assertEqual(3, len(run.lines), run.stdout)
            for line, name in zip(run.lines, ("Ring up", "Amount due", "Print the receipt")):
                self.assertIn(f"`{name}`", line)
                self.assertIn("has no `step`", line)
                self.assertTrue(line.endswith("[R10]"), line)

    def test_steps_together_with_stories_is_a_bad_command_line(self):
        path = self.lonely_model(1, 2, 3)

        run = run_validate(path, "--steps", self.steps_file(), "--stories", STORIES / "coffee")

        self.assertEqual((1, ""), (run.returncode, run.stdout))
        self.assertIn("--steps", run.stderr)
        self.assertIn("--stories", run.stderr)

    def test_an_empty_steps_path_is_an_unreadable_file_and_not_no_steps_flag(self):
        run = run_validate(PARKING_MODEL, "--steps", "")

        self.assertEqual((2, ""), (run.returncode, run.stdout))
        self.assertIn("cannot read", run.stderr)

    def test_an_empty_steps_path_together_with_stories_is_still_a_bad_command_line(self):
        run = run_validate(PARKING_MODEL, "--steps", "", "--stories", STORIES / "coffee")

        self.assertEqual((1, ""), (run.returncode, run.stdout))
        self.assertIn("--steps", run.stderr)
        self.assertIn("--stories", run.stderr)

    def test_a_steps_file_that_is_not_the_documented_shape_exits_2_naming_the_file(self):
        sentence = lambda n, text: [{"title": "T", "key": "t", "sentences": [{"n": n, "text": text}]}]
        bad = {"not JSON": "{",
               "not a list": json.dumps({"title": "T"}),
               "an entry that is no mapping": json.dumps(["T"]),
               "an entry without key": json.dumps([{"title": "T", "sentences": []}]),
               "an entry without title": json.dumps([{"key": "t", "sentences": []}]),
               "an entry without sentences": json.dumps([{"title": "T", "key": "t"}]),
               "a sentence with n of 0": json.dumps(sentence(0, "x")),
               "a sentence with n a bool": json.dumps(sentence(True, "x")),
               "a sentence with n a float": json.dumps(sentence(1.5, "x")),
               "a sentence with text not a string": json.dumps(sentence(1, 7))}
        path = self.lonely_model(1, 2, 3)
        for label, text in bad.items():
            with self.subTest(label):
                steps = self.write("bad.json", text)

                run = run_validate(path, "--steps", steps)

                self.assertEqual((2, ""), (run.returncode, run.stdout))
                self.assertIn(f"{steps}: cannot read", run.stderr)
                self.assertNotIn("Traceback", run.stderr)

    def test_a_steps_file_that_does_not_exist_exits_2_naming_the_file(self):
        steps = self.tmp / "missing.json"

        run = run_validate(self.lonely_model(1, 2, 3), "--steps", steps)

        self.assertEqual((2, ""), (run.returncode, run.stdout))
        self.assertIn(f"{steps}: cannot read", run.stderr)

    def test_an_empty_list_of_stories_is_readable_and_every_step_is_then_an_unknown_title(self):
        path = self.lonely_model(1, 2, 3)
        steps = self.steps_file([])

        run = run_validate(path, "--steps", steps)

        self.assertEqual(1, run.returncode)
        self.assertIn(f"no story in the steps file `{steps}` is titled `Take orders`", run.lines[0])
        self.assertIn("Name one of the titles there (none)", run.lines[0])


def view(name, screen="Pay"):
    return {"name": name, "type": "stateView", "screen": screen}


def change(name, screen="Pay"):
    return {"name": name, "type": "stateChange", "screen": screen}


def names_of(pairs):
    """Each (slice, partner) as (name, partner name or None)."""
    return [(a["name"], b["name"] if b else None) for a, b in pairs]


class ScreenNameTest(unittest.TestCase):
    def test_a_screen_names_itself_as_text_or_as_a_mapping_with_a_name(self):
        self.assertEqual("Pay", model.screen_name({"screen": "Pay"}))
        self.assertEqual("Pay", model.screen_name({"screen": {"name": "Pay", "to": "Customer"}}))

    def test_a_slice_without_a_usable_screen_name_has_none(self):
        for label, raw in (("no screen", {}), ("blank text", {"screen": "  "}), ("empty text", {"screen": ""}),
                           ("a number", {"screen": 3}), ("a list", {"screen": ["Pay"]}),
                           ("a mapping without a name", {"screen": {"to": "Customer"}}),
                           ("a mapping with a blank name", {"screen": {"name": " "}}),
                           ("a mapping with a number as name", {"screen": {"name": 3}}),
                           ("not a mapping", "Pay"), ("nothing", None)):
            with self.subTest(label):
                self.assertIsNone(model.screen_name(raw))


class PairsTest(unittest.TestCase):
    """A stateView and the stateChange right after it on the same screen share one column."""

    def test_a_view_and_the_state_change_after_it_on_the_same_screen_pair_and_the_change_has_no_entry_of_its_own(self):
        self.assertEqual([("Show", "Pay")], names_of(model.pairs([view("Show"), change("Pay")])))

    def test_the_pair_holds_the_slices_themselves(self):
        show, pay = view("Show"), change("Pay")
        (first, second), = model.pairs([show, pay])
        self.assertIs(show, first)
        self.assertIs(pay, second)

    def test_a_screen_given_as_text_in_one_slice_and_as_a_mapping_in_the_other_is_the_same_screen(self):
        slices = [view("Show", {"name": "Pay", "to": "Customer"}), change("Pay", "Pay")]
        self.assertEqual([("Show", "Pay")], names_of(model.pairs(slices)))

    def test_a_state_change_on_another_screen_does_not_pair(self):
        self.assertEqual([("Show", None), ("Pay", None)], names_of(model.pairs([view("Show"), change("Pay", "Other")])))

    def test_of_two_state_changes_after_a_view_only_the_first_pairs(self):
        slices = [view("Show"), change("Pay"), change("Pay again")]
        self.assertEqual([("Show", "Pay"), ("Pay again", None)], names_of(model.pairs(slices)))

    def test_a_state_change_after_a_state_change_on_the_same_screen_does_not_pair(self):
        self.assertEqual([("Pay", None), ("Pay again", None)], names_of(model.pairs([change("Pay"), change("Pay again")])))

    def test_a_view_after_a_view_does_not_pair(self):
        self.assertEqual([("Show", None), ("Show again", None)], names_of(model.pairs([view("Show"), view("Show again")])))

    def test_a_view_after_a_state_change_does_not_pair(self):
        self.assertEqual([("Pay", None), ("Show", None)], names_of(model.pairs([change("Pay"), view("Show")])))

    def test_an_automation_after_a_view_does_not_pair(self):
        automation = {"name": "Retry", "type": "automation", "screen": "Pay"}
        self.assertEqual([("Show", None), ("Retry", None)], names_of(model.pairs([view("Show"), automation])))

    def test_a_view_at_the_end_has_no_partner(self):
        self.assertEqual([("Show", None)], names_of(model.pairs([view("Show")])))
        self.assertEqual([("Show", "Pay"), ("Show 2", None)],
                         names_of(model.pairs([view("Show"), change("Pay"), view("Show 2")])))

    def test_no_slices_give_no_pairs(self):
        self.assertEqual([], model.pairs([]))

    def test_slices_without_a_screen_name_do_not_pair_even_when_both_lack_one(self):
        for label, screen in (("missing", None), ("blank", " "), ("a number", 3)):
            with self.subTest(label):
                a, b = view("Show", screen), change("Pay", screen)
                if screen is None:
                    del a["screen"], b["screen"]
                self.assertEqual([("Show", None), ("Pay", None)], names_of(model.pairs([a, b])))

    def test_a_row_that_is_not_a_mapping_does_not_pair_and_is_handed_back_as_it_is(self):
        out = model.pairs([view("Show"), "text", change("Pay"), None])
        self.assertEqual([("Show", None), ("text", None), ("Pay", None), (None, None)],
                         [(a["name"] if isinstance(a, dict) else a, b) for a, b in out])

    def test_pairing_goes_on_after_a_pair(self):
        slices = [view("Show"), change("Pay"), view("Show 2", "Other"), change("Pay 2", "Other"), change("Last", "Other")]
        self.assertEqual([("Show", "Pay"), ("Show 2", "Pay 2"), ("Last", None)], names_of(model.pairs(slices)))


class ReadModelEventsFlowForwardTest(ValidatorCase):
    """R7 on a readmodel's `on`: an event a flow records must come at or before the last slice of that flow that
    shows the readmodel, since time runs left to right."""

    RING = {"name": "Ring up", "type": "stateChange", "screen": {"name": "Till", "to": "Barista"},
            "command": {"name": "Ring up order"}, "events": [{"name": "Order rung up", "stream": "Orders"}]}
    PAY = {"name": "Pay", "type": "stateChange", "screen": {"name": "Pay screen", "to": "Customer"},
           "command": {"name": "Pay order"}, "events": [{"name": "Order paid", "stream": "Payments"}]}
    SETTLE = {"name": "Settle", "type": "stateChange", "screen": {"name": "Settle screen", "to": "Barista"},
              "command": {"name": "Settle order"}, "events": ["Order paid"]}

    @staticmethod
    def show(on, name="Show", screen="Card terminal"):
        return {"name": name, "type": "stateView", "readmodel": {"name": "Unpaid orders", "on": on},
                "screen": {"name": screen, "to": "Customer"}}

    @staticmethod
    def show_again(name="Show again", screen="Second terminal"):
        return {"name": name, "type": "stateView", "readmodel": "Unpaid orders",
                "screen": {"name": screen, "to": "Customer"}}

    def model(self, *flows):
        return {"eventmodel": 1, "title": "Take orders",
                "flows": [{"name": name, "slices": slices} for name, slices in flows]}

    def on_line(self, path, entry):
        """The line of an entry of the one `on` list the model writes."""
        lines = path.read_text(encoding="utf-8").splitlines()
        return next(i for i, line in enumerate(lines, 1) if line.strip() == '"on": [') + 1 + entry

    def assert_clean(self, data):
        self.assertEqual([], self.check(data))

    def test_r7_a_state_view_listing_an_event_a_later_slice_records_is_refused_at_the_on_entry(self):
        path = self.write_model(self.model(("Pay", [self.RING, self.show(["Order rung up", "Order paid"]), self.PAY])))

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            f"line {self.on_line(path, 1)}, flow 1 slice 2 `Show`.readmodel.on[2]",
            "`Order paid` is recorded in flow 1 slice 3 `Pay`, after flow 1 slice 2 `Show`, "
            "the last slice of its flow that shows `Unpaid orders`",
            "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again in a "
            "stateView slice after flow 1 slice 3 `Pay`")

    def test_r7_an_automation_defining_the_readmodel_is_its_last_showing_and_a_later_event_in_on_is_refused(self):
        sweep = {"name": "Sweep", "type": "automation", "automation": {"name": "Order sweeper", "schedule": "0 * * * *"},
                 "readmodel": {"name": "Unpaid orders", "on": ["Order rung up", "Order paid"]},
                 "command": {"name": "Cancel order"}, "events": [{"name": "Order cancelled", "stream": "Orders"}]}
        path = self.write_model(self.model(("Pay", [self.RING, sweep, self.PAY])))

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            f"line {self.on_line(path, 1)}, flow 1 slice 2 `Sweep`.readmodel.on[2]",
            "`Order paid` is recorded in flow 1 slice 3 `Pay`, after flow 1 slice 2 `Sweep`, "
            "the last slice of its flow that shows `Unpaid orders`",
            "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again in a "
            "stateView slice after flow 1 slice 3 `Pay`")

    def test_r7_a_state_view_paired_with_the_next_state_change_is_refused_for_that_changes_event(self):
        pay = {**self.PAY, "screen": "Card terminal"}
        path = self.write_model(self.model(("Pay", [self.RING, self.show(["Order rung up", "Order paid"]), pay])))

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            f"line {self.on_line(path, 1)}, flow 1 slice 2 `Show`.readmodel.on[2]",
            "`Order paid` is recorded in flow 1 slice 3 `Pay`, after flow 1 slice 2 `Show`, "
            "the last slice of its flow that shows `Unpaid orders`",
            "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again in a "
            "stateView slice after flow 1 slice 3 `Pay`")

    def test_r7_an_event_a_later_slice_records_by_reference_is_refused_naming_that_slice(self):
        path = self.write_model(self.model(
            ("Pay", [self.PAY]),
            ("Show", [self.RING, self.show(["Order rung up", "Order paid"]), self.SETTLE])))

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            f"line {self.on_line(path, 1)}, flow 2 slice 2 `Show`.readmodel.on[2]",
            "`Order paid` is recorded in flow 2 slice 3 `Settle`, after flow 2 slice 2 `Show`, "
            "the last slice of its flow that shows `Unpaid orders`",
            "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again in a "
            "stateView slice after flow 2 slice 3 `Settle`")

    def test_r7_a_later_event_listed_twice_in_on_is_refused_once_beside_the_repeat(self):
        path = self.write_model(self.model(("Pay", [self.RING, self.show(["Order paid", "Order paid"]), self.PAY])))

        findings = model.check(path)[1]

        self.assertEqual([("R6", "`on` names `Order paid` more than once"),
                          ("R7", "`Order paid` is recorded in flow 1 slice 3 `Pay`, after flow 1 slice 2 `Show`, "
                                 "the last slice of its flow that shows `Unpaid orders`")],
                         sorted((f.rule, f.problem) for f in findings))
        self.assertIn(f"line {self.on_line(path, 0)}, flow 1 slice 2 `Show`.readmodel.on[1]",
                      next(f.where for f in findings if f.rule == "R7"))

    def test_r7_a_later_event_an_automation_lists_twice_in_on_is_refused_once(self):
        printer = {"name": "Print the receipt", "type": "automation",
                   "readmodel": {"name": "Receipts to print", "on": ["Order rung up"]},
                   "automation": {"name": "Receipt printer", "on": ["Order paid", "Order paid"]},
                   "command": {"name": "Print receipt"},
                   "events": [{"name": "Receipt printed", "stream": "Receipts"}]}
        path = self.write_model(self.model(("Pay", [self.RING, printer, self.PAY])))

        findings = model.check(path)[1]

        self.assertEqual(1, len([f for f in findings if f.rule == "R7"]), [f.problem for f in findings])

    def test_r7_an_automation_draining_a_to_do_list_on_its_own_commands_event_is_fine(self):
        receipt = {"name": "Print the receipt", "type": "automation", "automation": {"name": "Receipt printer", "on": ["Order paid"]},
                   "readmodel": {"name": "Receipts to print", "on": ["Order paid", "Receipt printed"]},
                   "command": {"name": "Print receipt"},
                   "events": [{"name": "Receipt printed", "stream": "Receipts"}]}

        self.assert_clean(self.model(("Pay", [self.PAY, receipt])))

    def test_r7_an_event_only_another_flow_records_is_fine(self):
        self.assert_clean(self.model(("Pay", [self.PAY]), ("Show", [self.RING, self.show(["Order rung up", "Order paid"])])))

    def test_r7_a_read_model_shown_again_after_the_event_is_fine(self):
        self.assert_clean(self.model(
            ("Pay", [self.RING, self.show(["Order rung up", "Order paid"]), self.PAY, self.show_again()])))

    def test_r7_each_flow_that_shows_a_read_model_is_checked_on_its_own(self):
        path = self.write_model(self.model(
            ("Pay", [self.RING, self.show(["Order rung up", "Order paid"]), self.PAY]),
            ("Settle", [self.SETTLE, self.show_again()])))

        run = run_validate(path)

        self.assertEqual((1, [f"{path}: line {self.on_line(path, 1)}, flow 1 slice 2 `Show`.readmodel.on[2]: "
                              "`Order paid` is recorded in flow 1 slice 3 `Pay`, after flow 1 slice 2 `Show`, "
                              "the last slice of its flow that shows `Unpaid orders`. "
                              "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again "
                              "in a stateView slice after flow 1 slice 3 `Pay`. [R7]"]),
                         (run.returncode, run.lines))


    REMIND = {"name": "Remind", "type": "automation", "automation": {"name": "Reminder sender", "on": ["Order rung up"]},
              "readmodel": "Unpaid orders", "command": {"name": "Send reminder"},
              "events": [{"name": "Reminder sent", "stream": "Orders"}]}
    SETTLE_UP = {"name": "Settle up", "type": "stateChange", "screen": {"name": "Settle screen", "to": "Barista"},
                 "command": {"name": "Settle order"}, "events": [{"name": "Order settled", "stream": "Orders"}]}

    def rules(self, data):
        return sorted(f.rule for f in self.check(data))

    def test_r7_an_automation_naming_a_read_model_defined_earlier_in_its_flow_does_not_show_it(self):
        path = self.write_model(self.model(
            ("Pay", [self.RING, self.show(["Order rung up", "Order paid"]), self.PAY, self.REMIND])))

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            f"line {self.on_line(path, 1)}, flow 1 slice 2 `Show`.readmodel.on[2]",
            "`Order paid` is recorded in flow 1 slice 3 `Pay`, after flow 1 slice 2 `Show`, "
            "the last slice of its flow that shows `Unpaid orders`",
            "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again in a "
            "stateView slice after flow 1 slice 3 `Pay`")

    def test_r7_an_automation_naming_a_read_model_defined_in_another_flow_shows_it(self):
        path = self.write_model(self.model(
            ("Show", [self.RING, self.show(["Order rung up", "Order paid"])]),
            ("Remind", [self.REMIND, self.PAY])))

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            f"line {self.on_line(path, 1)}, flow 1 slice 2 `Show`.readmodel.on[2]",
            "`Order paid` is recorded in flow 2 slice 2 `Pay`, after flow 2 slice 1 `Remind`, "
            "the last slice of its flow that shows `Unpaid orders`",
            "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again in a "
            "stateView slice after flow 2 slice 2 `Pay`")

    def test_r7_a_read_model_slot_on_a_state_change_is_refused_by_r2_and_is_not_a_showing(self):
        self.assertEqual(["R2"], self.rules(self.model(
            ("Pay", [self.RING, self.PAY, {**self.SETTLE_UP, "readmodel": {
                "name": "Unpaid orders", "on": ["Order rung up", "Order paid"]}}]))))

    def test_r7_a_state_change_naming_the_read_model_does_not_move_its_last_showing(self):
        findings = self.check(self.model(
            ("Pay", [self.RING, self.show(["Order rung up", "Order paid"]), self.PAY,
                     {**self.SETTLE_UP, "readmodel": "Unpaid orders"}])))

        self.assertEqual([("R2", "flow 1 slice 4 `Settle up`.readmodel"), ("R7", "flow 1 slice 2 `Show`.readmodel.on[2]")],
                         sorted((f.rule, f.where.split(", ", 1)[1]) for f in findings))

    def test_r7_an_on_entry_naming_a_command_gets_r6_and_no_r7(self):
        self.assertEqual(["R6"], self.rules(self.model(
            ("Pay", [self.RING, self.show(["Order rung up", "Pay order"]), self.PAY]))))

    def test_r7_an_on_entry_naming_an_undefined_event_a_later_slice_names_gets_r5_and_no_r7(self):
        self.assertEqual(["R5", "R5"], self.rules(self.model(
            ("Pay", [self.RING, self.show(["Order rung up", "Order paid"]), {**self.SETTLE, "events": ["Order paid"]}]))))

    def test_r7_a_model_of_top_level_slices_is_checked_like_one_flow(self):
        path = self.write_model({"eventmodel": 1, "title": "Take orders",
                                 "slices": [self.RING, self.show(["Order rung up", "Order paid"]), self.PAY]})

        self.assert_exact_finding(
            run_validate(path), path, "R7",
            f"line {self.on_line(path, 1)}, slice 2 `Show`.readmodel.on[2]",
            "`Order paid` is recorded in slice 3 `Pay`, after slice 2 `Show`, "
            "the last slice of its flow that shows `Unpaid orders`",
            "Time runs left to right, so drop `Order paid` from `on`, or show `Unpaid orders` again in a "
            "stateView slice after slice 3 `Pay`")

    def test_r7_malformed_on_events_and_read_model_names_get_their_own_findings_and_no_crash(self):
        with self.subTest("on is text"):
            self.assertEqual(["R1"], self.rules(self.model(("Pay", [self.RING, self.show("Order paid"), self.PAY]))))
        with self.subTest("events is text"):
            self.assertEqual(["R1", "R5"], self.rules(self.model(
                ("Pay", [{**self.RING, "events": "Order rung up"}, self.show(["Order rung up"])]))))
        with self.subTest("the read model is not defined"):
            self.assertEqual(["R5"], self.rules(self.model(
                ("Pay", [self.RING, self.show(["Order rung up"]), {**self.show_again(), "readmodel": "Nope"}]))))


class ReadBeforeActingTest(ValidatorCase):
    """R15: a screen that shows data follows a stateView slice of that screen, and an automation that reacts to
    events reads a to-do list."""

    VIEW = {"name": "Consent request", "type": "stateView",
            "readmodel": {"name": "Pending consent", "on": ["Sign-in request sent"]},
            "screen": {"name": "Consent page", "to": "Player", "shows": ["Game name"]}}
    ASK = {"name": "Send the request", "type": "stateChange", "screen": {"name": "Start page", "to": "Player"},
           "command": {"name": "Send sign-in request"},
           "events": [{"name": "Sign-in request sent", "stream": "Auth"}]}
    CONSENT = {"name": "Give consent", "type": "stateChange", "screen": "Consent page",
               "command": {"name": "Give consent"}, "events": [{"name": "Consent given", "stream": "Auth"}]}
    LISTENER = {"name": "Welcome the player", "type": "automation",
                "automation": {"name": "Welcomer", "on": ["Consent given"]},
                "command": {"name": "Send welcome"}, "events": [{"name": "Welcome sent", "stream": "Mail"}]}

    def model(self, slices):
        return {"eventmodel": 1, "title": "Sign in", "slices": slices}

    def r15(self, slices):
        return [(f.where.split(", ", 1)[1], f.problem) for f in self.check(self.model(slices)) if f.rule == "R15"]

    def test_a_screen_that_shows_data_without_a_view_before_it_is_refused(self):
        screen = {**self.CONSENT, "screen": {"name": "Consent page", "to": "Player", "shows": ["Game name"]}}

        self.assertEqual(
            [("slice 2 `Give consent`.screen", "the screen `Consent page` shows data, and no stateView slice "
              "that shows it comes right before slice 2 `Give consent`")],
            self.r15([self.ASK, screen]))

    def test_a_view_of_the_screen_right_before_it_passes(self):
        self.assertEqual([], self.r15([self.ASK, self.VIEW, self.CONSENT]))

    def test_a_view_of_another_screen_or_one_further_back_does_not_count(self):
        other = {**self.VIEW, "name": "Other view", "readmodel": {"name": "Other list", "on": ["Sign-in request sent"]},
                 "screen": {"name": "Other page", "to": "Player"}}
        with self.subTest("another screen"):
            self.assertEqual(1, len(self.r15([self.ASK, self.VIEW, other, self.CONSENT])))
        with self.subTest("a slice between them"):
            self.assertEqual(1, len(self.r15([self.ASK, self.VIEW, self.ASK | {"name": "Again",
                "events": [{"name": "Request again", "stream": "Auth"}], "command": {"name": "Resend"}}, self.CONSENT])))

    def test_a_screen_that_shows_nothing_needs_no_view(self):
        self.assertEqual([], self.r15([self.ASK]))

    def test_an_automation_on_events_without_a_readmodel_is_refused(self):
        self.assertEqual(
            [("slice 3 `Welcome the player`.automation",
              "the automation `Welcomer` reacts to events and reads no to-do list")],
            self.r15([self.ASK, self.CONSENT | {"screen": {"name": "Consent page", "to": "Player"}}, self.LISTENER]))

    def test_an_automation_with_a_readmodel_passes(self):
        listener = {**self.LISTENER, "readmodel": {"name": "Welcomes to send", "on": ["Consent given"]}}

        self.assertEqual([], self.r15([self.ASK, self.CONSENT | {"screen": {"name": "Consent page", "to": "Player"}}, listener]))

    def test_an_automation_that_hears_an_event_its_readmodel_is_not_built_on_is_refused(self):
        listener = {**self.LISTENER, "readmodel": {"name": "Welcomes to send", "on": ["Sign-in request sent"]}}
        slices = [self.ASK, self.CONSENT | {"screen": {"name": "Consent page", "to": "Player"}}, listener]

        self.assertEqual(
            [("slice 3 `Welcome the player`.automation",
              "the automation `Welcomer` hears `Consent given`, and the read model `Welcomes to send` of "
              "slice 3 `Welcome the player` is not built on it")],
            self.r15(slices))

    def test_one_missing_event_is_one_finding_each_and_extra_readmodel_events_are_fine(self):
        listener = {**self.LISTENER, "automation": {"name": "Welcomer", "on": ["Consent given", "Sign-in request sent"]},
                    "readmodel": {"name": "Welcomes to send", "on": ["Consent given", "Welcome sent"]}}
        slices = [self.ASK, self.CONSENT | {"screen": {"name": "Consent page", "to": "Player"}}, listener]

        self.assertEqual(["the automation `Welcomer` hears `Sign-in request sent`, and the read model "
                          "`Welcomes to send` of slice 3 `Welcome the player` is not built on it"],
                         [problem for _, problem in self.r15(slices)])

    def test_an_automation_that_names_an_earlier_readmodel_is_judged_by_that_readmodels_events(self):
        first = {**self.LISTENER, "name": "First", "readmodel": {"name": "Welcomes to send", "on": ["Consent given"]}}
        second = {**self.LISTENER, "name": "Second", "automation": {"name": "Second welcomer", "on": ["Consent given"]},
                  "readmodel": "Welcomes to send", "command": {"name": "Send second welcome"},
                  "events": [{"name": "Second welcome sent", "stream": "Mail"}]}
        base = [self.ASK, self.CONSENT | {"screen": {"name": "Consent page", "to": "Player"}}, first]

        self.assertEqual([], self.r15(base + [second]))

    def test_an_unknown_event_is_left_to_r5_and_gets_no_second_finding(self):
        listener = {**self.LISTENER, "automation": {"name": "Welcomer", "on": ["Consent giv"]},
                    "readmodel": {"name": "Welcomes to send", "on": ["Consent given"]}}
        slices = [self.ASK, self.CONSENT | {"screen": {"name": "Consent page", "to": "Player"}}, listener]

        self.assertEqual([], self.r15(slices))

    def test_a_scheduled_automation_needs_no_readmodel(self):
        sweeper = {**self.LISTENER, "automation": {"name": "Sweeper", "schedule": "0 3 * * *"}}

        self.assertEqual([], self.r15([self.ASK, sweeper]))

    def test_the_finding_reaches_the_command_line_tagged_r15(self):
        path = self.write_model(self.model([self.ASK, self.CONSENT | {"screen": {"name": "Consent page", "to": "Player", "shows": ["Game name"]}}]))

        run = run_validate(path)

        self.assertEqual(1, run.returncode)
        self.assertTrue(run.lines[0].endswith("[R15]"), run.lines)


class BeforeEventsTest(ValidatorCase):
    """`before` lists the events recorded before the story, which a read model may read."""

    BEFORE = {"name": "Menu published", "stream": "Menu"}
    MENU = {"name": "Show the menu", "type": "stateView", "readmodel": {"name": "Menu", "on": ["Menu published"]},
            "screen": {"name": "Board", "to": "Customer", "shows": ["Drink"]},
            "scenarios": [{"name": "The menu lists a drink", "given": ["Menu published"], "then": {"drink": "flat white"}}]}
    PAY = {"name": "Pay", "type": "stateChange", "screen": {"name": "Till", "to": "Barista"},
           "command": {"name": "Pay order"}, "events": [{"name": "Order paid", "stream": "Payments"}]}

    def model(self, before, *slices):
        return {"eventmodel": 1, "title": "Menu", "before": before, "slices": list(slices or [self.MENU])}

    def test_a_before_event_a_read_model_reads_is_valid(self):
        self.assertEqual([], self.check(self.model([self.BEFORE])))

    def test_a_before_event_with_fields_and_a_class_is_valid(self):
        event = self.BEFORE | {"class": "MenuPublishedEvent", "fields": [{"name": "drink", "type": "text"}]}

        self.assertEqual([], [f for f in self.check(self.model([event])) if f.rule == "R1"])

    def test_a_before_event_is_valid_in_a_model_with_flows(self):
        data = {"eventmodel": 1, "title": "Menu", "before": [self.BEFORE],
                "flows": [{"name": "Read", "slices": [self.MENU]}, {"name": "Pay", "slices": [self.PAY]}]}

        self.assertEqual([], self.check(data))

    def test_a_scenario_then_may_name_a_before_event(self):
        pay = self.PAY | {"scenarios": [{"name": "Paying echoes the menu", "when": "Pay order", "then": ["Menu published"]}]}

        self.assertEqual([], self.check(self.model([self.BEFORE], self.MENU, pay)))

    def test_no_step_is_demanded_of_a_before_event(self):
        stories = HERE.parent / "examples"

        self.assertEqual([], model.check(self.write_model(self.model([self.BEFORE])), stories)[1])

    def test_a_stray_key_is_an_r1_finding(self):
        findings = self.check(self.model([self.BEFORE | {"oops": 1}]))

        self.assertEqual([("R1", "before[1].oops")], [(f.rule, f.where.split(", ", 1)[1]) for f in findings])

    def test_a_missing_stream_is_an_r1_finding(self):
        findings = self.check(self.model([{"name": "Menu published"}]))

        self.assertEqual([("R1", "before[1]")], [(f.rule, f.where.split(", ", 1)[1]) for f in findings])

    def test_a_before_that_is_not_a_list_is_an_r1_finding(self):
        findings = self.check(self.model(self.BEFORE))

        self.assertEqual(("R1", "`before` is a mapping, not a list"), (findings[0].rule, findings[0].problem))

    def test_a_before_entry_that_is_not_a_mapping_is_an_r1_finding(self):
        findings = self.check(self.model(["Menu published"]))

        self.assertEqual(("R1", "before[1] is text, not a mapping"), (findings[0].rule, findings[0].problem))

    def test_an_event_a_slice_also_records_is_a_finding_at_the_slice(self):
        pay = self.PAY | {"events": [{"name": "Menu published", "stream": "Menu"}]}

        findings = self.check(self.model([self.BEFORE], pay, self.MENU))

        self.assertEqual([("R4", "the event `Menu published` is defined twice, here and in before[1]")],
                         [(f.rule, f.problem) for f in findings])

    def test_an_event_listed_twice_in_before_is_a_finding(self):
        findings = self.check(self.model([self.BEFORE, self.BEFORE]))

        self.assertEqual([("R4", "before[2]")], [(f.rule, f.where.split(", ", 1)[1]) for f in findings])

    def test_an_event_nobody_defines_is_still_an_r5_finding(self):
        findings = self.check(self.model([{"name": "Prices set", "stream": "Menu"}]))

        self.assertEqual(["R5"], [f.rule for f in findings])

    def test_a_model_without_before_still_needs_the_event_defined(self):
        data = self.model([self.BEFORE])
        del data["before"]

        self.assertEqual(["R5"], [f.rule for f in self.check(data)])


if __name__ == "__main__":
    unittest.main()
