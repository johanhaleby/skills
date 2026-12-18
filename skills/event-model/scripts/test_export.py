#!/usr/bin/env python3
"""Tests for the event-model exporter, driven through the real export.py command line.

Each case runs export.py (and validate.py, and from_story.py where a model has to be made) as a child
process on real files, parses the JSON it wrote and checks that JSON against the pinned eventmodelschema
with jsonschema.Draft202012Validator, called here and not through export.py's own function. The expected
document for the worked example is written out by hand from the mapping table in
references/eventmodelschema/README.md. Findings come from validate.py itself, so a refusal is compared
with the lines validate.py prints for the same file. Nothing is mocked: the no-interpreter, no-jsonschema
and schema-failure paths run real child interpreters on real directories.

Run it with an interpreter that has PyYAML and jsonschema:
    python3 skills/event-model/scripts/test_export.py -v
"""
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jsonschema

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import model  # noqa: E402

FIXTURES = HERE / "fixtures"
STORIES = FIXTURES / "stories"
EXPORT = HERE / "export.py"
VALIDATE = HERE / "validate.py"
FROM_STORY = HERE / "from_story.py"
REPO = HERE.parents[2]
EXAMPLE = HERE.parent / "examples" / "order-coffee.eventmodel.yml"
EXAMPLE_STORIES = HERE.parent / "examples"
COFFEE_STORY = EXAMPLE_STORIES / "coffee-order.story.json"
SCHEMA_DIR = HERE.parent / "references" / "eventmodelschema"
SCHEMA_FILE = SCHEMA_DIR / "eventmodeling.schema.json"
SCHEMA_README = SCHEMA_DIR / "README.md"
PINNED_COMMIT = "5056283f109d2b3dcb39d72be286b3a68606e4e1"
SYSTEM_PYTHON = Path("/usr/bin/python3")
# The interpreters run_with_yaml.py tries after EVENT_MODEL_PYTHON and sys.executable.
LAUNCHER_FALLBACKS = (Path("/usr/local/bin/python3"), Path("/opt/homebrew/bin/python3"))
BARE_PATH = "/usr/bin:/bin"
# The valid fixtures there were when this suite was written, the floor that keeps discovery from shrinking.
MINIMUM_VALID_FIXTURES = 20
NOT_EXPORTED_KEYS = {"step", "shows", "asks", "action"}


def fixture(name):
    return FIXTURES / f"{name}.eventmodel.yml"


def child_env(**extra):
    env = dict(os.environ)
    env.pop(model.RELAUNCH_GUARD, None)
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
        self.error_lines = done.stderr.splitlines()


def run_script(script, *args, python=None, flags=(), env=None):
    done = subprocess.run([str(python or sys.executable), *flags, str(script), *map(str, args)],
                          capture_output=True, text=True, env=env or child_env(), timeout=60)
    return Run(done)


def run_export(*args, **kw):
    return run_script(EXPORT, *args, **kw)


def run_validate(*args, **kw):
    return run_script(VALIDATE, *args, **kw)


def canonical(value):
    """JSON text that tells 1 from 1.0 and from true, so a value that changed its type does not compare equal."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def pinned_schema():
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def schema_errors(doc):
    """What the pinned schema says about doc, read straight from the file with jsonschema and nothing of export.py's."""
    errors = jsonschema.Draft202012Validator(pinned_schema()).iter_errors(doc)
    return sorted(f"{list(e.absolute_path)}: {e.message[:200]}" for e in errors)


def all_keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from all_keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from all_keys(item)


def slice_by_id(doc, slice_id):
    return next(s for s in doc["slices"] if s["id"] == slice_id)


def without_scenarios(slice_):
    return {key: value for key, value in slice_.items() if key != "scenarios"}


def listing(directory):
    """Every entry of directory, hidden ones too, so a stray temporary file shows."""
    return sorted(os.listdir(directory))


@functools.lru_cache(maxsize=None)
def valid_fixtures():
    """Every fixture the real validator accepts, as (path, the --stories arguments it needed).

    A fixture with story steps is tried against each story directory under fixtures/stories and the
    shared examples, and only when the run without one fails with an R10 finding.
    """
    found = []
    for path in sorted(FIXTURES.glob("*.eventmodel.yml")):
        run = run_validate(path)
        if run.returncode == 0:
            found.append((path, ()))
        elif run.returncode == 1 and any(line.endswith("[R10]") for line in run.lines):
            for directory in (*sorted(p for p in STORIES.iterdir() if p.is_dir()), EXAMPLE_STORIES):
                if run_validate(path, "--stories", directory).returncode == 0:
                    found.append((path, ("--stories", str(directory))))
                    break
    return tuple(found)


def system_python_without_yaml():
    """The path of /usr/bin/python3 when it exists and lacks PyYAML, otherwise None and the reason."""
    if not SYSTEM_PYTHON.is_file():
        return None, f"{SYSTEM_PYTHON} does not exist here"
    probe = subprocess.run([str(SYSTEM_PYTHON), "-c", "import yaml"], capture_output=True, timeout=60)
    if probe.returncode == 0:
        return None, f"{SYSTEM_PYTHON} has PyYAML installed, so it cannot stand in for a bare interpreter"
    return SYSTEM_PYTHON, ""


def interpreter_with_yaml_on_the_launchers_path(env):
    """The first interpreter the launcher would find with PyYAML under env, or None when it would find none."""
    candidates = [SYSTEM_PYTHON, *LAUNCHER_FALLBACKS]
    on_path = shutil.which("python3", path=env["PATH"])
    if on_path:
        candidates.append(Path(on_path))
    for candidate in candidates:
        if candidate.is_file():
            probe = subprocess.run([str(candidate), "-c", "import yaml"], capture_output=True, env=env, timeout=60)
            if probe.returncode == 0:
                return candidate
    return None


class ExportCase(unittest.TestCase):
    """Base for tests that export into a temporary directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def subdir(self, name):
        path = self.tmp / name
        path.mkdir()
        return path

    def fresh_subdir(self, prefix):
        """A new empty directory for a test that needs several of one kind."""
        return Path(tempfile.mkdtemp(prefix=f"{prefix}-", dir=self.tmp))

    def copy_model(self, source, directory=None, name="model.eventmodel.yml"):
        target = (directory or self.fresh_subdir("beside")) / name
        shutil.copy(source, target)
        return target

    def export_ok(self, source, *args):
        """Export a model to a file beside nothing else, require exit 0 and return (document, out, raw bytes)."""
        out = self.tmp / f"{Path(source).name}.json"
        run = run_export(source, *args, "-o", out)
        self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout + run.stderr)
        raw = out.read_bytes()
        return json.loads(raw.decode("utf-8")), out, raw


# ----------------------------------------------------------------------------- the worked example


def expected_order_coffee(schema):
    """The document the mapping table in the schema README prescribes for examples/order-coffee.eventmodel.yml."""
    return {
        "$schema": schema["$id"],
        "eventModelingSchemaVersion": schema["properties"]["eventModelingSchemaVersion"]["default"],
        "id": "order-coffee",
        "name": "Order coffee",
        "description": "The counter once the till records orders as events.",
        "swimlanes": [
            {"id": "menu", "name": "Menu", "kind": "system"},
            {"id": "orders", "name": "Orders", "kind": "system"},
            {"id": "payments", "name": "Payments", "kind": "system"},
        ],
        "actorLanes": {
            "barista": {"name": "Barista"},
            "customer": {"name": "Customer"},
        },
        "events": {
            "drink-added-to-menu": {"name": "Drink added to menu", "swimlaneId": "menu", "fields": [
                {"name": "drink", "type": "string"},
                {"name": "price", "type": "decimal"},
            ]},
            "order-rung-up": {"name": "Order rung up", "swimlaneId": "orders", "fields": [
                {"name": "order", "type": "integer"},
                {"name": "drink", "type": "string"},
                {"name": "size", "type": "string"},
                {"name": "amount", "type": "decimal"},
            ]},
            "order-paid": {"name": "Order paid", "swimlaneId": "payments", "fields": [
                {"name": "order", "type": "integer"},
                {"name": "amount", "type": "decimal"},
                {"name": "paid at", "type": "dateTime"},
            ]},
            "receipt-printed": {"name": "Receipt printed", "swimlaneId": "payments", "fields": [
                {"name": "order", "type": "integer"},
                {"name": "printed at", "type": "dateTime"},
            ]},
        },
        "commands": {
            "ring-up-order": {"name": "Ring up order", "fields": [
                {"name": "drink", "type": "string"},
                {"name": "size", "type": "string"},
            ]},
            "pay-order": {"name": "Pay order", "fields": [
                {"name": "order", "type": "integer"},
                {"name": "amount", "type": "decimal"},
            ]},
            "print-receipt": {"name": "Print receipt", "fields": [{"name": "order", "type": "integer"}]},
        },
        "readModels": {
            "menu": {"name": "Menu", "builtFromEventIds": ["drink-added-to-menu"]},
            "amount-due": {"name": "Amount due", "builtFromEventIds": ["order-rung-up"],
                              "fields": [{"name": "order", "type": "integer"}, {"name": "amount", "type": "decimal"}]},
            "receipts-to-print": {"name": "Receipts to print", "builtFromEventIds": ["order-paid", "receipt-printed"],
                                  "fields": [{"name": "order", "type": "integer"}]},
        },
        "screens": {
            "till": {"name": "Till", "actorLaneId": "barista"},
            "card-terminal": {"name": "Card terminal", "actorLaneId": "customer"},
        },
        "automations": {
            "receipt-printer": {"name": "Receipt printer"},
        },
        "slices": [
            {
                "id": "menu-on-the-till",
                "name": "Menu on the till",
                "pattern": "stateView",
                "swimlaneId": "menu",
                "status": "created",
                "screenId": "till",
                "readModelId": "menu",
                "scenarios": [],
            },
            {
                "id": "ring-up-the-order",
                "name": "Ring up the order",
                "pattern": "stateChange",
                "swimlaneId": "orders",
                "status": "created",
                "screenId": "till",
                "commandId": "ring-up-order",
                "eventIds": ["order-rung-up"],
                "scenarios": [
                    {
                        "id": "ring-up-the-order-a-flat-white-is-rung-up",
                        "name": "A flat white is rung up",
                        "kind": "stateChange",
                        "given": [],
                        "when": {"commandId": "ring-up-order", "data": {"drink": "flat white", "size": "large"}},
                        "then": {"events": [{"eventId": "order-rung-up"}]},
                    },
                    {
                        "id": "ring-up-the-order-a-drink-off-the-menu-is-refused",
                        "name": "A drink off the menu is refused",
                        "kind": "error",
                        "given": [],
                        "when": {"commandId": "ring-up-order", "data": {"drink": "mead", "size": "large"}},
                        "then": {"error": {"message": "Mead is not on the menu"}},
                    },
                ],
            },
            {
                "id": "amount-due-on-the-terminal",
                "name": "Amount due on the terminal",
                "pattern": "stateView",
                "swimlaneId": "orders",
                "status": "created",
                "screenId": "card-terminal",
                "readModelId": "amount-due",
                "scenarios": [
                    {
                        "id": "amount-due-on-the-terminal-a-rung-up-order-is-due",
                        "name": "A rung up order is due",
                        "kind": "stateView",
                        "given": [{"eventId": "order-rung-up", "data": {"order": 17, "drink": "flat white", "size": "large", "amount": 38}}],
                        "when": {"readModelId": "amount-due"},
                        "then": {"result": {"amount": 38}},
                    },
                ],
            },
            {
                "id": "pay-by-card",
                "name": "Pay by card",
                "pattern": "stateChange",
                "swimlaneId": "payments",
                "status": "created",
                "screenId": "card-terminal",
                "commandId": "pay-order",
                "eventIds": ["order-paid"],
                "scenarios": [
                    {
                        "id": "pay-by-card-a-paid-order-is-not-paid-twice",
                        "name": "A paid order is not paid twice",
                        "kind": "error",
                        "given": [{"eventId": "order-rung-up"}, {"eventId": "order-paid"}],
                        "when": {"commandId": "pay-order"},
                        "then": {"error": {"message": "The order is already paid"}},
                    },
                ],
            },
            {
                "id": "print-the-receipt",
                "name": "Print the receipt",
                "pattern": "automation",
                "swimlaneId": "payments",
                "status": "created",
                "automationId": "receipt-printer",
                "triggerEventIds": ["order-paid"],
                "readModelId": "receipts-to-print",
                "commandId": "print-receipt",
                "resultEventIds": ["receipt-printed"],
                "scenarios": [
                    {
                        "id": "print-the-receipt-a-paid-order-gets-a-receipt",
                        "name": "A paid order gets a receipt",
                        "kind": "stateChange",
                        "given": [{"eventId": "order-paid"}],
                        "when": {"commandId": "print-receipt"},
                        "then": {"events": [{"eventId": "receipt-printed"}]},
                    },
                ],
            },
        ],
    }


class WorkedExampleTest(ExportCase):
    def test_the_example_exports_the_document_the_mapping_table_prescribes(self):
        out = self.tmp / "order-coffee.json"

        run = run_export(EXAMPLE, "--stories", EXAMPLE_STORIES, "-o", out)

        with self.subTest("exit status is 0 and stderr is empty"):
            self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout + run.stderr)
        with self.subTest("stdout reports the file with five slices and three swimlanes"):
            self.assertEqual([f"wrote: {out}: 5 slices, 3 swimlanes"], run.lines)
        doc = json.loads(out.read_text(encoding="utf-8"))
        expected = expected_order_coffee(pinned_schema())
        with self.subTest("the document holds exactly the expected top-level keys"):
            self.assertEqual(sorted(expected), sorted(doc))
        for key in expected:
            if key != "slices":
                with self.subTest(f"top level: {key}"):
                    self.assertEqual(canonical(expected[key]), canonical(doc[key]))
        with self.subTest("five slices in file order"):
            self.assertEqual([s["id"] for s in expected["slices"]], [s["id"] for s in doc["slices"]])
        for want, got in zip(expected["slices"], doc["slices"]):
            with self.subTest(f"slice {want['id']}"):
                self.assertEqual(canonical(without_scenarios(want)), canonical(without_scenarios(got)))
            for scenario_want, scenario_got in zip(want["scenarios"], got["scenarios"]):
                with self.subTest(f"scenario {scenario_want['id']}"):
                    self.assertEqual(canonical(scenario_want), canonical(scenario_got))
        with self.subTest("every slice has exactly the scenarios the model has"):
            self.assertEqual([len(s["scenarios"]) for s in expected["slices"]],
                             [len(s["scenarios"]) for s in doc["slices"]])

    def test_the_example_document_is_valid_against_the_pinned_schema(self):
        doc, _, _ = self.export_ok(EXAMPLE, "--stories", EXAMPLE_STORIES)

        self.assertEqual([], schema_errors(doc))

    def test_the_header_comes_from_the_pinned_schema_file(self):
        doc, _, _ = self.export_ok(EXAMPLE, "--stories", EXAMPLE_STORIES)
        schema = pinned_schema()

        with self.subTest("$schema is the $id of the pinned file"):
            self.assertEqual(schema["$id"], doc["$schema"])
        with self.subTest("the version is the default of eventModelingSchemaVersion in the pinned file"):
            self.assertEqual(schema["properties"]["eventModelingSchemaVersion"]["default"],
                             doc["eventModelingSchemaVersion"])

    def test_what_the_schema_has_no_place_for_appears_nowhere_in_the_output(self):
        doc, _, raw = self.export_ok(EXAMPLE, "--stories", EXAMPLE_STORIES)
        text = raw.decode("utf-8")

        with self.subTest("the example gives a slice an action, so the key check below can fail"):
            self.assertIn("action: Tap to pay", EXAMPLE.read_text(encoding="utf-8"))
        with self.subTest("no key of an unexported kind"):
            self.assertEqual(set(), NOT_EXPORTED_KEYS & set(all_keys(doc)))
        with self.subTest("the text of the action is not exported"):
            self.assertNotIn("Tap to pay", text)


# ----------------------------------------------------------------------------- every valid fixture


class SharedScreenTest(ExportCase):
    def test_a_view_and_the_state_change_after_it_on_one_screen_export_two_slices_with_one_screen_id(self):
        doc, _, _ = self.export_ok(EXAMPLE, "--stories", EXAMPLE_STORIES)

        slices = {s["name"]: s for s in doc["slices"]}
        view, change = slices["Amount due on the terminal"], slices["Pay by card"]

        self.assertEqual(("stateView", "stateChange"), (view["pattern"], change["pattern"]))
        self.assertEqual("card-terminal", view["screenId"])
        self.assertEqual(view["screenId"], change["screenId"])
        self.assertIn(view["screenId"], doc["screens"])


class ValidFixturesTest(ExportCase):
    LANES = re.compile(r"^ok: .*: (\d+) slices, (\d+) lanes$")

    def test_discovery_finds_the_valid_fixtures_there_were_when_the_suite_was_written(self):
        names = [path.name for path, _ in valid_fixtures()]

        with self.subTest("at least as many valid fixtures as the floor"):
            self.assertGreaterEqual(len(names), MINIMUM_VALID_FIXTURES, names)
        with self.subTest("a fixture that needs a story directory was found with one"):
            self.assertIn("--stories", dict(valid_fixtures())[fixture("step-order-coffee")])
        with self.subTest("an intentionally invalid fixture is not among them"):
            self.assertNotIn("r5-unknown-readmodel.eventmodel.yml", names)

    def test_the_example_and_every_valid_fixture_export_to_a_document_the_pinned_schema_accepts(self):
        subjects = [(EXAMPLE, ("--stories", str(EXAMPLE_STORIES))), *valid_fixtures()]
        exported = []
        fixtures_before = listing(FIXTURES)

        for path, arguments in subjects:
            out = self.tmp / f"{path.name}.json"
            run = run_export(path, *arguments, "-o", out)
            validated = run_validate(path, *arguments)
            with self.subTest(f"{path.name}: exit status is 0 with nothing on stderr"):
                self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout + run.stderr)
            if run.returncode != 0:
                continue
            doc = json.loads(out.read_text(encoding="utf-8"))
            exported.append(path)
            with self.subTest(f"{path.name}: the document is valid against the pinned schema"):
                self.assertEqual([], schema_errors(doc))
            with self.subTest(f"{path.name}: stdout counts the slices and swimlanes of the document"):
                self.assertEqual([f"wrote: {out}: {len(doc['slices'])} slices, {len(doc['swimlanes'])} swimlanes"],
                                 run.lines)
            counted = self.LANES.match(validated.stdout.strip())
            with self.subTest(f"{path.name}: the slice and lane counts agree with validate.py"):
                self.assertTrue(counted, validated.stdout)
                slices, lanes = map(int, counted.groups())
                self.assertEqual(slices, len(doc["slices"]))
                # actor lanes, an Automations lane when there is an automation, Commands and views, the streams
                self.assertEqual(lanes, len(doc.get("actorLanes", {})) + ("automations" in doc) + 1
                                 + len(doc["swimlanes"]))

        with self.subTest("nothing was written beside the fixtures and no temporary file is left"):
            self.assertEqual(fixtures_before, listing(FIXTURES))
            self.assertEqual([], [name for name in listing(self.tmp) if not name.endswith(".json")])
        with self.subTest("the example is among the exported models"):
            self.assertIn(EXAMPLE, exported)
        with self.subTest("at least as many fixtures were exported as the floor"):
            self.assertGreaterEqual(len(exported) - 1, MINIMUM_VALID_FIXTURES)
        with self.subTest("every valid fixture was exported"):
            self.assertEqual(len(valid_fixtures()) + 1, len(exported))


# ----------------------------------------------------------------------------- mapping cases, one fixture each


class FieldsMappingTest(ExportCase):
    """`fields` on a command, an event and a readmodel become the schema's `fields` of that registry entry."""

    def model_text(self, command_fields="", event_fields="", readmodel_fields=""):
        def block(indent, fields):
            return f"{indent}fields:\n" + "".join(f"{indent}  - {f}\n" for f in fields) if fields else ""
        return ("eventmodel: 1\ntitle: Ring up a coffee\nslices:\n"
                "  - name: Ring up the order\n    type: stateChange\n    screen: {name: Till, to: Barista}\n"
                "    command:\n      name: Ring up order\n" + block("      ", command_fields) +
                "    events:\n      - name: Order rung up\n        stream: Orders\n" + block("        ", event_fields) +
                "  - name: Unpaid orders on the till\n    type: stateView\n    screen: Till\n    readmodel:\n"
                "      name: Unpaid orders\n      on: [Order rung up]\n" + block("      ", readmodel_fields))

    def export_fields(self, command_fields=(), event_fields=(), readmodel_fields=()):
        path = self.write_model_text(self.model_text(command_fields, event_fields, readmodel_fields))
        doc, _, _ = self.export_ok(path)
        self.assertEqual([], schema_errors(doc))
        return doc

    def write_model_text(self, text):
        path = self.fresh_subdir("model") / "model.eventmodel.yml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_type_in_the_schemas_enum_is_exported_as_it_is_and_any_other_word_as_custom(self):
        enum = pinned_schema()["$defs"]["fieldType"]["enum"]
        types = [*enum, "money", "Integer", "date time"]
        fields = [f"{{name: f{i}, type: '{t}'}}" for i, t in enumerate(types)]

        doc = self.export_fields(command_fields=fields)

        self.assertEqual([*enum, "custom", "custom", "custom"], [f["type"] for f in doc["commands"]["ring-up-order"]["fields"]])

    def test_a_custom_type_keeps_its_field_name_and_loses_the_word(self):
        doc = self.export_fields(command_fields=["{name: price, type: money}"])

        self.assertEqual([{"name": "price", "type": "custom"}], doc["commands"]["ring-up-order"]["fields"])

    def test_list_true_is_the_list_cardinality_and_list_false_the_single_one(self):
        doc = self.export_fields(command_fields=["{name: a, type: string, list: true}",
                                                 "{name: b, type: string, list: false}"])

        self.assertEqual([{"name": "a", "type": "string", "cardinality": "list"},
                          {"name": "b", "type": "string", "cardinality": "single"}],
                         doc["commands"]["ring-up-order"]["fields"])

    def test_optional_and_cardinality_appear_only_when_the_model_sets_them(self):
        doc = self.export_fields(command_fields=["{name: a, type: string}",
                                                 "{name: b, type: string, optional: true}",
                                                 "{name: c, type: string, optional: false}"])

        self.assertEqual([{"name": "a", "type": "string"},
                          {"name": "b", "type": "string", "optional": True},
                          {"name": "c", "type": "string", "optional": False}],
                         doc["commands"]["ring-up-order"]["fields"])

    def test_generated_is_dropped_from_an_event_field_and_the_field_stays(self):
        doc = self.export_fields(command_fields=["{name: drink, type: string}"],
                                 event_fields=["{name: drink, type: string}",
                                               "{name: order, type: integer, generated: true}"])

        with self.subTest("the field is there without the key"):
            self.assertEqual([{"name": "drink", "type": "string"}, {"name": "order", "type": "integer"}],
                             doc["events"]["order-rung-up"]["fields"])
        with self.subTest("no generated anywhere"):
            self.assertNotIn("generated", set(all_keys(doc)))

    def test_fields_of_each_kind_land_on_their_own_registry_entry_and_a_readmodel_keeps_builtfromeventids(self):
        doc = self.export_fields(command_fields=["{name: drink, type: string, list: true}"],
                                 event_fields=["{name: drink, type: string, list: true}"],
                                 readmodel_fields=["{name: drink, type: string, list: true, optional: true}"])

        self.assertEqual({"name": "Unpaid orders", "builtFromEventIds": ["order-rung-up"],
                          "fields": [{"name": "drink", "type": "string", "optional": True, "cardinality": "list"}]},
                         doc["readModels"]["unpaid-orders"])

    def test_an_element_without_fields_has_no_fields_key_while_its_neighbour_has_them(self):
        doc = self.export_fields(event_fields=["{name: drink, type: string}"])

        self.assertEqual(({"name": "Ring up order"}, {"name": "Unpaid orders", "builtFromEventIds": ["order-rung-up"]}),
                         (doc["commands"]["ring-up-order"], doc["readModels"]["unpaid-orders"]))

    def test_an_empty_fields_list_is_exported_as_an_empty_list(self):
        path = self.write_model_text(self.model_text().replace("      name: Ring up order\n",
                                                               "      name: Ring up order\n      fields: []\n"))

        doc, _, _ = self.export_ok(path)

        self.assertEqual(([], []), (doc["commands"]["ring-up-order"]["fields"], schema_errors(doc)))

    def test_a_model_with_no_fields_exports_no_fields_key_in_any_valid_fixture(self):
        for path, stories in valid_fixtures():
            if "fields" in path.read_text(encoding="utf-8"):
                continue
            with self.subTest(path.name):
                doc, _, _ = self.export_ok(path, *stories)
                self.assertNotIn("fields", set(all_keys(doc)))

    def test_a_model_with_no_fields_exports_the_document_the_mapping_table_gave_before_fields(self):
        path = fixture("valid-minimal")
        doc, _, _ = self.export_ok(path)

        self.assertEqual({"ring-up-order": {"name": "Ring up order"}}, doc["commands"])
        self.assertEqual({"order-rung-up": {"name": "Order rung up", "swimlaneId": "orders"}}, doc["events"])


class ScenarioMappingTest(ExportCase):
    def test_a_scenario_without_when_still_gets_the_command_as_its_when(self):
        doc, _, _ = self.export_ok(fixture("scenario-without-when"))

        scenarios = doc["slices"][0]["scenarios"]
        with self.subTest("a state change scenario: given is an empty list and when holds only the command"):
            self.assertEqual({
                "id": "ring-up-the-order-nothing-is-asked-of-the-till-yet",
                "name": "Nothing is asked of the till yet",
                "kind": "stateChange",
                "given": [],
                "when": {"commandId": "ring-up-order"},
                "then": {"events": [{"eventId": "order-rung-up"}]},
            }, scenarios[0])
        with self.subTest("an error scenario: given holds the event and when still holds only the command"):
            self.assertEqual({
                "id": "ring-up-the-order-the-same-order-is-not-rung-up-twice",
                "name": "The same order is not rung up twice",
                "kind": "error",
                "given": [{"eventId": "order-rung-up"}],
                "when": {"commandId": "ring-up-order"},
                "then": {"error": {"message": "The order is already rung up"}},
            }, scenarios[1])
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_scenario_data_of_every_json_type_arrives_unchanged_in_given_when_and_then(self):
        doc, _, _ = self.export_ok(fixture("scenario-data-json-types"))

        first, second = doc["slices"][0]["scenarios"]
        with self.subTest("given: a bare event and an event with data of every type"):
            self.assertEqual(canonical([
                {"eventId": "order-priced"},
                {"eventId": "order-rung-up", "data": {
                    "n": 17, "big": 9007199254740993, "zero": 0, "negative": -3, "ratio": 2.5, "whole": 1.0,
                    "paid": False, "rush": True, "note": None, "tags": [], "extras": {},
                    "lines": [[1, 2.5], [], {"sku": "a", "qty": 2}],
                    "nested": {"deep": {"deeper": [None, True, {"end": None}]}}}},
            ]), canonical(first["given"]))
        with self.subTest("when: the command and its data"):
            self.assertEqual(canonical({"commandId": "ring-up-order", "data": {
                "drink": "flat white", "size": 2, "decaf": False, "milk": None, "toppings": [], "options": {},
                "grid": [[0, 1], [True, None]]}}), canonical(first["when"]))
        with self.subTest("then: events with data"):
            self.assertEqual(canonical({"events": [
                {"eventId": "order-priced", "data": {"total": 38.5, "items": [{"sku": "a", "qty": 1}],
                                                     "coupon": None}},
                {"eventId": "order-rung-up", "data": {"n": 18, "tags": ["x", "y"], "extras": {"k": {"z": 0.0}}}},
            ]}), canonical(first["then"]))
        with self.subTest("empty mappings as data are kept as empty data, not dropped"):
            self.assertEqual(canonical({
                "id": "ring-up-the-order-a-bare-event-and-an-empty-mapping",
                "name": "A bare event and an empty mapping",
                "kind": "stateChange",
                "given": [{"eventId": "order-rung-up", "data": {}}],
                "when": {"commandId": "ring-up-order", "data": {}},
                "then": {"events": [{"eventId": "order-rung-up"}]},
            }), canonical(second))
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_a_state_view_answer_of_every_json_type_arrives_unchanged_in_result(self):
        doc, _, _ = self.export_ok(fixture("state-view-answer-json-types"))

        first, second = slice_by_id(doc, "amount-due-on-the-terminal")["scenarios"]
        with self.subTest("given data and the answer, each with its types"):
            self.assertEqual(canonical({
                "id": "amount-due-on-the-terminal-the-answer-keeps-its-types",
                "name": "The answer keeps its types",
                "kind": "stateView",
                "given": [{"eventId": "order-rung-up", "data": {"order": 17, "amount": 38.5, "rush": False}}],
                "when": {"readModelId": "unpaid-orders"},
                "then": {"result": {
                    "amount due": 38.5, "orders": [17, 18], "rush": True, "note": None, "none": [], "empty": {},
                    "detail": {"lines": [{"sku": "a", "qty": 2}, [1, None]], "total": 0}}},
            }), canonical(first))
        with self.subTest("a view scenario without given still has an empty given"):
            self.assertEqual(canonical({
                "id": "amount-due-on-the-terminal-a-view-with-no-events-answers-a-single-field",
                "name": "A view with no events answers a single field",
                "kind": "stateView",
                "given": [],
                "when": {"readModelId": "unpaid-orders"},
                "then": {"result": {"amount due": 0}},
            }), canonical(second))
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))


class AutomationMappingTest(ExportCase):
    def test_a_wait_without_unless_gives_a_delay_with_at_only(self):
        doc, _, _ = self.export_ok(fixture("automation-wait-without-unless"))

        slice_ = slice_by_id(doc, "send-a-reminder")
        with self.subTest("the slice is the automation with its trigger and the delay"):
            self.assertEqual({
                "id": "send-a-reminder",
                "name": "Send a reminder",
                "pattern": "automation",
                "swimlaneId": "notifications",
                "status": "created",
                "automationId": "reminder-sender",
                "triggerEventIds": ["order-rung-up"],
                "delay": {"at": "ten minutes later"},
                "readModelId": "reminder-list",
                "commandId": "send-reminder",
                "resultEventIds": ["reminder-sent"],
            }, without_scenarios(slice_))
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_a_wait_with_unless_gives_a_delay_with_the_cancelling_events(self):
        doc, _, _ = self.export_ok(fixture("flow-automation-wait"))

        slice_ = slice_by_id(doc, "send-a-reminder")
        with self.subTest("the delay holds at and cancelledByEventIds"):
            self.assertEqual({"at": "ten minutes later", "cancelledByEventIds": ["order-paid", "order-cancelled"]},
                             slice_["delay"])
        with self.subTest("the trigger is there, the slice reads its to-do list and has no schedule"):
            self.assertEqual(["order-rung-up"], slice_["triggerEventIds"])
            self.assertEqual("reminder-list", slice_["readModelId"])
            self.assertNotIn("schedule", slice_)
        with self.subTest("the automations registry and the to-do list read model are exported"):
            self.assertEqual({"reminder-sender": {"name": "Reminder sender"}}, doc["automations"])
            self.assertEqual({"reminder-list": {"name": "Reminder list", "builtFromEventIds": ["order-rung-up"]}},
                             doc["readModels"])
        with self.subTest("the description is exported"):
            self.assertEqual("An automation that waits for a payment and gives up when it arrives "
                             "or the order is cancelled.", doc["description"])
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_a_schedule_gives_a_cron_and_neither_trigger_events_nor_a_delay(self):
        doc, _, _ = self.export_ok(fixture("schedule-quoted"))

        slice_ = slice_by_id(doc, "print-the-day-report")
        with self.subTest("the slice carries the cron"):
            self.assertEqual({
                "id": "print-the-day-report",
                "name": "Print the day report",
                "pattern": "automation",
                "swimlaneId": "till",
                "status": "created",
                "automationId": "report-printer",
                "schedule": {"cron": "*/5 * * * *"},
                "commandId": "print-report",
                "resultEventIds": ["report-printed"],
            }, without_scenarios(slice_))
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_whitespace_around_and_between_the_five_cron_fields_comes_out_as_single_spaces(self):
        doc, _, raw = self.export_ok(fixture("automation-schedule-extra-whitespace"))

        slice_ = slice_by_id(doc, "sweep-the-floor")
        with self.subTest("the cron has one space between the fields and none around them"):
            self.assertEqual({"cron": "15 3 * * 1-5"}, slice_["schedule"])
        with self.subTest("no trigger events and no delay"):
            self.assertEqual(set(), {"triggerEventIds", "delay"} & set(slice_))
        with self.subTest("no tab reached the file"):
            self.assertNotIn(b"\\t", raw)
            self.assertNotIn(b"\t", raw)
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_an_automation_slice_with_a_readmodel_slot_names_it_and_one_without_does_not(self):
        doc, _, _ = self.export_ok(fixture("automation-with-readmodel-slot"))

        referenced = slice_by_id(doc, "chase-an-unpaid-order")
        defined = slice_by_id(doc, "chase-a-chased-order-again")
        with self.subTest("a readmodel slot that references a readmodel"):
            self.assertEqual({
                "id": "chase-an-unpaid-order",
                "name": "Chase an unpaid order",
                "pattern": "automation",
                "swimlaneId": "reminders",
                "status": "created",
                "automationId": "chaser",
                "triggerEventIds": ["order-rung-up"],
                "readModelId": "unpaid-orders",
                "commandId": "chase-order",
                "resultEventIds": ["order-chased"],
            }, without_scenarios(referenced))
        with self.subTest("a readmodel slot that defines one"):
            self.assertEqual({
                "id": "chase-a-chased-order-again",
                "name": "Chase a chased order again",
                "pattern": "automation",
                "swimlaneId": "reminders",
                "status": "created",
                "automationId": "second-chaser",
                "triggerEventIds": ["order-chased"],
                "readModelId": "chased-orders",
                "commandId": "chase-order-again",
                "resultEventIds": ["order-chased-again"],
            }, without_scenarios(defined))
        with self.subTest("both readmodels are in the registry"):
            self.assertEqual({
                "unpaid-orders": {"name": "Unpaid orders", "builtFromEventIds": ["order-rung-up"]},
                "chased-orders": {"name": "Chased orders", "builtFromEventIds": ["order-chased"]},
            }, doc["readModels"])
        with self.subTest("an automation slice without the slot has no readModelId"):
            plain = slice_by_id(self.export_ok(fixture("automation-schedule-extra-whitespace"))[0], "sweep-the-floor")
            self.assertNotIn("readModelId", plain)
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))


class RegistryMappingTest(ExportCase):
    def test_a_readmodel_built_from_two_streams_sits_in_the_swimlane_of_its_first_on_event(self):
        doc, _, _ = self.export_ok(fixture("readmodel-built-from-two-streams"))

        view = slice_by_id(doc, "amount-due-on-the-terminal")
        with self.subTest("the view is in payments, the stream of Order paid, which is listed first in on"):
            self.assertEqual("payments", view["swimlaneId"])
        with self.subTest("the first event the model defines is in orders, so it is not that one"):
            self.assertEqual("orders", doc["swimlanes"][0]["id"])
        with self.subTest("builtFromEventIds keeps the order of on"):
            self.assertEqual({"unpaid-orders": {"name": "Unpaid orders",
                                                "builtFromEventIds": ["order-paid", "order-rung-up"]}},
                             doc["readModels"])
        with self.subTest("the two swimlanes are in the order the events are defined"):
            self.assertEqual([{"id": "orders", "name": "Orders", "kind": "system"},
                              {"id": "payments", "name": "Payments", "kind": "system"}], doc["swimlanes"])
        with self.subTest("each screen names the actor lane of its to"):
            self.assertEqual({"till": {"name": "Till", "actorLaneId": "barista"},
                              "card-terminal": {"name": "Card terminal", "actorLaneId": "customer"}},
                             doc["screens"])
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_a_model_without_automation_slices_has_no_automations_key(self):
        doc, _, _ = self.export_ok(fixture("valid-minimal"))

        with self.subTest("exactly the registries the model fills"):
            self.assertEqual(["$schema", "actorLanes", "commands", "eventModelingSchemaVersion", "events", "id",
                              "name", "screens", "slices", "swimlanes"], sorted(doc))
        with self.subTest("the one slice maps whole"):
            self.assertEqual({
                "id": "ring-up-the-order",
                "name": "Ring up the order",
                "pattern": "stateChange",
                "swimlaneId": "orders",
                "status": "created",
                "screenId": "till",
                "commandId": "ring-up-order",
                "eventIds": ["order-rung-up"],
            }, without_scenarios(doc["slices"][0]))
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))


class NamesMappingTest(ExportCase):
    def test_non_ascii_and_emoji_names_give_the_ids_of_rule_r4_and_keep_their_names(self):
        doc, _, _ = self.export_ok(fixture("names-with-emoji-and-eszett"))

        with self.subTest("the title gives the document id and keeps the name"):
            self.assertEqual(("strasse-cafe", "Straße ☕ café"), (doc["id"], doc["name"]))
            self.assertEqual("Café 🎉 für Gäste", doc["description"])
        with self.subTest("the stream, the actor, the screen, the command and the event"):
            self.assertEqual([{"id": "zahlung", "name": "Zahlung ⚡", "kind": "system"}], doc["swimlanes"])
            self.assertEqual({"gast": {"name": "Gäst 🙂"}}, doc["actorLanes"])
            self.assertEqual({"cafe": {"name": "Café 🎉", "actorLaneId": "gast"}}, doc["screens"])
            self.assertEqual({"naive-brew": {"name": "🎉 Naïve brew"}}, doc["commands"])
            self.assertEqual({"strasse-sent": {"name": "Straße 🚚 sent", "swimlaneId": "zahlung"}}, doc["events"])
        with self.subTest("the slice and its scenario, whose data keeps its characters"):
            slice_ = doc["slices"][0]
            self.assertEqual(("brew-coffee", "Brew ☕ coffee"), (slice_["id"], slice_["name"]))
            self.assertEqual({
                "id": "brew-coffee-a-is-brewed",
                "name": "A ☕ is brewed",
                "kind": "stateChange",
                "given": [],
                "when": {"commandId": "naive-brew", "data": {"drink": "Crème brûlée 🍮"}},
                "then": {"events": [{"eventId": "strasse-sent"}]},
            }, slice_["scenarios"][0])
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_the_file_is_utf_8_with_the_real_characters_and_no_escapes(self):
        _, _, raw = self.export_ok(fixture("names-with-emoji-and-eszett"))

        text = raw.decode("utf-8")
        with self.subTest("the names are in the file as the characters"):
            for name in ("Straße ☕ café", "Café 🎉 für Gäste", "Gäst 🙂", "🎉 Naïve brew", "Crème brûlée 🍮"):
                self.assertIn(name, text)
        with self.subTest("the file holds no \\u escape and no byte outside UTF-8"):
            self.assertNotIn("\\u", text)
        with self.subTest("the characters are encoded as UTF-8 bytes"):
            self.assertIn("Straße ☕ café".encode("utf-8"), raw)

    def test_a_lone_surrogate_in_a_name_is_written_as_its_escape_so_the_file_stays_valid_utf_8(self):
        doc, _, raw = self.export_ok(fixture("name-with-lone-surrogate"))

        with self.subTest("the file decodes as UTF-8 and holds the escape"):
            self.assertIn("Smile \\ud83d", raw.decode("utf-8"))
        with self.subTest("read back, the name is the title as written"):
            self.assertEqual("Smile \ud83d", doc["name"])
            self.assertEqual("smile", doc["id"])
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_a_title_that_yaml_one_one_reads_as_a_boolean_stays_text_in_name_and_id(self):
        for fixture_name, name, ident in (("title-on", "on", "on"), ("title-yes", "Yes", "yes")):
            doc, _, _ = self.export_ok(fixture(fixture_name))
            with self.subTest(f"{name}: the name is the text and the id is its id"):
                self.assertEqual((name, ident), (doc["name"], doc["id"]))
                self.assertIsInstance(doc["name"], str)
            with self.subTest(f"{name}: the document is valid against the pinned schema"):
                self.assertEqual([], schema_errors(doc))


# ----------------------------------------------------------------------------- refusals


class RefusedModelTest(ExportCase):
    def assert_refused_like_the_validator(self, source, *arguments):
        """Export a copy of source beside nothing else and compare the refusal with validate.py's."""
        model_path = self.copy_model(source)
        validated = run_validate(model_path, *arguments)
        out = self.fresh_subdir("out") / "elsewhere.json"

        by_default = run_export(model_path, *arguments)
        explicit = run_export(model_path, *arguments, "-o", out)

        with self.subTest("the validator itself refuses the model"):
            self.assertEqual(1, validated.returncode, validated.stdout)
            self.assertTrue(validated.lines)
        for label, run in (("no -o", by_default), ("-o", explicit)):
            with self.subTest(f"{label}: exit status is 1"):
                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
            with self.subTest(f"{label}: stdout is the validator's own finding lines"):
                self.assertEqual(validated.lines, run.lines)
            with self.subTest(f"{label}: nothing on stderr"):
                self.assertEqual("", run.stderr)
        with self.subTest("nothing is written at -o and no default-named file appears beside the model"):
            self.assertFalse(out.exists())
            self.assertEqual(["model.eventmodel.yml"], listing(model_path.parent))
        return validated

    def test_models_with_findings_are_refused_with_the_validators_lines_and_write_nothing(self):
        cases = {
            "R5 unknown readmodel": (fixture("r5-unknown-readmodel"), ()),
            "R1 stray key": (fixture("r1-stray-key"), ()),
            "R6 no events": (fixture("r6-no-events"), ()),
            "many findings in one run": (fixture("many-violations"), ()),
            "R10 unknown sentence number": (fixture("r10-unknown-number"), ("--stories", STORIES / "coffee")),
            "R10 with the stories left out": (fixture("step-order-coffee"), ()),
            "a YAML loader finding": (fixture("duplicate-key"), ()),
        }
        for label, (source, arguments) in cases.items():
            with self.subTest(label):
                self.assert_refused_like_the_validator(source, *arguments)

    def test_a_model_with_todo_placeholders_is_refused_with_one_r11_finding_per_placeholder(self):
        validated = self.assert_refused_like_the_validator(fixture("r11-three-placeholders"))

        with self.subTest("three findings, each an R11"):
            self.assertEqual(3, len(validated.lines))
            self.assertTrue(all(line.endswith("[R11]") for line in validated.lines), validated.lines)

    def test_a_skeleton_from_from_story_is_refused_with_r11_findings_and_with_r10_findings_beside_the_wrong_story(self):
        story_dir = self.subdir("story")
        shutil.copy(COFFEE_STORY, story_dir / COFFEE_STORY.name)
        made = run_script(FROM_STORY, story_dir / COFFEE_STORY.name)
        skeleton = story_dir / "coffee-order.eventmodel.yml"
        self.assertEqual((0, True), (made.returncode, skeleton.is_file()), made.stdout + made.stderr)
        slices = int(re.search(r"(\d+) slices", made.stdout).group(1))

        with self.subTest("from_story wrote a skeleton with slices"):
            self.assertGreaterEqual(slices, 1)
        with_story = self.assert_refused_like_the_validator(skeleton, "--stories", story_dir)
        with self.subTest("with its story the findings are R11 only, three placeholders per slice"):
            self.assertEqual(3 * slices, len(with_story.lines))
            self.assertTrue(all(line.endswith("[R11]") for line in with_story.lines), with_story.lines)
        wrong_story = self.assert_refused_like_the_validator(skeleton, "--stories", STORIES / "implicit")
        with self.subTest("with a directory that lacks its story the same file also gets R10 findings"):
            self.assertEqual({"R10", "R11"}, {line.rsplit("[", 1)[1][:-1] for line in wrong_story.lines})

    def test_a_model_that_cannot_be_read_exits_2_and_writes_nothing(self):
        beside = self.subdir("beside")
        missing = beside / "absent.eventmodel.yml"
        garbled = beside / "garbled.eventmodel.yml"
        garbled.write_bytes(b"eventmodel: 1\ntitle: \xff\xfe broken\n")

        for label, path in (("a path that does not exist", missing), ("bytes that are not UTF-8", garbled)):
            run = run_export(path)
            with self.subTest(f"{label}: exit status 2 with the path and a reason on stderr"):
                self.assertEqual(2, run.returncode, run.stdout + run.stderr)
                self.assertTrue(run.stderr.startswith(f"{path}: cannot read"), run.stderr)
            with self.subTest(f"{label}: nothing on stdout and nothing written"):
                self.assertEqual("", run.stdout)
                self.assertEqual(["garbled.eventmodel.yml"], listing(beside))


# ----------------------------------------------------------------------------- a schema failure


class SchemaFailureTest(ExportCase):
    """No valid model gives an invalid document unless the mapping has a bug, so the schema is made stricter
    in a copy of the whole tree and export.py runs from there, reading it the way it reads the real one."""

    def build_tree(self, strict):
        root = self.subdir("tree")
        base = root / "event-model"
        shutil.copytree(HERE, base / "scripts",
                        ignore=shutil.ignore_patterns("fixtures", "__pycache__", "*.pyc", "test_*.py"))
        shutil.copytree(SCHEMA_DIR, base / "references" / "eventmodelschema")
        if strict:
            path = base / "references" / "eventmodelschema" / "eventmodeling.schema.json"
            schema = json.loads(path.read_text(encoding="utf-8"))
            schema["$defs"]["slice"]["required"] = ["approvedBy"]
            path.write_text(json.dumps(schema), encoding="utf-8")
        return base / "scripts" / "export.py"

    def test_a_document_that_breaks_the_pinned_schema_exits_1_and_writes_nothing(self):
        script = self.build_tree(strict=True)
        beside = self.subdir("beside")
        source = self.copy_model(fixture("valid-minimal"), beside)
        out = self.tmp / "elsewhere.json"

        by_default = run_script(script, source)
        explicit = run_script(script, source, "-o", out)

        for label, run in (("no -o", by_default), ("-o", explicit)):
            with self.subTest(f"{label}: exit status is 1"):
                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
            with self.subTest(f"{label}: stderr says the document breaks the pinned schema and names the property"):
                self.assertIn("the document breaks the pinned schema", run.stderr)
                self.assertIn("approvedBy", run.stderr)
                self.assertIn("$.slices[0]", run.stderr)
            with self.subTest(f"{label}: stdout is empty and there is no traceback"):
                self.assertEqual("", run.stdout)
                self.assertNotIn("Traceback", run.stderr)
        with self.subTest("nothing is written at -o or beside the model"):
            self.assertFalse(out.exists())
            self.assertEqual(["model.eventmodel.yml"], listing(beside))

    def test_the_same_tree_with_the_schema_unchanged_exports_the_same_model(self):
        script = self.build_tree(strict=False)
        source = self.copy_model(fixture("valid-minimal"))
        out = self.tmp / "elsewhere.json"

        run = run_script(script, source, "-o", out)

        with self.subTest("exit status is 0"):
            self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout + run.stderr)
        with self.subTest("the file equals what the real tree writes"):
            real = self.tmp / "real.json"
            self.assertEqual(0, run_export(source, "-o", real).returncode)
            self.assertEqual(real.read_bytes(), out.read_bytes())


# ----------------------------------------------------------------------------- interpreters


class HelpTest(ExportCase):
    def assert_help(self, run):
        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the usage line"):
            self.assertIn("usage: export.py", run.stdout)
            self.assertIn("--stories DIR", run.stdout)
            self.assertIn("-o OUT", run.stdout)
        with self.subTest("the exit codes"):
            self.assertIn("exit codes:", run.stdout)
            self.assertIn("findings, a schema failure, or a bad command line", run.stdout)
        with self.subTest("the interpreter note names PyYAML, jsonschema and EVENT_MODEL_PYTHON"):
            self.assertIn("PyYAML and jsonschema are needed", run.stdout)
            self.assertIn("EVENT_MODEL_PYTHON", run.stdout)
        with self.subTest("it did not reach the UNSUPPORTED line and left stderr empty"):
            self.assertNotIn("UNSUPPORTED", run.stdout)
            self.assertEqual("", run.stderr)

    def test_help_under_the_interpreter_with_pyyaml_and_jsonschema(self):
        self.assert_help(run_export("--help"))

    def test_help_under_the_system_python_that_lacks_pyyaml(self):
        python, reason = system_python_without_yaml()
        if python is None:
            self.skipTest(reason)
        env = child_env()
        env.pop("PYTHONPATH", None)
        env.pop("EVENT_MODEL_PYTHON")

        self.assert_help(run_export("--help", python=python, env=env))

    def test_help_works_without_site_packages_even_when_the_relaunch_is_spent(self):
        env = child_env(**{model.RELAUNCH_GUARD: "1"})
        env.pop("PYTHONPATH", None)

        self.assert_help(run_export("--help", flags=("-S",), env=env))


class WithoutAnInterpreterTest(ExportCase):
    def test_no_interpreter_with_pyyaml_exits_2_with_the_unsupported_line_naming_the_variable(self):
        python, reason = system_python_without_yaml()
        if python is None:
            self.skipTest(reason)
        env = child_env(PATH=BARE_PATH)
        env.pop("PYTHONPATH", None)
        env.pop("EVENT_MODEL_PYTHON")
        found = interpreter_with_yaml_on_the_launchers_path(env)
        if found is not None:
            self.skipTest(f"{found} has PyYAML, so the launcher would find an interpreter and this machine "
                          "cannot stand in for one with none")
        beside = self.subdir("beside")
        source = self.copy_model(EXAMPLE, beside)
        out = self.tmp / "elsewhere.json"

        run = run_export(source, "-o", out, python=python, env=env)

        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        with self.subTest("stdout is one UNSUPPORTED line naming EVENT_MODEL_PYTHON"):
            self.assertEqual(1, len(run.lines), run.stdout)
            self.assertTrue(run.lines[0].startswith("UNSUPPORTED:"), run.lines[0])
            self.assertIn("EVENT_MODEL_PYTHON", run.lines[0])
        with self.subTest("no traceback anywhere"):
            self.assertNotIn("Traceback", run.stdout + run.stderr)
        with self.subTest("nothing is written at -o or beside the model"):
            self.assertFalse(out.exists())
            self.assertEqual(["model.eventmodel.yml"], listing(beside))


class WithoutJsonschemaTest(ExportCase):
    """An interpreter with PyYAML and no jsonschema, made with real wiring. A package named jsonschema whose
    import raises ImportError sits first on PYTHONPATH, which the relaunched child inherits, so the import
    fails in the first run and in the run the launcher starts."""

    def shadowed_env(self, **extra):
        shadow = self.fresh_subdir("shadow")
        (shadow / "jsonschema").mkdir()
        (shadow / "jsonschema" / "__init__.py").write_text("raise ImportError('jsonschema is hidden')\n",
                                                           encoding="utf-8")
        inherited = os.environ.get("PYTHONPATH")
        return child_env(PYTHONPATH=os.pathsep.join(filter(None, [str(shadow), inherited])), **extra)

    def assert_unsupported_and_nothing_written(self, run, beside, out):
        with self.subTest("exit status is 2"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
        with self.subTest("stdout is one UNSUPPORTED line naming EVENT_MODEL_PYTHON and jsonschema"):
            self.assertEqual(1, len(run.lines), run.stdout)
            self.assertTrue(run.lines[0].startswith("UNSUPPORTED:"), run.lines[0])
            self.assertIn("EVENT_MODEL_PYTHON", run.lines[0])
            self.assertIn("jsonschema", run.lines[0])
        with self.subTest("no traceback anywhere"):
            self.assertNotIn("Traceback", run.stdout + run.stderr)
        with self.subTest("nothing is written at -o or beside the model"):
            self.assertFalse(out.exists())
            self.assertEqual(["model.eventmodel.yml"], listing(beside))

    def prepare(self):
        beside = self.subdir("beside")
        return beside, self.copy_model(EXAMPLE, beside), self.tmp / "elsewhere.json"

    def test_the_shadow_really_hides_jsonschema_from_the_interpreter(self):
        probe = subprocess.run([sys.executable, "-c", "import yaml; import jsonschema"], capture_output=True,
                               text=True, env=self.shadowed_env(), timeout=60)

        self.assertNotEqual(0, probe.returncode)
        self.assertIn("jsonschema is hidden", probe.stderr)

    def test_a_missing_jsonschema_exits_2_with_the_unsupported_line_after_the_one_relaunch(self):
        beside, source, out = self.prepare()

        run = run_export(source, "-o", out, env=self.shadowed_env())

        self.assert_unsupported_and_nothing_written(run, beside, out)

    def test_a_missing_jsonschema_with_the_relaunch_already_spent_exits_2_with_the_same_line(self):
        beside, source, out = self.prepare()

        run = run_export(source, "-o", out, env=self.shadowed_env(**{model.RELAUNCH_GUARD: "1"}))

        self.assert_unsupported_and_nothing_written(run, beside, out)

    def test_both_paths_print_the_same_line(self):
        _, source, out = self.prepare()

        relaunched = run_export(source, "-o", out, env=self.shadowed_env())
        spent = run_export(source, "-o", out, env=self.shadowed_env(**{model.RELAUNCH_GUARD: "1"}))

        self.assertEqual(relaunched.lines, spent.lines)


# ----------------------------------------------------------------------------- output handling


class OutputHandlingTest(ExportCase):
    def test_the_default_output_is_the_stem_with_eventmodel_json_beside_the_model(self):
        beside = self.subdir("beside")
        source = self.copy_model(EXAMPLE, beside, "shop.eventmodel.yml")
        other = self.subdir("elsewhere")

        run = run_export(source, "--stories", EXAMPLE_STORIES, env=child_env())

        with self.subTest("exit status is 0 and stdout names the file beside the model"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
            self.assertEqual([f"wrote: {beside / 'shop.eventmodel.json'}: 5 slices, 3 swimlanes"], run.lines)
        with self.subTest("the directory holds the model and the JSON and no temporary file"):
            self.assertEqual(["shop.eventmodel.json", "shop.eventmodel.yml"], listing(beside))
        with self.subTest("the file is a valid document"):
            doc = json.loads((beside / "shop.eventmodel.json").read_text(encoding="utf-8"))
            self.assertEqual([], schema_errors(doc))
        with self.subTest("nothing was written anywhere else"):
            self.assertEqual([], listing(other))

    def test_a_model_named_with_the_yaml_suffix_gives_the_same_stem_with_eventmodel_json(self):
        beside = self.subdir("beside")
        source = self.copy_model(fixture("valid-minimal"), beside, "shop.eventmodel.yaml")

        run = run_export(source)

        self.assertEqual((0, ["shop.eventmodel.json", "shop.eventmodel.yaml"]),
                         (run.returncode, listing(beside)), run.stdout + run.stderr)

    def test_the_default_story_directory_is_the_one_holding_the_model(self):
        beside = self.subdir("beside")
        source = self.copy_model(fixture("step-order-coffee"), beside)
        shutil.copy(STORIES / "coffee" / "order-coffee.story.json", beside)

        run = run_export(source)

        self.assertEqual((0, "", ["model.eventmodel.json", "model.eventmodel.yml", "order-coffee.story.json"]),
                         (run.returncode, run.stderr, listing(beside)), run.stdout)

    def test_stories_names_the_directory_the_steps_are_looked_up_in(self):
        beside = self.subdir("beside")
        source = self.copy_model(fixture("step-order-coffee"), beside)

        refused = run_export(source)
        accepted = run_export(source, "--stories", STORIES / "coffee")

        with self.subTest("without the story the model is refused with an R10 finding"):
            self.assertEqual(1, refused.returncode)
            self.assertTrue(refused.lines[0].endswith("[R10]"), refused.stdout)
        with self.subTest("with --stories it is exported"):
            self.assertEqual((0, True), (accepted.returncode, (beside / "model.eventmodel.json").is_file()),
                             accepted.stdout + accepted.stderr)

    def test_an_existing_output_file_is_replaced(self):
        beside = self.subdir("beside")
        source = self.copy_model(fixture("valid-minimal"), beside)
        out = beside / "model.eventmodel.json"
        out.write_text("{\"stale\": true}\n", encoding="utf-8")

        run = run_export(source)

        with self.subTest("exit status is 0"):
            self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        with self.subTest("the old content is gone and the new one is a valid document"):
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertNotIn("stale", doc)
            self.assertEqual([], schema_errors(doc))
        with self.subTest("no temporary file is left"):
            self.assertEqual(["model.eventmodel.json", "model.eventmodel.yml"], listing(beside))

    def test_an_output_in_a_directory_that_does_not_exist_exits_2_and_writes_nothing(self):
        beside = self.subdir("beside")
        source = self.copy_model(fixture("valid-minimal"), beside)
        out = self.tmp / "missing" / "out.json"

        run = run_export(source, "-o", out)

        with self.subTest("exit status is 2 and stderr names the file and says it cannot write"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
            self.assertTrue(run.stderr.startswith(f"{out}: cannot write"), run.stderr)
        with self.subTest("nothing was created, neither the directory nor a default-named file"):
            self.assertFalse(out.parent.exists())
            self.assertEqual(["model.eventmodel.yml"], listing(beside))
        with self.subTest("no traceback"):
            self.assertNotIn("Traceback", run.stderr)

    def test_an_output_that_is_a_directory_exits_2_and_leaves_no_temporary_file(self):
        source = self.copy_model(fixture("valid-minimal"))
        target = self.subdir("target")

        run = run_export(source, "-o", target)

        with self.subTest("exit status is 2 and stderr says it cannot write"):
            self.assertEqual(2, run.returncode, run.stdout + run.stderr)
            self.assertTrue(run.stderr.startswith(f"{target}: cannot write"), run.stderr)
        with self.subTest("the directory is untouched and no temporary file stands beside it"):
            self.assertEqual([], listing(target))
            self.assertEqual([source.parent.name, "target"], listing(self.tmp))

    def test_an_output_equal_to_the_model_exits_1_and_leaves_the_model_intact(self):
        beside = self.subdir("beside")
        source = self.copy_model(fixture("valid-minimal"), beside)
        before = source.read_bytes()

        for label, spelling in (("the same path", source), ("another spelling of it", beside / ".." / "beside" / source.name)):
            run = run_export(source, "-o", spelling)
            with self.subTest(f"{label}: exit status is 1 and stderr refuses to overwrite the model"):
                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
                self.assertIn("refusing to overwrite the model", run.stderr)
            with self.subTest(f"{label}: the model is byte for byte what it was and nothing else appeared"):
                self.assertEqual(before, source.read_bytes())
                self.assertEqual(["model.eventmodel.yml"], listing(beside))

    def test_an_output_that_is_a_symlink_exits_2_and_the_target_is_untouched(self):
        beside = self.subdir("beside")
        source = self.copy_model(fixture("valid-minimal"), beside)
        target = self.tmp / "precious.txt"
        target.write_text("keep me\n", encoding="utf-8")
        link = beside / "link.json"
        link.symlink_to(target)
        dangling = beside / "dangling.json"
        dangling.symlink_to(self.tmp / "never-created.txt")

        for label, path in (("a link to a file", link), ("a dangling link", dangling)):
            run = run_export(source, "-o", path)
            with self.subTest(f"{label}: exit status is 2 and stderr refuses to write through a symbolic link"):
                self.assertEqual(2, run.returncode, run.stdout + run.stderr)
                self.assertIn("refusing to write through a symbolic link", run.stderr)
        with self.subTest("the target keeps its content and nothing was created behind the dangling link"):
            self.assertEqual("keep me\n", target.read_text(encoding="utf-8"))
            self.assertFalse((self.tmp / "never-created.txt").exists())
        with self.subTest("both links are still links and no temporary file was left"):
            self.assertTrue(link.is_symlink() and dangling.is_symlink())
            self.assertEqual(["dangling.json", "link.json", "model.eventmodel.yml"], listing(beside))

    def test_a_bad_command_line_exits_1_with_the_usage_on_stderr(self):
        cases = {
            "no model": (),
            "an unknown option": ("--bogus", fixture("valid-minimal")),
            "-o without a value": (fixture("valid-minimal"), "-o"),
            "two models": (fixture("valid-minimal"), fixture("title-on")),
        }
        for label, arguments in cases.items():
            run = run_export(*arguments)
            with self.subTest(f"{label}: exit status is 1"):
                self.assertEqual(1, run.returncode, run.stdout + run.stderr)
            with self.subTest(f"{label}: the usage and an error line are on stderr and stdout is empty"):
                self.assertIn("usage: export.py", run.stderr)
                self.assertIn("export.py: error:", run.stderr)
                self.assertEqual("", run.stdout)


# ----------------------------------------------------------------------------- the pinned schema copy


class PinnedSchemaTest(unittest.TestCase):
    def readme(self):
        return SCHEMA_README.read_text(encoding="utf-8")

    def test_the_schema_file_is_the_one_the_readme_pins(self):
        digests = re.findall(r"\b[0-9a-f]{64}\b", self.readme())
        raw = SCHEMA_FILE.read_bytes()

        with self.subTest("the README holds exactly one sha256"):
            self.assertEqual(1, len(digests), digests)
        with self.subTest("the sha256 of the file equals it"):
            self.assertEqual(digests[0], hashlib.sha256(raw).hexdigest())
        with self.subTest("the size of the file equals the size the README states"):
            stated = re.search(r"\| Size \| (\d+) bytes \|", self.readme())
            self.assertTrue(stated)
            self.assertEqual(int(stated.group(1)), len(raw))

    def test_the_readme_names_the_upstream_commit(self):
        self.assertIn(PINNED_COMMIT, self.readme())

    def test_the_readme_states_the_missing_upstream_license(self):
        self.assertIn("license", self.readme().lower())

    def test_the_pinned_file_is_a_draft_2020_12_schema_that_is_itself_valid(self):
        schema = pinned_schema()

        with self.subTest("the dialect"):
            self.assertEqual("https://json-schema.org/draft/2020-12/schema", schema["$schema"])
        with self.subTest("the metaschema accepts it"):
            jsonschema.Draft202012Validator.check_schema(schema)


class FlowsMappingTest(ExportCase):
    """A `flows` model is one document, each flow a chapter and each slice naming its chapter."""

    def test_the_document_is_the_model_with_one_chapter_per_flow_in_file_order(self):
        doc, _, _ = self.export_ok(fixture("flows-two"))

        with self.subTest("the document is named after the model, not after a flow"):
            self.assertEqual(("order-coffee", "Order coffee"), (doc["id"], doc["name"]))
        with self.subTest("chapters are the flows in file order, a description only where the flow has one"):
            self.assertEqual([("pay-at-the-counter", {"name": "Pay at the counter",
                                                      "description": "The order is rung up, paid and printed."}),
                              ("card-declined", {"name": "Card declined"})], list(doc["chapters"].items()))
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))

    def test_every_slice_names_the_chapter_of_its_flow_and_the_slices_keep_file_order(self):
        doc, _, _ = self.export_ok(fixture("flows-two"))

        self.assertEqual([("ring-up-the-order", "pay-at-the-counter"),
                          ("amount-due-on-the-terminal", "pay-at-the-counter"),
                          ("pay-by-card", "pay-at-the-counter"),
                          ("print-the-receipt", "pay-at-the-counter"),
                          ("decline-the-card", "card-declined"),
                          ("ask-for-another-card", "card-declined"),
                          ("declined-on-the-terminal", "card-declined")],
                         [(s["id"], s["chapterId"]) for s in doc["slices"]])

    def test_swimlanes_and_actor_lanes_stay_file_wide_though_a_picture_draws_per_flow(self):
        doc, out, _ = self.export_ok(fixture("flows-two"))

        with self.subTest("the Barista lane belongs to the first flow only and is still an actor lane"):
            self.assertEqual({"barista", "customer"}, set(doc["actorLanes"]))
        with self.subTest("both streams are swimlanes"):
            self.assertEqual(["orders", "payments"], [lane["id"] for lane in doc["swimlanes"]])
        with self.subTest("one document and one wrote line count every slice"):
            run = run_export(fixture("flows-two"), "-o", out)
            self.assertEqual([f"wrote: {out}: 7 slices, 2 swimlanes"], run.lines)

    def test_a_slices_model_has_no_chapters_and_no_chapter_id(self):
        for path, arguments in ((EXAMPLE, ("--stories", str(EXAMPLE_STORIES))), (fixture("valid-minimal"), ())):
            with self.subTest(path.name):
                doc, _, _ = self.export_ok(path, *arguments)

                self.assertNotIn("chapters", doc)
                self.assertEqual([], [s["id"] for s in doc["slices"] if "chapterId" in s])


# ----------------------------------------------------------------------------- --steps


PARKING_MODEL = FIXTURES / "workshop" / "book-a-parking-space.eventmodel.yml"
PARKING_STEPS = FIXTURES / "workshop" / "book-a-parking-space.steps.json"


class WorkshopStepsExportTest(ExportCase):
    """`export.py --steps FILE` looks the story steps up in the workshop's JSON list, no story files needed."""

    def steps_file(self, text=None, directory=None):
        path = (directory or self.fresh_subdir("steps")) / "steps.json"
        path.write_text(PARKING_STEPS.read_text(encoding="utf-8") if text is None else text, encoding="utf-8")
        return path

    def test_a_workshop_model_exports_with_its_steps_file_and_no_story_file_beside_it(self):
        beside = self.copy_model(PARKING_MODEL, name="parking.eventmodel.yml")

        doc, out, _ = self.export_ok(beside, "--steps", PARKING_STEPS)

        with self.subTest("the document has the model's id, name and slices in file order"):
            self.assertEqual(("book-a-parking-space", "Book a parking space"), (doc["id"], doc["name"]))
            self.assertEqual(["book-a-space", "show-the-booking", "remind-about-the-booking", "cancel-the-booking"],
                             [s["id"] for s in doc["slices"]])
        with self.subTest("the document is valid against the pinned schema"):
            self.assertEqual([], schema_errors(doc))
        with self.subTest("no story file was needed beside the model"):
            self.assertEqual(["parking.eventmodel.yml"], listing(beside.parent))

    def test_the_default_out_is_the_json_beside_the_model(self):
        beside = self.copy_model(PARKING_MODEL, name="parking.eventmodel.yml")

        run = run_export(beside, "--steps", PARKING_STEPS)

        self.assertEqual((0, ""), (run.returncode, run.stderr), run.stdout)
        self.assertEqual(["parking.eventmodel.json", "parking.eventmodel.yml"], listing(beside.parent))

    def test_a_slice_without_a_step_is_refused_with_the_validators_lines_and_nothing_is_written(self):
        text = PARKING_MODEL.read_text(encoding="utf-8").replace(
            "    step: {board: Book a parking space, n: 3}\n", "")
        beside = self.fresh_subdir("beside")
        path = beside / "model.eventmodel.yml"
        path.write_text(text, encoding="utf-8")
        out = self.fresh_subdir("out") / "elsewhere.json"
        validated = run_validate(path, "--steps", PARKING_STEPS)

        by_default = run_export(path, "--steps", PARKING_STEPS)
        explicit = run_export(path, "--steps", PARKING_STEPS, "-o", out)

        with self.subTest("the validator itself reports the slice under R10"):
            self.assertEqual(1, validated.returncode, validated.stdout)
            self.assertEqual(1, len(validated.lines))
            self.assertIn("`Show the booking`", validated.lines[0])
            self.assertTrue(validated.lines[0].endswith("[R10]"))
        for label, run in (("no -o", by_default), ("-o", explicit)):
            with self.subTest(f"{label}: exit status 1, the validator's lines, nothing on stderr"):
                self.assertEqual((1, validated.lines, ""), (run.returncode, run.lines, run.stderr))
        with self.subTest("nothing is written at -o or beside the model"):
            self.assertFalse(out.exists())
            self.assertEqual(["model.eventmodel.yml"], listing(beside))

    def test_the_same_model_without_a_step_on_any_slice_exports_without_the_flag(self):
        text = re.sub(r"    step: \{board: [^\n]*\n", "", PARKING_MODEL.read_text(encoding="utf-8"))
        path = self.fresh_subdir("beside") / "model.eventmodel.yml"
        path.write_text(text, encoding="utf-8")

        doc, _, _ = self.export_ok(path)

        self.assertEqual([], schema_errors(doc))

    def test_steps_together_with_stories_is_a_bad_command_line_that_writes_nothing(self):
        beside = self.copy_model(PARKING_MODEL)
        out = self.fresh_subdir("out") / "o.json"

        run = run_export(beside, "--steps", PARKING_STEPS, "--stories", STORIES / "coffee", "-o", out)

        self.assertEqual((1, ""), (run.returncode, run.stdout))
        self.assertIn("--steps", run.stderr)
        self.assertFalse(out.exists())
        self.assertEqual(["model.eventmodel.yml"], listing(beside.parent))

    def test_an_empty_steps_path_is_an_unreadable_file_and_writes_nothing(self):
        beside = self.copy_model(PARKING_MODEL)
        out = self.fresh_subdir("out") / "o.json"

        run = run_export(beside, "--steps", "", "-o", out)

        self.assertEqual((2, ""), (run.returncode, run.stdout))
        self.assertIn("cannot read", run.stderr)
        self.assertFalse(out.exists())
        self.assertEqual(["model.eventmodel.yml"], listing(beside.parent))

    def test_a_malformed_or_missing_steps_file_exits_2_and_writes_nothing(self):
        beside = self.copy_model(PARKING_MODEL)
        bad = {"not JSON": "{", "not a list": "{}",
               "an entry without key": json.dumps([{"title": "T", "sentences": []}]),
               "a sentence with n of 0": json.dumps([{"title": "T", "key": "t", "sentences": [{"n": 0, "text": "x"}]}]),
               "a sentence with n a bool": json.dumps([{"title": "T", "key": "t",
                                                        "sentences": [{"n": True, "text": "x"}]}]),
               "a sentence with text not a string": json.dumps([{"title": "T", "key": "t",
                                                                  "sentences": [{"n": 1, "text": 7}]}])}
        for label, text in bad.items():
            with self.subTest(label):
                out = self.fresh_subdir("out") / "o.json"
                steps = self.steps_file(text)

                run = run_export(beside, "--steps", steps, "-o", out)

                self.assertEqual((2, ""), (run.returncode, run.stdout))
                self.assertIn(f"{steps}: cannot read", run.stderr)
                self.assertFalse(out.exists())
        with self.subTest("missing file"):
            out = self.fresh_subdir("out") / "o.json"
            run = run_export(beside, "--steps", self.tmp / "missing.json", "-o", out)
            self.assertEqual((2, ""), (run.returncode, run.stdout))
            self.assertFalse(out.exists())
        self.assertEqual(["model.eventmodel.yml"], listing(beside.parent))


if __name__ == "__main__":
    unittest.main()
