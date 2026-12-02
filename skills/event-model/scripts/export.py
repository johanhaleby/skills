#!/usr/bin/env python3
"""Export an event model as eventmodelschema JSON, checked against the bundled schema before it is written."""
import argparse
import json
import os
import re
import sys
from pathlib import Path

import model
from validate import Parser, add_steps_argument, steps_from

SCHEMA = Path(__file__).resolve().parents[1] / "references" / "eventmodelschema" / "eventmodeling.schema.json"
UNSUPPORTED = ("UNSUPPORTED: export checks its document with jsonschema and no interpreter here has it. "
               "Set EVENT_MODEL_PYTHON to one that can import yaml and jsonschema.")

EPILOG = """\
Writes <stem>.eventmodel.json beside MODEL (order-coffee.eventmodel.yml gives
order-coffee.eventmodel.json), or at -o OUT, replacing a file already there. MODEL is validated
first with the rules R1 to R14. An invalid model prints the validator's findings, writes nothing
and exits 1.

The document follows the eventmodelschema copy kept in references/eventmodelschema/ and is
checked against it with jsonschema before it is written. A failure there is a bug in this
mapping and not in the model, so it prints the schema's complaints, writes nothing and exits 1.
The README beside the schema holds the mapping and what is not exported.

Story steps (`step: {board, n}`) are looked up among *.story.json in --stories, by default
the directory holding MODEL. With --steps FILE they are looked up in the workshop's JSON list of
stories instead, as validate.py reads it, and every slice must carry a `step`.

PyYAML and jsonschema are needed. Without them here, the script relaunches once through
scripts/run_with_yaml.py, which tries EVENT_MODEL_PYTHON first.

exit codes:
  0  written
  1  findings, a schema failure, or a bad command line
  2  MODEL, the --steps file or the schema cannot be read, OUT cannot be written, or no interpreter has PyYAML
     and jsonschema
"""


def ensure_jsonschema(argv):
    """The jsonschema module, relaunching once through the launcher when this interpreter lacks it."""
    try:
        import jsonschema
        return jsonschema
    except ImportError:
        pass
    if os.environ.get(model.RELAUNCH_GUARD) == "1" or not model.LAUNCHER.is_file():
        print(UNSUPPORTED)
        sys.exit(2)
    sys.stdout.flush()
    sys.stderr.flush()
    os.environ[model.RELAUNCH_GUARD] = "1"
    os.execv(sys.executable, [sys.executable, str(model.LAUNCHER), os.path.realpath(__file__), *argv])


# ----------------------------------------------------------------------------- mapping


def name_of(slot):
    return slot["name"] if isinstance(slot, dict) else slot


class Export:
    def __init__(self, parsed, schema):
        self.parsed = parsed
        self.schema = schema
        self.elements = parsed.elements
        self.field_types = schema["$defs"]["fieldType"]["enum"]

    def stream(self, event):
        return self.elements["event"][event]["stream"]

    def event_ref(self, entry):
        """An event entry, a name or a one-key map from the name to its data."""
        if isinstance(entry, dict):
            (name, data), = entry.items()
            return {"eventId": model.ident(name), "data": data}
        return {"eventId": model.ident(entry)}

    def with_fields(self, out, element):
        """out with the element's `fields` added when it has them. The schema's field allows no `generated`."""
        if "fields" in element:
            out["fields"] = [self.field(f) for f in element["fields"]]
        return out

    def field(self, field):
        out = {"name": field["name"], "type": field["type"] if field["type"] in self.field_types else "custom"}
        if "optional" in field:
            out["optional"] = field["optional"]
        if "list" in field:
            out["cardinality"] = "list" if field["list"] else "single"
        return out

    def document(self):
        """The document of the whole model, each flow of a `flows` model a chapter."""
        parsed = self.parsed
        lanes = parsed.lanes()
        doc = {
            "$schema": self.schema["$id"],
            "eventModelingSchemaVersion": self.schema["properties"]["eventModelingSchemaVersion"]["default"],
            "id": model.ident(parsed.title),
            "name": parsed.title,
        }
        if parsed.description is not None:
            doc["description"] = parsed.description
        doc["swimlanes"] = [{"id": model.ident(lane.name), "name": lane.name, "kind": "system"}
                            for lane in lanes if lane.kind == "stream"]
        registries = {
            "actorLanes": {model.ident(lane.name): {"name": lane.name} for lane in lanes if lane.kind == "actor"},
            "events": {model.ident(name): self.with_fields({"name": name, "swimlaneId": model.ident(e["stream"])}, e)
                       for name, e in self.elements["event"].items()},
            "commands": {model.ident(name): self.with_fields({"name": name}, c)
                         for name, c in self.elements["command"].items()},
            "readModels": {model.ident(name): self.with_fields(
                               {"name": name, "builtFromEventIds": [model.ident(e) for e in rm["on"]]}, rm)
                           for name, rm in self.elements["readmodel"].items()},
            "screens": {model.ident(name): {"name": name, "actorLaneId": model.ident(s["to"])}
                        for name, s in self.elements["screen"].items()},
            "automations": {model.ident(name): {"name": name} for name in self.elements["automation"]},
        }
        if not parsed.implicit_flow:
            registries["chapters"] = {flow.id: self.chapter(flow) for flow in parsed.flows()}
        doc.update({key: value for key, value in registries.items() if value})
        doc["slices"] = [self.slice(raw, None if parsed.implicit_flow else flow.id)
                         for flow in parsed.flows() for raw in flow.slices]
        return doc

    @staticmethod
    def chapter(flow):
        return {"name": flow.name} if flow.description is None else {"name": flow.name, "description": flow.description}

    def slice(self, raw, chapter):
        kind = raw["type"]
        slice_id = model.ident(raw["name"])
        out = {"id": slice_id, "name": raw["name"], "pattern": kind}
        if chapter:
            out["chapterId"] = chapter
        if kind == "stateView":
            readmodel = name_of(raw["readmodel"])
            out["swimlaneId"] = model.ident(self.stream(self.elements["readmodel"][readmodel]["on"][0]))
            out["status"] = "created"
            out["screenId"] = model.ident(name_of(raw["screen"]))
            out["readModelId"] = model.ident(readmodel)
            out["scenarios"] = self.scenarios(slice_id, raw, None)
            return out
        command = model.ident(name_of(raw["command"]))
        events = [name_of(e) for e in raw["events"]]
        out["swimlaneId"] = model.ident(self.stream(events[0]))
        out["status"] = "created"
        if kind == "stateChange":
            out["screenId"] = model.ident(name_of(raw["screen"]))
            out["commandId"] = command
            out["eventIds"] = [model.ident(e) for e in events]
        else:
            automation = raw["automation"]
            definition = self.elements["automation"][name_of(automation)]
            out["automationId"] = model.ident(name_of(automation))
            if "on" in definition:
                out["triggerEventIds"] = [model.ident(e) for e in definition["on"]]
            else:
                # the schema's pattern wants single separators, and the validator reads any whitespace
                out["schedule"] = {"cron": " ".join(definition["schedule"].split())}
            if "wait" in definition:
                delay = {"at": definition["wait"]["until"]}
                if "unless" in definition["wait"]:
                    delay["cancelledByEventIds"] = [model.ident(e) for e in definition["wait"]["unless"]]
                out["delay"] = delay
            if "readmodel" in raw:
                out["readModelId"] = model.ident(name_of(raw["readmodel"]))
            out["commandId"] = command
            out["resultEventIds"] = [model.ident(e) for e in events]
        out["scenarios"] = self.scenarios(slice_id, raw, command)
        return out

    def scenarios(self, slice_id, raw, command):
        view = raw["type"] == "stateView"
        out = []
        for sc in raw.get("scenarios") or []:
            then = sc["then"]
            if view:
                kind, when, outcome = "stateView", {"readModelId": model.ident(name_of(raw["readmodel"]))}, {"result": then}
            else:
                when = {"commandId": command}
                if isinstance(sc.get("when"), dict):
                    when["data"] = next(iter(sc["when"].values()))
                if isinstance(then, dict):
                    kind, outcome = "error", {"error": {"message": then["error"]}}
                else:
                    kind, outcome = "stateChange", {"events": [self.event_ref(e) for e in then]}
            out.append({"id": f"{slice_id}-{model.ident(sc['name'])}", "name": sc["name"], "kind": kind,
                        "given": [self.event_ref(e) for e in sc.get("given") or []],
                        "when": when, "then": outcome})
        return out


def default_out(path):
    name = path.name
    for suffix in (".eventmodel.yml", ".eventmodel.yaml"):
        if name.endswith(suffix):
            return path.with_name(name[: -len(suffix)] + ".eventmodel.json")
    return path.with_name(path.stem + ".eventmodel.json")


def render_json(doc):
    """The document as UTF-8 text, a lone surrogate in a name written as its escape since UTF-8 cannot hold it."""
    text = json.dumps(doc, indent=2, ensure_ascii=False)
    text = re.sub("[\ud800-\udfff]", lambda match: f"\\u{ord(match.group()):04x}", text)
    return (text + "\n").encode("utf-8")


def schema_problems(jsonschema, schema, doc):
    """The schema's complaints about doc, one line each, empty when it is valid."""
    errors = jsonschema.Draft202012Validator(schema).iter_errors(doc)
    lines = []
    for error in sorted(errors, key=lambda e: [str(part) for part in e.absolute_path]):
        where = "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in error.absolute_path)
        lines.append(f"{where}: {error.message[:300]}")
    return lines


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = Parser(prog="export.py", description=__doc__.strip(), epilog=EPILOG,
                    formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model", metavar="MODEL", help="the .eventmodel.yml file to export")
    parser.add_argument("--stories", metavar="DIR", help="directory holding the linked *.story.json files")
    add_steps_argument(parser)
    parser.add_argument("-o", "--out", metavar="OUT", help="where to write the JSON, default beside MODEL")
    args = parser.parse_args(argv)
    model.ensure_yaml(__file__, argv)
    jsonschema = ensure_jsonschema(argv)

    try:
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"{SCHEMA}: cannot read: {getattr(error, 'strerror', None) or error}", file=sys.stderr)
        return 2
    path = Path(args.model)
    try:
        steps = steps_from(parser, args)
        data, findings = model.check(path, Path(args.stories) if args.stories else None, steps)
    except model.Unreadable as error:
        print(error, file=sys.stderr)
        return 2
    if findings:
        for finding in findings:
            print(finding.format(args.model))
        return 1
    parsed = model.Model(data)
    export = Export(parsed, schema)
    doc = export.document()
    problems = schema_problems(jsonschema, schema, doc)
    if problems:
        print("export.py: the document breaks the pinned schema, so the mapping is wrong and nothing was written:",
              file=sys.stderr)
        for line in problems[:20]:
            print(f"  {line}", file=sys.stderr)
        return 1

    out = Path(args.out) if args.out else default_out(path)
    try:
        same = out.samefile(path)
    except OSError:
        same = False
    if same:
        print(f"{out}: refusing to overwrite the model with its export", file=sys.stderr)
        return 1
    try:
        linked = out.is_symlink()
    except OSError as error:
        print(f"{out}: cannot write: {error.strerror or error}", file=sys.stderr)
        return 2
    if linked:
        print(f"{out}: cannot write: refusing to write through a symbolic link", file=sys.stderr)
        return 2
    try:
        model.write_atomically(out, render_json(doc))
    except OSError as error:
        print(f"{out}: cannot write: {error.strerror or error}", file=sys.stderr)
        return 2
    print(f"wrote: {out}: {len(doc['slices'])} slices, {len(doc['swimlanes'])} swimlanes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
