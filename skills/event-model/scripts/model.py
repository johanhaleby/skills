#!/usr/bin/env python3
"""Load, validate and read an event model written in the event-model YAML format.

The format and the rules R1 to R15 are in references/event-model.md. This module has no
command line. validate.py is the one that prints findings.

PyYAML is imported lazily, so importing this module needs the standard library only. load()
raises NoYaml without PyYAML and never execs. ensure_yaml() is the relaunch, for a CLI main to
call after argparse.
"""
import json
import math
import os
import re
import stat
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SKILLS = Path(__file__).resolve().parents[2]
LAUNCHER = Path(__file__).resolve().parent / "run_with_yaml.py"
# domain-storytelling is a sibling skill folder
STORY_SCRIPTS = SKILLS / "domain-storytelling" / "scripts"
RELAUNCH_GUARD = "EVENT_MODEL_YAML_RELAUNCH"
UNSUPPORTED = ("UNSUPPORTED: event-model reads YAML through PyYAML and no interpreter here has it. "
               "Set EVENT_MODEL_PYTHON to one that can import yaml.")

QUOTE_HINT = ("Quote the value when it holds `: ` or starts with one of "
              "`*` `&` `!` `[` `{` `|` `>` `%` `@` `` ` `` or `#`, a cron schedule being the usual case")

SLICE_TYPES = ("stateChange", "stateView", "automation")
SLICE_KEYS = ("name", "type", "step", "scenarios")
SLOTS = {
    "stateChange": ("screen", "command", "events"),
    "stateView": ("readmodel", "screen"),
    "automation": ("automation", "readmodel", "command", "events"),
}
REQUIRED_SLOTS = {
    "stateChange": ("screen", "command", "events"),
    "stateView": ("readmodel", "screen"),
    "automation": ("automation", "command", "events"),
}
ALL_SLOTS = ("screen", "command", "events", "readmodel", "automation")
SLOT_KIND = {"screen": "screen", "command": "command", "events": "event",
             "readmodel": "readmodel", "automation": "automation"}
KINDS = ("screen", "command", "event", "readmodel", "automation")
ELEMENT_KEYS = {
    "screen": (("name", "to"), ("shows", "asks")),
    "command": (("name",), ("fields",)),
    "event": (("name", "stream"), ("fields", "class")),
    "readmodel": (("name", "on"), ("fields",)),
    "automation": (("name",), ("on", "schedule", "wait")),
}
TOP_KEYS = (("eventmodel", "title"), ("slices", "flows", "description", "before"))
FLOW_KEYS = (("name", "slices"), ("description",))
# flow ids that would give a picture the file name of a scenario grid or a story board (derive.py BOARD_SUFFIXES)
RESERVED_FLOW_IDS = ("scenarios", "board", "egn")
STEP_KEYS = (("board", "n"), ())
WAIT_KEYS = (("until",), ("unless",))
SCENARIO_KEYS = (("name", "then"), ("given", "when"))
# keys the format once had, each with the fix that replaces it
RETIRED_KEYS = {
    ("command", "reads"): "A command takes what it needs from the screen that sends it, so show the read model on "
                          "that screen with a stateView slice right before this slice, or give an automation slice "
                          "the read model as its `readmodel`",
}
# `generated` is known everywhere so a command's or readmodel's gets R8, not R1
FIELD_KEYS = (("name", "type"), ("optional", "list", "generated"))


class NoYaml(Exception):
    """PyYAML is not importable in this interpreter."""


class Unreadable(Exception):
    """The model file cannot be read as UTF-8 text."""


class LoadError(Exception):
    """YAML the format cannot hold, reported as a finding."""

    def __init__(self, line, problem, fix, column=None):
        super().__init__(problem)
        self.line, self.column, self.problem, self.fix = line, column, problem, fix

    def finding(self):
        where = f"line {self.line}" if self.line else "file"
        if self.line and self.column:
            where += f", column {self.column}"
        return Finding("YAML", where, self.problem, self.fix)


@dataclass(frozen=True)
class Finding:
    rule: str
    where: str
    problem: str
    fix: str

    def format(self, file):
        return _one_line(f"{file}: {self.where}: {self.problem}. {self.fix}. [{self.rule}]")


# every character str.splitlines breaks on, escaped so a name holding one keeps its finding on one line
_LINE_BREAKS = {ord(c): ascii(c)[1:-1] for c in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"}


def _one_line(text):
    return text.translate(_LINE_BREAKS)


@dataclass(frozen=True)
class Lane:
    kind: str  # actor, automations, commands or stream
    name: str


# ----------------------------------------------------------------------------- loading


class Map(dict):
    """A mapping that remembers the line of each value, so findings can point at it."""
    line = None
    lines = {}

    def line_of(self, key):
        return self.lines.get(key, self.line)


class Seq(list):
    line = None
    lines = []

    def line_of(self, index):
        return self.lines[index] if index < len(self.lines) else self.line


def line_of(container, key=None):
    if key is not None and hasattr(container, "line_of"):
        return container.line_of(key)
    return getattr(container, "line", None)


_LOADER = None


def _loader(yaml):
    """A SafeLoader that keeps the YAML 1.2 core schema and refuses what JSON cannot hold."""
    global _LOADER
    if _LOADER is not None:
        return _LOADER

    class CoreLoader(yaml.SafeLoader):
        yaml_implicit_resolvers = {}

        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                mark = self.peek_event().start_mark
                raise LoadError(mark.line + 1, f"the alias `*{self.peek_event().anchor}` repeats "
                                               "another value", "Write the value out where the alias stands",
                                column=mark.column + 1)
            return super().compose_node(parent, index)

    def resolve(tag, pattern, first):
        CoreLoader.add_implicit_resolver(tag, re.compile(pattern), list(first))

    resolve("tag:yaml.org,2002:null", r"^(?:~|null|Null|NULL|)$", ["~", "n", "N", ""])
    resolve("tag:yaml.org,2002:bool", r"^(?:true|True|TRUE|false|False|FALSE)$", "tTfF")
    resolve("tag:yaml.org,2002:int", r"^[-+]?[0-9]+$", "-+0123456789")
    resolve("tag:yaml.org,2002:float",
            r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
            r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$", "-+.0123456789")

    def line(node):
        return node.start_mark.line + 1

    def short(tag):
        return tag.replace("tag:yaml.org,2002:", "!!")

    def construct_int(loader, node):
        text = loader.construct_scalar(node)
        try:
            return int(text, 10)
        except ValueError:
            raise LoadError(line(node), f"`{text}` is not a decimal integer",
                            "Write the number in decimal, or quote it to keep it as text")

    def construct_float(loader, node):
        text = loader.construct_scalar(node)
        try:
            value = float(text)
        except ValueError:
            value = math.nan
        if not math.isfinite(value):
            raise LoadError(line(node), f"`{text}` is not a number JSON can hold",
                            "Write a finite number, or quote it to keep it as text")
        return value

    def refuse_tag(loader, node):
        raise LoadError(line(node), f"the tag `{short(node.tag)}` makes a value JSON cannot hold",
                        "Remove the tag, and quote the value to keep it as text")

    def construct_bool(loader, node):
        text = loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None
        if text not in ("true", "True", "TRUE", "false", "False", "FALSE"):
            raise LoadError(line(node), f"`{node.value if text is not None else 'a collection'}` is not "
                                        "a boolean", "Write `true` or `false`, or quote the value to keep it as text")
        return text.lower() == "true"

    def wrong_node(node, wanted):
        if not isinstance(node, wanted):
            raise LoadError(line(node), f"the tag `{short(node.tag)}` does not fit the value after it",
                            "Remove the tag")

    def construct_map(loader, node):
        wrong_node(node, yaml.MappingNode)
        data = Map()
        data.line = line(node)
        yield data
        lines, first = {}, {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=True)
            if not isinstance(key, str):
                shown = key_node.value if isinstance(key_node, yaml.ScalarNode) else "a collection"
                raise LoadError(line(key_node), f"the key `{shown}` is not text", "Quote the key")
            if key in first:
                raise LoadError(line(key_node), f"`{key}` appears twice in one mapping, first at line "
                                                f"{first[key]}", "Keep one of them")
            first[key] = line(key_node)
            lines[key] = line(value_node)
            data[key] = loader.construct_object(value_node, deep=False)
        data.lines = lines

    def construct_seq(loader, node):
        wrong_node(node, yaml.SequenceNode)
        data = Seq()
        data.line = line(node)
        yield data
        data.extend(loader.construct_object(child, deep=False) for child in node.value)
        data.lines = [line(child) for child in node.value]

    CoreLoader.add_constructor("tag:yaml.org,2002:bool", construct_bool)
    CoreLoader.add_constructor("tag:yaml.org,2002:int", construct_int)
    CoreLoader.add_constructor("tag:yaml.org,2002:float", construct_float)
    CoreLoader.add_constructor("tag:yaml.org,2002:map", construct_map)
    CoreLoader.add_constructor("tag:yaml.org,2002:seq", construct_seq)
    for tag in ("timestamp", "binary", "set", "omap", "pairs", "merge", "value"):
        CoreLoader.add_constructor(f"tag:yaml.org,2002:{tag}", refuse_tag)
    _LOADER = CoreLoader
    return CoreLoader


def load(path):
    """Parse a model file into Map, Seq and scalars.

    Raises NoYaml without PyYAML, Unreadable when the file cannot be read, and LoadError
    for YAML the format cannot hold, a parse error included.
    """
    try:
        import yaml
    except ImportError:
        raise NoYaml(UNSUPPORTED) from None
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise Unreadable(f"{path}: cannot read: {error}") from None
    try:
        return yaml.load(text, Loader=_loader(yaml))  # noqa: S506, the loader is a SafeLoader
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        problem = f"YAML cannot read this, {error.problem or error.context}"
        raise LoadError(mark.line + 1, problem, QUOTE_HINT, column=mark.column + 1) from None
    except yaml.reader.ReaderError as error:
        line = text.count("\n", 0, error.position) + 1
        raise LoadError(line, f"YAML cannot read the character U+{ord(error.character) if isinstance(error.character, str) else error.character:04X}, {error.reason}",
                        "Remove the character, or write it as an escape inside double quotes") from None
    except yaml.YAMLError as error:
        message = " ".join(str(error).split())
        raise LoadError(None, f"YAML cannot read this, {message}", QUOTE_HINT) from None
    except RecursionError:
        raise LoadError(None, "YAML cannot read this, the nesting is too deep",
                        "Flatten the nesting of the lists and mappings") from None


def ensure_yaml(script, argv):
    """Relaunch script with argv through run_with_yaml.py when PyYAML is missing here.

    Called from a CLI main after argparse, so --help never needs PyYAML. Relaunches once.
    With EVENT_MODEL_YAML_RELAUNCH already set, a second miss prints the UNSUPPORTED line and exits 2.
    """
    try:
        import yaml  # noqa: F401
        return
    except ImportError:
        pass
    if os.environ.get(RELAUNCH_GUARD) == "1" or not LAUNCHER.is_file():
        print(UNSUPPORTED)
        sys.exit(2)
    sys.stdout.flush()
    sys.stderr.flush()
    os.environ[RELAUNCH_GUARD] = "1"
    os.execv(sys.executable, [sys.executable, str(LAUNCHER), os.path.realpath(script), *argv])


def write_atomically(out, data):
    """Write data beside out, then rename over it, so a link or a half-written file never stands in for it."""
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# ----------------------------------------------------------------------------- ids


def ident(text):
    """The id a name gives. NFKD, combining marks dropped, lowercased the Unicode way, runs of anything
    outside a-z and 0-9 turned into one hyphen, ends trimmed. Matches eventmodelschema's id
    pattern whenever it is not empty."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", folded.casefold()).strip("-")


# ----------------------------------------------------------------------------- stories


def _story2egn():
    if not (STORY_SCRIPTS / "story2egn.py").is_file():
        print(f"event-model reads story steps through domain-storytelling's story2egn.py, which is not at "
              f"{STORY_SCRIPTS}. Install the domain-storytelling skill from "
              f"https://github.com/johanhaleby/skills next to event-model.", file=sys.stderr)
        sys.exit(2)
    if str(STORY_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(STORY_SCRIPTS))
    import story2egn
    return story2egn


def story_icons():
    """The icon names story2egn accepts, read once per run by the caller."""
    return json.loads(_story2egn().ICONS_PATH.read_text(encoding="utf-8"))["icons"]


def self_starting_icons():
    """The actor icons story2egn lets act without a trigger, a person and a group."""
    return _story2egn().SELF_STARTING_ICONS


def read_story(path, icons):
    """One story file, read and checked the way story2egn reads it, plus the title and sentence numbers R10 needs.

    Returns (spec, None, title) for a usable story and (None, reason, title) for a refused one,
    title being None when the file gives none.
    """
    s2e = _story2egn()
    try:
        spec = s2e.load_spec(path)
        s2e.validate(spec, icons)
    except Exception as error:  # noqa: BLE001, any refusal becomes a finding, never a traceback
        # a finding separates its parts with full stops, so story2egn's semicolons become commas
        reason = (str(error) or type(error).__name__).replace(";", ",")
        return None, f"story2egn refuses this story, {reason}", _title_of(path)
    bad_n = [s["n"] for s in spec["sentences"] if "n" in s and not (type(s["n"]) is int and s["n"] >= 1)]
    if not isinstance(spec["title"], str):
        return None, f"the story's `title` is {_what(spec['title'])}, not text", None
    if bad_n:
        return None, f"the story's sentence number `{bad_n[0]}` is not a whole number from 1", spec["title"]
    return spec, None, spec["title"]


def load_stories(directory):
    """Every *.story.json in one directory, read and checked the way story2egn reads them.

    Returns ({title: [(path, spec), ...]}, [(path, reason, title), ...]) with refused specs in the
    second list, title being None when the file gives none. Not recursive, sorted by file name.
    """
    icons = story_icons()
    titles, refused = {}, []
    for path in sorted(Path(directory).glob("*.story.json")):
        spec, reason, title = read_story(path, icons)
        if reason:
            refused.append((path, reason, title))
        else:
            titles.setdefault(title, []).append((path, spec))
    return titles, refused


@dataclass(frozen=True)
class Steps:
    """The stories a workshop hands over with `--steps`: where they were read from, and one entry
    `{"title", "key", "sentences": [{"n", "text"}]}` per story, in the file's order."""
    path: Path
    entries: list


def read_steps(path):
    """The list in a `--steps` file, `[{"title", "key", "sentences": [{"n", "text"}]}]`. Raises Unreadable
    when the file cannot be read, is not JSON or does not have that shape. Two entries may share a title,
    and R10 reports it when a slice names that title."""
    path = Path(path)
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise Unreadable(f"{path}: cannot read: {getattr(error, 'strerror', None) or error}") from None
    bad = None
    if not isinstance(entries, list):
        bad = "is not a list of stories"
    for i, entry in enumerate(entries if bad is None else [], 1):
        label = f"entry {i}"
        if not isinstance(entry, dict):
            bad = f"{label} is not a mapping"
        elif not isinstance(entry.get("title"), str) or not isinstance(entry.get("key"), str):
            bad = f"{label} needs a text `title` and a text `key`"
        elif not isinstance(entry.get("sentences"), list):
            bad = f"{label} needs a `sentences` list"
        else:
            for s in entry["sentences"]:
                if not (isinstance(s, dict) and type(s.get("n")) is int and s["n"] >= 1
                        and isinstance(s.get("text"), str)):
                    bad = f"{label} has a sentence without a whole `n` from 1 and a text `text`"
                    break
        if bad:
            break
    if bad:
        raise Unreadable(f"{path}: cannot read: {bad}. Expected [{{\"title\", \"key\", "
                         f"\"sentences\": [{{\"n\", \"text\"}}]}}]")
    return Steps(path, entries)


def steps_text(entry, n):
    """The text of sentence n of one steps entry, the texts of two sentences sharing the number joined with
    ` / ` as sentence_text in render.py joins them."""
    return " / ".join(s["text"] for s in entry["sentences"] if s["n"] == n)


def _title_of(path):
    try:
        title = json.loads(Path(path).read_text(encoding="utf-8")).get("title")
    except (OSError, ValueError, AttributeError, RecursionError):
        return None
    return title if isinstance(title, str) else None


CRON_FIELDS = (("minute", 0, 59, ()), ("hour", 0, 23, ()), ("day of month", 1, 31, ()),
               ("month", 1, 12, ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
                                 "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")),
               ("day of week", 0, 7, ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")))


def _cron_number(token, low, names):
    if token.upper() in names:
        return names.index(token.upper()) + low
    return int(token) if token.isascii() and token.isdigit() else None


def cron_field_problem(cron):
    """What is wrong with a five-field cron schedule, None when every field is valid."""
    for text, (field, low, high, names) in zip(cron.split(), CRON_FIELDS):
        for part in text.split(","):
            if not part:
                return f"an empty list item in its {field} field"
            span, slash, step = part.partition("/")
            if slash and not (step.isascii() and step.isdigit() and int(step) >= 1):
                return f"the step `/{step}` in its {field} field"
            if span == "*":
                continue
            ends = span.split("-")
            values = [_cron_number(end, low, names) for end in ends]
            if len(ends) > 2 or None in values:
                return f"`{part}` in its {field} field"
            if any(not low <= v <= high for v in values):
                return f"`{part}` in its {field} field, outside {low} to {high}"
            if len(values) == 2 and values[0] > values[1]:
                return f"the backwards range `{span}` in its {field} field"
    return None


def sentence_numbers(spec):
    """Sentence numbers as story2egn draws them, an explicit n or the 1-based position."""
    return [s.get("n", i) for i, s in enumerate(spec["sentences"], 1)]


# ----------------------------------------------------------------------------- validation


def _what(value):
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if value is None:
        return "empty"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, dict):
        return "a mapping"
    return "text"


def _a(word):
    return f"{'an' if word[:1] in 'aeiou' else 'a'} {word}"


def _slot_noun(slot):
    """The slot with its article, bare for the plural `events`."""
    return slot if slot == "events" else _a(slot)


def _quoted(names):
    return ", ".join(f"`{n}`" for n in names)


def _belongs(slot):
    types = [t for t in SLICE_TYPES if slot in SLOTS[t]]
    return " or ".join(types)


@dataclass
class _Ref:
    kind: str
    name: str
    slice: int
    where: str
    events_only: str = ""   # set on readmodel and automation `on`, says which rule speaks
    timeline: bool = False  # R7 applies
    slot: bool = False      # named in a slice slot, so it may not name this slice's own definition


@dataclass(frozen=True)
class _Field:
    name: str
    type: str
    list: bool
    generated: bool
    where: str

    @property
    def key(self):
        """What R13 compares, since a source field matches whatever its `optional` says."""
        return self.name, self.type, self.list

    def shape(self):
        return f"a list of `{self.type}`" if self.list else f"`{self.type}`"


@dataclass
class _Slice:
    index: int
    label: str
    raw: dict
    flow: int
    type: str = None
    slots: dict = None


def event_kind(event):
    """`integration` for an event whose `class` ends in `IntegrationEvent`, `domain` for any other class R14
    accepts, None for an event without `class` or with one R14 refuses. The sticky, the legend and the
    a viewer page's panel all read an event's kind from here."""
    value = event.get("class")
    if not isinstance(value, str) or not value.endswith("Event") or any(c.isspace() for c in value):
        return None
    return "integration" if value.endswith("IntegrationEvent") else "domain"


def code_name(name):
    """A bracket, an underscore, a dot between two letters or a lower-case letter right before a capital, in any script."""
    return any(c in "_(" for c in name) or any(
        (a.islower() and b.isupper()) or (b == "." and a.isalpha() and c.isalpha())
        for a, b, c in zip(name, name[1:], name[2:] + " "))


class _Validator:
    def __init__(self, stories_dir, steps=None):
        self.stories_dir = stories_dir
        self.workshop = steps
        self.findings = []
        self.defs = {kind: {} for kind in KINDS}   # name -> (slice index, slice label, definition)
        self.before = set()
        self.ids = {}                                # namespace -> id -> spelling
        self.refs = []
        self.slices = []
        self.steps = []                              # (slice, board, n, where)
        self.fields = {}                             # (kind, name) -> fields, None when one has a finding
        self.records = []                            # (event, command) for each event a slice records

    def add(self, rule, where, problem, fix):
        self.findings.append(Finding(rule, where, problem, fix))

    @staticmethod
    def at(container, key, label):
        line = line_of(container, key)
        return f"line {line}, {label}" if line else label

    # -- keys and value types

    def keys(self, mapping, spec, label, where, extra_fix="", kind=None):
        required, optional = spec
        known = list(required) + list(optional)
        stray = [k for k in mapping if k not in known]
        for key in stray:
            self.add("R1", self.at(mapping, key, f"{label}.{key}" if label else key),
                     f"`{key}` is not a key {where}",
                     RETIRED_KEYS.get((kind, key)) or extra_fix or f"Use only {_quoted(known)}")
        missing = [k for k in required if k not in mapping]
        for key in missing:
            self.add("R1", self.at(mapping, None, label or "top level"), f"no `{key}` {where}", f"Add `{key}`")
        return not stray and not missing

    def text(self, container, key, label, what):
        value = container[key]
        where = self.at(container, key, label)
        if value is None:
            self.add("R3", where, f"{what} has no value", f"Write the {what}")
            return None
        if not isinstance(value, str):
            self.add("R3", where, f"{what} is {_what(value)}, not text",
                     "Quote it" if not isinstance(value, (list, dict))
                     else f"Write the {what} as text")
            return None
        if not value.strip():
            self.add("R3", where, f"{what} is empty", f"Write the {what}")
            return None
        return value

    def words(self, name, where):
        """R12, a name that reads as a code identifier. A name of two or more words never does."""
        if len(name.split()) == 1 and code_name(name):
            self.add("R12", where, f"`{name}` reads as a code identifier",
                     "Write it in business words, and name the component in components.yml in a change folder")

    def identity(self, namespace, spelling, where, what, same_spelling=None, distinct=False):
        """R4, and R5 for an element defined twice under one spelling."""
        key = ident(spelling)
        if not key:
            self.add("R4", where, f"{what} `{spelling}` gives an empty id",
                     "Use at least one letter a to z or digit in the name")
            return False
        seen = self.ids.setdefault(namespace, {})
        first = seen.get(key)
        if first is None:
            seen[key] = spelling
            return True
        if first != spelling and distinct:
            self.add("R4", where, f"`{first}` and `{spelling}` give one {what} id",
                     f"Rename one of them so each {what} has its own id")
            return False
        if first != spelling:
            self.add("R4", where, f"two names for one {what}, `{first}` and `{spelling}`",
                     f"Spell the {what} the same way everywhere")
            return False
        if same_spelling:
            rule, problem, fix = same_spelling
            self.add(rule, where, problem, fix)
            return False
        return True

    def name_list(self, container, key, label, what):
        value = container[key]
        where = self.at(container, key, label)
        if not isinstance(value, list):
            self.add("R1", where, f"{what} is {_what(value)}, not a list of names",
                     f"Write {what} as a list of names in square brackets")
            return None
        names = []
        for i, item in enumerate(value):
            item_where = self.at(value, i, f"{label}[{i + 1}]")
            if not isinstance(item, str) or not item.strip():
                self.add("R3", item_where, f"entry {i + 1} of {what} is {_what(item)}, not a name",
                         "Quote it" if isinstance(item, (bool, int, float)) else "Write the name")
                continue
            names.append((item, item_where))
        return names

    def text_list(self, container, key, label):
        value = container[key]
        if not isinstance(value, list):
            self.add("R1", self.at(container, key, label), f"`{key}` is {_what(value)}, not a list",
                     f"Write `{key}` as a list of text")
            return
        for i, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                self.add("R3", self.at(value, i, f"{label}[{i + 1}]"), f"entry {i + 1} of `{key}` is "
                         f"{_what(item)}, not text", "Quote it" if isinstance(item, (bool, int, float))
                         else "Write the text")

    # -- top level

    def run(self, data):
        if not isinstance(data, dict):
            self.add("R1", "top level", f"the file holds {_what(data)}, not a mapping",
                     "Start the file with `eventmodel: 1`, `title` and `slices`")
            return self.findings
        self.keys(data, TOP_KEYS, "", "at the top level")
        if "eventmodel" in data and not (type(data["eventmodel"]) is int and data["eventmodel"] == 1):
            self.add("R1", self.at(data, "eventmodel", "eventmodel"),
                     f"`eventmodel` is `{data['eventmodel']}`, and this validator reads version 1",
                     "Write `eventmodel: 1`")
        if "title" in data:
            title = self.text(data, "title", "title", "title")
            if title:
                self.identity("title", title, self.at(data, "title", "title"), "title")
                self.words(title, self.at(data, "title", "title"))
        if "description" in data:
            self.text(data, "description", "description", "description")
        if "before" in data:
            self.before_events(data)
        if "slices" in data and "flows" in data:
            self.add("R1", self.at(data, "flows", "flows"), "the top level has both `slices` and `flows`",
                     "Keep `slices` for a model of one flow, or move those slices into a flow under `flows`")
        if "slices" in data:
            slices = data["slices"]
            if not isinstance(slices, list) or not slices:
                self.add("R1", self.at(data, "slices", "slices"),
                         f"`slices` is {'an empty list' if slices == [] else _what(slices)}",
                         "List at least one slice under `slices`")
            else:
                for i, item in enumerate(slices):
                    self.slice(slices, i, item, 0, f"slice {i + 1}")
        elif "flows" in data:
            self.flows(data)
        else:
            self.add("R1", self.at(data, None, "top level"), "no `slices` or `flows` at the top level",
                     "Add `slices`, or `flows` for a model of more than one flow")
        self.resolve()
        self.read_before()
        self.data_completeness()
        for sl in self.slices:
            if isinstance(sl.raw.get("scenarios"), list) and sl.type:
                self.scenarios(sl, sl.raw)
        self.stories()
        self.placeholders(data)
        return self.findings

    def before_events(self, data):
        events = data["before"]
        if not isinstance(events, list):
            self.add("R1", self.at(data, "before", "before"), f"`before` is {_what(events)}, not a list",
                     "Write `before` as a list of events")
            return
        for i, event in enumerate(events):
            label = f"before[{i + 1}]"
            if not isinstance(event, dict):
                self.add("R1", self.at(events, i, label), f"{label} is {_what(event)}, not a mapping",
                         "Write each event with `name` and `stream`")
                continue
            name = self.element("event", event, None, label)
            if name:
                self.before.add(name)

    # -- flows

    def flows(self, data):
        flows = data["flows"]
        if not isinstance(flows, list) or not flows:
            self.add("R1", self.at(data, "flows", "flows"),
                     f"`flows` is {'an empty list' if flows == [] else _what(flows)}",
                     "List at least one flow under `flows`, each with `name` and `slices`")
            return
        for f, raw in enumerate(flows):
            label = f"flow {f + 1}"
            if not isinstance(raw, dict):
                self.add("R1", self.at(flows, f, label), f"{label} is {_what(raw)}, not a mapping",
                         "Write each flow as a mapping with `name` and `slices`")
                continue
            self.keys(raw, FLOW_KEYS, label, "in a flow")
            if "name" in raw and self.text(raw, "name", f"{label}.name", "flow name"):
                self.flow_name(raw["name"], self.at(raw, "name", label))
            if "description" in raw:
                self.text(raw, "description", f"{label}.description", "flow description")
            if "slices" not in raw:
                continue
            slices = raw["slices"]
            if not isinstance(slices, list) or not slices:
                self.add("R1", self.at(raw, "slices", f"{label}.slices"),
                         f"`slices` of {label} is {'an empty list' if slices == [] else _what(slices)}",
                         "List at least one slice under the flow's `slices`")
                continue
            for i, item in enumerate(slices):
                self.slice(slices, i, item, f, f"{label} slice {i + 1}")

    def flow_name(self, name, where):
        """R4 with the ids a picture's file name keeps, and R12."""
        if self.identity("flow", name, where, "flow", ("R4", f"two flows are named `{name}`",
                                                       "Give each flow its own name"), distinct=True):
            key = ident(name)
            if key in RESERVED_FLOW_IDS or key.endswith("-scenarios"):
                self.add("R4", where, f"the flow `{name}` gives the id `{key}`, which a picture's file name keeps",
                         "Rename the flow, since `scenarios`, an id ending in `-scenarios`, `board` and `egn` "
                         "name the scenario grids and the story boards")
        self.words(name, where)

    # -- slices

    def slice(self, slices, index, raw, flow, label):
        if not isinstance(raw, dict):
            self.add("R1", self.at(slices, index, label), f"{label} is {_what(raw)}, not a mapping",
                     "Write each slice as a mapping with `name` and `type`")
            return
        name = raw.get("name")
        if isinstance(name, str) and name.strip():
            label = f"{label} `{name}`"
        sl = _Slice(len(self.slices), label, raw, flow, slots={})
        self.slices.append(sl)
        if "name" not in raw:
            self.add("R1", self.at(raw, None, label), f"{label} has no `name`", "Add `name`")
        elif self.text(raw, "name", f"{label}.name", "slice name"):
            self.identity("slice", name, self.at(raw, "name", label), "slice",
                          ("R4", f"two slices are named `{name}`", "Give each slice its own name"),
                          distinct=True)
            self.words(name, self.at(raw, "name", label))
        kind = raw.get("type")
        if "type" not in raw:
            self.add("R2", self.at(raw, None, label), f"{label} has no `type`",
                     f"Add `type`, one of {_quoted(SLICE_TYPES)}")
        elif kind not in SLICE_TYPES:
            self.add("R2", self.at(raw, "type", f"{label}.type"), f"`{kind}` is not a slice type",
                     f"Use one of {_quoted(SLICE_TYPES)}")
        else:
            sl.type = kind
        for key in raw:
            if key in SLICE_KEYS:
                continue
            # the words on the button, which only a stateChange slice's screen has
            if key == "action":
                if sl.type and sl.type != "stateChange":
                    self.add("R2", self.at(raw, key, f"{label}.action"), f"{_a(sl.type)} slice has no action",
                             "The button's words belong in the stateChange slice that sends the command")
                else:
                    self.text(raw, key, f"{label}.action", "button label")
                continue
            if key not in ALL_SLOTS:
                known = list(SLICE_KEYS) + (["action"] if sl.type in (None, "stateChange") else []) + \
                    list(SLOTS[sl.type] if sl.type else ALL_SLOTS)
                self.add("R1", self.at(raw, key, f"{label}.{key}"), f"`{key}` is not a slice key",
                         f"Use only {_quoted(known)}")
            elif sl.type and key not in SLOTS[sl.type]:
                self.add("R2", self.at(raw, key, f"{label}.{key}"),
                         f"{_a(sl.type)} slice has no {key}",
                         f"{_slot_noun(key).capitalize()} {'belong' if key == 'events' else 'belongs'} in {_a(_belongs(key))} slice")
        if sl.type:
            for slot in REQUIRED_SLOTS[sl.type]:
                if slot not in raw:
                    self.add("R2", self.at(raw, None, label), f"{_a(sl.type)} slice needs {_slot_noun(slot)}",
                             f"Add `{slot}` to {label}")
        for slot in ALL_SLOTS:
            if slot in raw:
                if slot == "events":
                    sl.slots["events"] = self.events(raw, sl)
                else:
                    sl.slots[slot] = self.slot(raw, slot, slot, sl, f"{label}.{slot}")
        command = sl.slots.get("command")
        for event in sl.slots.get("events") or []:
            if command and event:
                self.records.append((event, command))
        if "step" in raw:
            self.step(raw, sl)
        if "scenarios" in raw and not isinstance(raw["scenarios"], list):
            self.add("R1", self.at(raw, "scenarios", f"{label}.scenarios"),
                     f"`scenarios` is {_what(raw['scenarios'])}, not a list", "Write `scenarios` as a list")

    def events(self, raw, sl):
        value = raw["events"]
        where = self.at(raw, "events", f"{sl.label}.events")
        if not isinstance(value, list):
            self.add("R1", where, f"`events` is {_what(value)}, not a list", "Write `events` as a list")
            return None
        if not value:
            self.add("R6", where, f"{sl.label} records no event",
                     "A command records at least one event, so list one under `events`")
            return None
        return [self.slot(value, i, "events", sl, f"{sl.label}.events[{i + 1}]") for i in range(len(value))]

    def slot(self, container, key, slot, sl, label):
        kind = SLOT_KIND[slot]
        value = container[key]
        where = self.at(container, key, label)
        if isinstance(value, str):
            if not value.strip():
                self.add("R3", where, f"the {kind} name is empty", f"Write the {kind}'s name or define it here")
                return None
            if kind == "event" and value in self.before:
                self.add("R4", where, f"the event `{value}` is in `before` and a slice records it",
                         f"Move the definition of `{value}` from `before` to the slice that records it")
                return None
            timeline = slot == "readmodel" and sl.type == "automation"
            self.refs.append(_Ref(kind, value, sl.index, where, timeline=timeline, slot=True))
            return value
        if isinstance(value, dict):
            return self.element(kind, value, sl, label)
        if isinstance(value, list):
            self.add("R1", where, f"the {kind} is a list", f"Write one {kind}, its name or a mapping with `name`")
        else:
            self.add("R3", where, f"the {kind} is {_what(value)}, not a name",
                     "Quote it" if value is not None else f"Write the {kind}'s name or define it here")
        return None

    def element(self, kind, m, sl, label):
        self.keys(m, ELEMENT_KEYS[kind], label, f"in a {kind}", kind=kind)
        name = None
        if "name" in m:
            name = self.text(m, "name", f"{label}.name", f"{kind} name")
        if name:
            first = self.defs[kind].get(name)
            where = self.at(m, "name", label)
            duplicate = None
            if first:
                problem = f"the {kind} `{name}` is defined twice, here and in {first[1]}"
                if sl is None:
                    duplicate = ("R4", problem, "List each event once in `before`")
                elif kind == "event" and name in self.before:
                    duplicate = ("R4", problem, f"Remove `{name}` from `before` once a slice records it")
                else:
                    duplicate = ("R5", problem, "Define it once and refer to it by name in other slices")
            self.identity(f"element:{kind}", name, where, kind, duplicate)
            if not first:
                self.defs[kind][name] = (-1, label, m) if sl is None else (sl.index, sl.label, m)
                self.words(name, self.at(m, "name", label))
        getattr(self, f"_{kind}")(m, sl, label)
        if "fields" in m:
            fields = self.field_list(kind, m, label)
            if name and (kind, name) not in self.fields:
                self.fields[(kind, name)] = fields
        return name

    # -- fields (R13 here, and R1, R3, R4, R8 on their shape)

    def field_list(self, kind, m, label):
        """The element's fields, None when any of them has a finding, so R13 judges no half-read list."""
        value = m["fields"]
        if not isinstance(value, list):
            self.add("R1", self.at(m, "fields", f"{label}.fields"), f"`fields` is {_what(value)}, not a list",
                     "Write `fields` as a list of mappings with `name` and `type`")
            return None
        fields, clean, names = [], True, set()
        usable = FIELD_KEYS[0] + tuple(k for k in FIELD_KEYS[1] if kind == "event" or k != "generated")
        field_keys_fix = f"Use only {_quoted(usable)}"
        for i, raw in enumerate(value):
            field_label = f"{label}.fields[{i + 1}]"
            where = self.at(value, i, field_label)
            if not isinstance(raw, dict):
                self.add("R1", where, f"field {i + 1} is {_what(raw)}, not a mapping",
                         "Write each field as a mapping with `name` and `type`")
                clean = False
                continue
            ok = self.keys(raw, FIELD_KEYS, field_label, "in a field", extra_fix=field_keys_fix)
            name = self.text(raw, "name", f"{field_label}.name", "field name") if "name" in raw else None
            field_type = self.text(raw, "type", f"{field_label}.type", "field type") if "type" in raw else None
            ok = ok and bool(name and field_type)
            for key in ("optional", "list", "generated"):
                if key in raw and not isinstance(raw[key], bool):
                    self.add("R3", self.at(raw, key, f"{field_label}.{key}"),
                             f"`{key}` is {_what(raw[key])}, not true or false", "Write `true` or `false`")
                    ok = False
            if "generated" in raw and kind != "event":
                self.add("R8", self.at(raw, "generated", f"{field_label}.generated"),
                         f"a {kind}'s field is never `generated`",
                         "Drop `generated`, since only an event's field holds a value the system makes")
                ok = False
            if name:
                if name in names:
                    self.add("R4", self.at(raw, "name", field_label), f"two fields of the {kind} are named `{name}`",
                             "Give each field its own name")
                    ok = False
                names.add(name)
            if ok:
                fields.append(_Field(name, field_type, raw.get("list") is True, raw.get("generated") is True, where))
            clean = clean and ok
        return fields if clean else None

    def data_completeness(self):
        """R13, judged only where the element and all its sources declare fields, so a model adopts them gradually."""
        def fields_of(kind, name):
            return self.fields.get((kind, name))

        def namesake(field, sources):
            """The first source holding a field of this name, and that field, when only its type or `list` differ."""
            return next(((source, other) for source, fs in sources for other in fs if other.name == field.name),
                        (None, None))

        for (kind, name), fields in self.fields.items():
            if fields is None:
                continue
            if kind == "readmodel":
                on = self.defs["readmodel"][name][2].get("on")
                if not isinstance(on, list) or not on or not all(isinstance(e, str) for e in on):
                    continue
                sources = [(e, fields_of("event", e)) for e in on]
                if any(fs is None for _, fs in sources):
                    continue
                keys = {f.key for _, fs in sources for f in fs}
                for field in fields:
                    if field.key not in keys:
                        source, other = namesake(field, sources)
                        tail = f", and `{source}` has it as {other.shape()}" if other else ""
                        self.add("R13", field.where, f"the field `{field.name}`, {field.shape()}, is on no event "
                                 f"the readmodel is built `on`{tail}",
                                 f"Give it the same name, type and `list` on one of {_quoted(on)}, "
                                 "or drop it from the readmodel")
            elif kind == "event":
                for command in dict.fromkeys(c for e, c in self.records if e == name):
                    source = fields_of("command", command)
                    if source is None:
                        continue
                    keys = {f.key for f in source}
                    for field in fields:
                        if not field.generated and field.key not in keys:
                            _, other = namesake(field, [(command, source)])
                            tail = f", which has it as {other.shape()}" if other else ""
                            self.add("R13", field.where, f"the field `{field.name}`, {field.shape()}, is not on "
                                     f"the command `{command}`{tail}",
                                     f"Add it to `{command}` with the same name, type and `list`, "
                                     "or mark it `generated: true` when the system makes it")

    def _screen(self, m, sl, label):
        if "to" in m:
            actor = self.text(m, "to", f"{label}.to", "screen's `to`")
            if actor:
                self.identity("actor", actor, self.at(m, "to", f"{label}.to"), "actor")
        for key in ("shows", "asks"):
            if key in m:
                self.text_list(m, key, f"{label}.{key}")

    def _command(self, m, sl, label):
        """A command has nothing past its name and fields to check."""

    def _event(self, m, sl, label):
        if "stream" in m:
            stream = self.text(m, "stream", f"{label}.stream", "stream")
            if stream:
                self.identity("stream", stream, self.at(m, "stream", f"{label}.stream"), "stream")
        if "class" in m:
            value = self.text(m, "class", f"{label}.class", "class")
            if value and event_kind(m) is None:
                self.add("R14", self.at(m, "class", f"{label}.class"),
                         f"the class `{value}` " + ("holds whitespace" if any(c.isspace() for c in value)
                                                    else "does not end in `Event`"),
                         "Write the published event's class name with its suffix, such as `OrderPaidEvent` or "
                         "`OrderPaidIntegrationEvent`, or leave `class` out for an event named only in this model")

    def _readmodel(self, m, sl, label):
        if "on" in m:
            self.on(m, sl, label, "readmodel")

    def _automation(self, m, sl, label):
        has_on, has_schedule = "on" in m, "schedule" in m
        if has_on == has_schedule:
            self.add("R6", self.at(m, None, label),
                     "an automation has both `on` and `schedule`" if has_on else "an automation has neither `on` nor `schedule`",
                     "An automation reacts to an event or a schedule, so keep exactly one of `on` and `schedule`")
        if has_on:
            self.on(m, sl, label, "automation")
        if has_schedule:
            cron = self.text(m, "schedule", f"{label}.schedule", "schedule")
            if cron and len(cron.split()) != 5:
                self.add("R6", self.at(m, "schedule", f"{label}.schedule"),
                         f"the schedule `{cron}` has {len(cron.split())} fields, not 5",
                         "Write a five-field cron schedule, quoted, such as `\"*/5 * * * *\"`")
            elif cron:
                bad = cron_field_problem(cron)
                if bad:
                    self.add("R6", self.at(m, "schedule", f"{label}.schedule"),
                             f"the schedule `{cron}` has {bad}",
                             "Write each field as `*`, a number, a range `a-b` or a list of them, "
                             "with an optional `/step`, such as `\"*/5 * * * *\"`")
        if "wait" in m:
            wait = m["wait"]
            where = self.at(m, "wait", f"{label}.wait")
            if not has_on:
                self.add("R6", where, "`wait` needs `on`",
                         "A wait starts at the event that sets the automation off, so add `on` or drop `wait`")
            if not isinstance(wait, dict):
                self.add("R1", where, f"`wait` is {_what(wait)}, not a mapping", "Write `wait: {until: ..., unless: [...]}`")
                return
            self.keys(wait, WAIT_KEYS, f"{label}.wait", "in a wait")
            if "until" in wait:
                self.text(wait, "until", f"{label}.wait.until", "`until`")
            if "unless" in wait:
                names = self.name_list(wait, "unless", f"{label}.wait.unless", "`unless`")
                if names is not None:
                    spelled = [n for n, _ in names]
                    repeats = sorted({n for n in spelled if spelled.count(n) > 1})
                    if not wait["unless"]:
                        self.add("R6", self.at(wait, "unless", f"{label}.wait.unless"), "`unless` is empty",
                                 "Name the events that cancel the wait, or drop `unless`")
                    elif repeats:
                        self.add("R6", self.at(wait, "unless", f"{label}.wait.unless"),
                                 f"`unless` names {_quoted(repeats)} more than once", "Name each event once")
                    for i, (name, item_where) in enumerate(names):
                        if name not in spelled[:i]:
                            self.refs.append(_Ref("event", name, sl.index, item_where))

    def on(self, m, sl, label, kind):
        names = self.name_list(m, "on", f"{label}.on", "`on`")
        if names is None:
            return
        spelled = [n for n, _ in names]
        repeats = sorted({n for n in spelled if spelled.count(n) > 1})
        if not m["on"]:
            fix = ("A readmodel is built from events, so name at least one" if kind == "readmodel"
                   else "An automation reacts to an event, so name at least one, or use `schedule`")
            self.add("R6", self.at(m, "on", f"{label}.on"), "`on` is empty", fix)
        elif repeats:
            self.add("R6", self.at(m, "on", f"{label}.on"),
                     f"`on` names {_quoted(repeats)} more than once", "Name each event once")
        for i, (name, where) in enumerate(names):
            if name not in spelled[:i]:
                self.refs.append(_Ref("event", name, sl.index, where, events_only=kind, timeline=kind == "automation"))

    # -- step (R3 here, R10 in stories)

    def step(self, raw, sl):
        value = raw["step"]
        label = f"{sl.label}.step"
        if not isinstance(value, dict):
            self.add("R1", self.at(raw, "step", label), f"`step` is {_what(value)}, not a mapping",
                     "Write `step: {board: <story title>, n: <sentence number>}`")
            return
        if not self.keys(value, STEP_KEYS, label, "in a step"):
            return
        board = self.text(value, "board", f"{label}.board", "board")
        n = value["n"]
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            shown = n if type(n) is int else _what(n)
            self.add("R3", self.at(value, "n", f"{label}.n"), f"`n` is {shown}, not a sentence number",
                     "Write the story sentence's number, a whole number from 1")
            return
        if board:
            self.steps.append((sl, board, n, self.at(raw, "step", label)))

    # -- references (R5, R6, R7)

    def kinds_named(self, name):
        return [kind for kind in KINDS if name in self.defs[kind]]

    def resolve(self):
        for ref in self.refs:
            found = self.defs[ref.kind].get(ref.name)
            if found is None:
                others = self.kinds_named(ref.name)
                if ref.events_only and others:
                    fix = ("A readmodel is built from events only, so name the events it is built from"
                           if ref.events_only == "readmodel"
                           else "An automation reacts to events only, so name the event that sets it off")
                    self.add("R6", ref.where, f"`{ref.name}` is a {others[0]}, not an event", fix)
                elif others:
                    self.add("R5", ref.where, f"`{ref.name}` is a {others[0]}, not a {ref.kind}",
                             f"Name a {ref.kind} here")
                else:
                    self.undefined(ref.kind, ref.name, ref.where)
            elif ref.slot and found[0] == ref.slice:
                self.add("R5", ref.where, f"the {ref.kind} `{ref.name}` is defined in this slice and named again here",
                         "Drop this reference, since a slice names only elements defined in another slice")
            elif ref.timeline and found[0] > ref.slice and self.slices[found[0]].flow == self.slices[ref.slice].flow:
                self.add("R7", ref.where, f"`{ref.name}` is defined later, in {found[1]}",
                         "A model reads left to right in time, so move that slice before this slice")
        self.forward()

    def shows(self, sl):
        """The readmodel a slice draws with its arrows, or None. A stateView always draws its readmodel.
        An automation draws one it defines, or one its flow defines in no earlier slice, and links one
        defined earlier from that earlier box, as render.py does."""
        view = sl.slots.get("readmodel")
        if not view or sl.type not in ("stateView", "automation"):
            return None
        found = self.defs["readmodel"].get(view)
        earlier = found and found[0] < sl.index and self.slices[found[0]].flow == sl.flow
        return None if sl.type == "automation" and isinstance(sl.raw.get("readmodel"), str) and earlier else view

    def forward(self):
        """R7 on a readmodel's `on`: each event a flow records feeds a slice of that flow that shows the
        readmodel at or after the event, so every arrow into a readmodel points forward in time."""
        flows = {}
        for sl in self.slices:
            flows.setdefault(sl.flow, []).append(sl)
        for slices in flows.values():
            first, last = {}, {}
            for sl in slices:
                for event in sl.slots.get("events") or []:
                    if event:
                        first.setdefault(event, sl)
                if self.shows(sl):
                    last[self.shows(sl)] = sl
            for view, shown in last.items():
                found = self.defs["readmodel"].get(view)
                on = found[2].get("on") if found else None
                reported = set()
                for i, event in enumerate(on if isinstance(on, list) else []):
                    recorder = first.get(event) if isinstance(event, str) and event in self.defs["event"] else None
                    if recorder and recorder.index > shown.index and event not in reported:
                        reported.add(event)
                        self.add("R7", self.at(on, i, f"{found[1]}.readmodel.on[{i + 1}]"),
                                 f"`{event}` is recorded in {recorder.label}, after {shown.label}, "
                                 f"the last slice of its flow that shows `{view}`",
                                 f"Time runs left to right, so drop `{event}` from `on`, or show `{view}` "
                                 f"again in a stateView slice after {recorder.label}")

    def read_before(self):
        """R15: a screen that shows data is preceded by the stateView slice that shows it, and an automation
        started by events reads a to-do list readmodel."""
        for sl in self.slices:
            if sl.type == "stateChange":
                name = sl.slots.get("screen")
                found = self.defs["screen"].get(name) if name else None
                shows = found[2].get("shows") if found else None
                if not (isinstance(shows, list) and shows):
                    continue
                before = self.slices[sl.index - 1] if sl.index else None
                if not (before and before.flow == sl.flow and before.type == "stateView"
                        and before.slots.get("screen") == name):
                    self.add("R15", self.at(sl.raw, "screen", f"{sl.label}.screen"),
                             f"the screen `{name}` shows data, and no stateView slice that shows it comes right before {sl.label}",
                             f"Add a stateView slice before {sl.label} with the readmodel `{name}` shows, "
                             f"built from the events it reads. A screen an outside system owns is left out, as the Outside systems section says")
            elif sl.type == "automation":
                name = sl.slots.get("automation")
                found = self.defs["automation"].get(name) if name else None
                if not (found and isinstance(found[2], dict) and isinstance(found[2].get("on"), list)):
                    continue
                if "readmodel" not in sl.raw:
                    self.add("R15", self.at(sl.raw, "automation", f"{sl.label}.automation"),
                             f"the automation `{name}` reacts to events and reads no to-do list",
                             f"Add `readmodel` to {sl.label}, the to-do list built from the event that adds an item "
                             f"and the one that marks it done")
                    continue
                view = self.defs["readmodel"].get(sl.slots.get("readmodel"))
                built = view[2].get("on") if view and isinstance(view[2], dict) else None
                if not isinstance(built, list):
                    continue
                for event in found[2]["on"]:
                    if isinstance(event, str) and event in self.defs["event"] and event not in built:
                        self.add("R15", self.at(sl.raw, "automation", f"{sl.label}.automation"),
                                 f"the automation `{name}` hears `{event}`, and the read model "
                                 f"`{sl.slots['readmodel']}` of {sl.label} is not built on it",
                                 f"An event reaches an automation only through its read model. "
                                 f"Add `{event}` to the `on` of `{sl.slots['readmodel']}`")

    # -- scenarios (R9)

    def entry(self, value, where, what):
        """An event entry or a `when`: a name, or a one-key map from the name to data."""
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, dict) and len(value) == 1:
            (name, data), = value.items()
            if not name.strip():
                self.add("R9", where, f"the key of {what} is empty",
                         "Write the name as the key, such as `{Ring up order: {drink: flat white}}`")
                return None
            if not isinstance(data, dict):
                self.add("R9", where, f"the data for `{name}` is {_what(data)}, not a mapping",
                         "Write the data as a mapping of field to value, such as `{drink: flat white}`")
                return None
            return name
        self.add("R9", where, f"{what} is {_what(value)}",
                 "Write a name, or a one-key map from the name to its data")
        return None

    def scenarios(self, sl, raw):
        # a check that reads a slot skips when that slot is unusable
        events = sl.slots.get("events")
        events = None if events is None or None in events else events
        command = sl.slots.get("command")
        command = command if command in self.defs["command"] else None
        readmodel = self.defs["readmodel"].get(sl.slots.get("readmodel") or "")
        built_from = readmodel[2].get("on") if readmodel else None
        names_ns = f"scenario:{sl.index}"
        for i, sc in enumerate(raw["scenarios"]):
            label = f"{sl.label}.scenarios[{i + 1}]"
            where = self.at(raw["scenarios"], i, label)
            if not isinstance(sc, dict):
                self.add("R1", where, f"scenario {i + 1} is {_what(sc)}, not a mapping",
                         "Write each scenario with `name`, `given`, `when` and `then`")
                continue
            self.keys(sc, SCENARIO_KEYS, label, "in a scenario")
            if "name" in sc:
                name = self.text(sc, "name", f"{label}.name", "scenario name")
                if name:
                    self.identity(names_ns, name, self.at(sc, "name", label), "scenario",
                                  ("R4", f"two scenarios in {sl.label} are named `{name}`",
                                   "Give each scenario its own name"), distinct=True)
            if "given" in sc:
                given = sc["given"]
                if not isinstance(given, list):
                    self.add("R9", self.at(sc, "given", f"{label}.given"), f"`given` is {_what(given)}, not a list",
                             "List the events that happened before, or drop `given`")
                else:
                    for j, item in enumerate(given):
                        item_where = self.at(given, j, f"{label}.given[{j + 1}]")
                        name = self.entry(item, item_where, f"given entry {j + 1}")
                        if not name:
                            continue
                        if sl.type == "stateView":
                            if isinstance(built_from, list) and name not in built_from:
                                self.add("R9", item_where, f"`{name}` is not an event the readmodel is built from",
                                         f"Name one of {_quoted(built_from)}")
                        elif name not in self.defs["event"]:
                            self.undefined("event", name, item_where)
            if "when" in sc:
                when_where = self.at(sc, "when", f"{label}.when")
                if sl.type == "stateView":
                    self.add("R9", when_where, "a stateView scenario has no `when`",
                             "Drop `when`, the view answers from its `given` events alone")
                else:
                    name = self.entry(sc["when"], when_where, "`when`")
                    if name and command and name != command:
                        self.add("R9", when_where, f"`when` names `{name}`, not this slice's command",
                                 f"Name `{command}`, the command of {sl.label}")
            if "then" in sc:
                self.then(sl, sc, label, events)

    def undefined(self, kind, name, where):
        spelled = [n for n in self.defs[kind] if ident(n) == ident(name)]
        self.add("R5", where, f"no {kind} is named `{name}`",
                 f"Write it as `{spelled[0]}`, the spelling it is defined with" if spelled
                 else f"Define the {kind} `{name}` in a slice, or fix the spelling")

    def then(self, sl, sc, label, events):
        value = sc["then"]
        where = self.at(sc, "then", f"{label}.then")
        if sl.type == "stateView":
            answer = "Write the answer the view gives as a mapping, such as `{amount due: 38}`"
            if not isinstance(value, dict):
                self.add("R9", where, f"`then` is {_what(value)}, not a mapping", answer)
            elif not value:
                self.add("R9", where, "`then` is an empty mapping", answer)
            return
        if isinstance(value, dict):
            if list(value) != ["error"]:
                self.add("R9", where, "`then` is a mapping without exactly the key `error`",
                         "Write `then` as a list of this slice's events, or as `{error: <text>}`")
            else:
                self.text(value, "error", f"{label}.then.error", "error")
            return
        if not isinstance(value, list) or not value:
            self.add("R9", where, f"`then` is {'an empty list' if value == [] else _what(value)}",
                     "List the events this scenario ends with, or write `{error: <text>}`")
            return
        spelled = []
        for j, item in enumerate(value):
            item_where = self.at(value, j, f"{label}.then[{j + 1}]")
            name = self.entry(item, item_where, f"then entry {j + 1}")
            if name:
                spelled.append(name)
            if name and events is not None and name not in events and name not in self.before:
                self.add("R9", item_where, f"`{name}` is not one of this slice's events",
                         f"Name one of {_quoted(events)}")
        repeats = sorted({n for n in spelled if spelled.count(n) > 1})
        if repeats:
            self.add("R6", where, f"`then` names {_quoted(repeats)} more than once", "Name each event once")

    # -- stories (R10)

    def workshop_stories(self):
        """R10 against a steps file, `--steps`, in place of the story files. A workshop model always has its
        story, so every slice needs a `step` here, and the file's titles, sentence numbers and texts stand
        where the story files' did."""
        steps = self.workshop
        for sl in self.slices:
            if "step" not in sl.raw:
                self.add("R10", self.at(sl.raw, "name", sl.label), "has no `step`, and a workshop model links "
                         "every slice to a sentence of its story",
                         "Add `step: {board: <story title>, n: <sentence number>}`, and never take a `step` "
                         "out to silence this rule")
        titles = {}
        for entry in steps.entries:
            titles.setdefault(entry["title"], []).append(entry)
        for sl, board, n, where in self.steps:
            found = titles.get(board)
            if not found:
                known = _quoted(sorted(titles)) or "none"
                self.add("R10", where, f"no story in the steps file `{steps.path}` is titled `{board}`",
                         f"Name one of the titles there ({known}), or export the steps again from the workshop tool")
            elif len(found) > 1:
                keys = [f"`{e['key']}`" for e in found]
                self.add("R10", where, f"{len(found)} stories in the steps file `{steps.path}` share the title "
                         f"`{board}`, {', '.join(keys[:-1])} and {keys[-1]}",
                         "Give each story its own title in the workshop")
            else:
                numbers = [s["n"] for s in found[0]["sentences"]]
                if n not in numbers:
                    shown = ", ".join(str(x) for x in dict.fromkeys(numbers)) or "none"
                    self.add("R10", where, f"the story `{board}` in the steps file `{steps.path}` has no "
                             f"sentence {n}", f"Use one of its sentence numbers, {shown}")

    def stories(self):
        if self.workshop is not None:
            return self.workshop_stories()
        if not self.steps:
            return
        directory = Path(self.stories_dir) if self.stories_dir else None
        if directory is None or not directory.is_dir():
            self.add("R10", self.steps[0][3], f"the stories directory `{directory}` does not exist",
                     "Pass the directory holding the story with `--stories DIR`")
            return
        titles, refused = load_stories(directory)
        refused_titles = {title for _, _, title in refused}
        for path, reason, _ in refused:
            self.add("R10", str(path), reason,
                     f"Fix the story, or move it out of `{directory}`")
        for sl, board, n, where in self.steps:
            found = titles.get(board)
            if not found and board in refused_titles:
                continue
            if not found:
                known = _quoted(sorted(titles)) or "none"
                self.add("R10", where, f"no story in `{directory}` is titled `{board}`",
                         f"Name one of the titles there ({known}), or pass the right directory with `--stories`")
            elif len(found) > 1:
                files = [f"`{p.name}`" for p, _ in found]
                self.add("R10", where, f"{len(found)} stories in `{directory}` share the title `{board}`, "
                         f"{', '.join(files[:-1])} and {files[-1]}",
                         "Give each story its own title, or keep them in different directories")
            else:
                numbers = sentence_numbers(found[0][1])
                if n not in numbers:
                    shown = ", ".join(str(x) for x in dict.fromkeys(numbers))
                    self.add("R10", where, f"the story `{board}` in `{directory}` has no sentence {n}",
                             f"Use one of its sentence numbers, {shown}")

    # -- placeholders (R11)

    def placeholders(self, data):
        """Every string value that is exactly `TODO screen N`, `TODO command N` or `TODO event N`.

        Those are what from_story.py writes for a name it cannot know. Other text starting with TODO passes.
        """
        def walk(container, label):
            items = container.items() if isinstance(container, dict) else enumerate(container)
            for key, item in items:
                if isinstance(container, dict):
                    where = f"{label}.{key}" if label else str(key)
                else:
                    where = f"{label}[{key + 1}]"
                if isinstance(item, str) and re.fullmatch(r"TODO (screen|command|event) \d+", item):
                    self.add("R11", self.at(container, key, where), f"`{item}` is a from_story placeholder",
                             "Replace it with the real name or text")
                elif isinstance(item, (dict, list)):
                    walk(item, where)
        walk(data, "")


def validate(data, stories_dir=None, steps=None):
    """Every finding for one loaded model, in file order per rule pass. Empty means valid.

    stories_dir is where R10 looks for `*.story.json`. None makes every `step` a finding.
    steps, a Steps from read_steps, replaces the story files: R10 reads titles, sentence numbers and
    texts from it, and every slice must carry a `step`.
    """
    return _Validator(stories_dir, steps).run(data)


def check(path, stories_dir=None, steps=None):
    """Load and validate one file. Returns (data, findings). Raises NoYaml and Unreadable."""
    path = Path(path)
    try:
        data = load(path)
    except LoadError as error:
        return None, [error.finding()]
    return data, validate(data, stories_dir if stories_dir is not None else path.parent, steps)


# ----------------------------------------------------------------------------- reading a valid model


@dataclass(frozen=True)
class Flow:
    """One flow of a model. Name and id are None when a model read unvalidated has no name text."""
    name: Optional[str]
    id: Optional[str]
    slices: list
    description: Optional[str] = None


def flows_of(data):
    """Each Flow of a model as read, unvalidated. A `slices` model is one flow named after its title.
    None for a non-mapping, without `slices` or `flows`, for a `slices` that is not a list, or for a
    `flows` that is not a non-empty list of mappings each holding a `slices` list. `slices` wins
    when both are there."""
    if not isinstance(data, dict):
        return None
    if "slices" in data:
        return [_flow(data.get("title"), data["slices"])] if isinstance(data["slices"], list) else None
    flows = data.get("flows")
    if not isinstance(flows, list) or not flows or not all(
            isinstance(f, dict) and isinstance(f.get("slices"), list) for f in flows):
        return None
    return [_flow(f.get("name"), f["slices"], f.get("description")) for f in flows]


def _flow(name, slices, description=None):
    description = description if isinstance(description, str) else None
    return Flow(name, ident(name), slices, description) if isinstance(name, str) else Flow(None, None, slices, description)


def screen_name(raw):
    """The name of the screen a slice names or defines, or None."""
    screen = raw.get("screen") if isinstance(raw, dict) else None
    name = screen if isinstance(screen, str) else screen.get("name") if isinstance(screen, dict) else None
    return name if isinstance(name, str) and name.strip() else None


def pairs(slices):
    """Each slice with the stateChange that shares its column, or None. A stateView and the stateChange right
    after it on the same screen share one column, and that stateChange gets no column of its own."""
    out, i = [], 0
    while i < len(slices):
        raw, nxt = slices[i], slices[i + 1] if i + 1 < len(slices) else None
        shared = isinstance(raw, dict) and isinstance(nxt, dict) and raw.get("type") == "stateView" \
            and nxt.get("type") == "stateChange" and screen_name(raw) is not None and screen_name(raw) == screen_name(nxt)
        out.append((raw, nxt if shared else None))
        i += 2 if shared else 1
    return out


WROTE_MODEL_RE = re.compile(r"[0-9]+ slices, [0-9]+ lanes")
WROTE_SCENARIOS_RE = re.compile(r"[0-9]+ scenarios")


def wrote_paths(out, scratch, flows, most=None):
    """The (model, scenarios) paths of each flow from render.py's `wrote:` lines in flow order, or
    a one-line reason not to trust them. The lines are untrusted, so each path must be a direct
    regular-file child of `scratch` and no symlink, named at most once, and the lines must be one
    model line then one scenario line per flow, `flows` of them when that is known, at most `most`
    when that is given."""
    lines = [line for line in out.splitlines() if line.strip()]
    if not lines or len(lines) % 2 or most is not None and len(lines) // 2 > most \
            or flows is not None and len(lines) // 2 != flows:
        return "render.py's wrote lines are not one model and one scenario picture per flow"
    paths, seen = [], set()
    for number, line in enumerate(lines):
        path, _, said = line.removeprefix("wrote: ").rpartition(": ")
        shape = WROTE_SCENARIOS_RE if number % 2 else WROTE_MODEL_RE
        if not line.startswith("wrote: ") or not path or not shape.fullmatch(said):
            return "render.py's wrote lines are not one model and one scenario picture per flow"
        full = os.path.normpath(os.path.join(scratch, path))
        try:
            regular = stat.S_ISREG(os.lstat(full).st_mode)
        except OSError:
            regular = False
        if os.path.dirname(full) != os.path.normpath(scratch):
            return "render.py named a picture outside its scratch directory"
        if not regular:
            return "render.py named a picture that is not a regular file"
        if full in seen:
            return "render.py named one picture twice"
        seen.add(full)
        paths.append(full)
    return list(zip(paths[::2], paths[1::2]))


class Model:
    """A validated model, its elements indexed by kind and name."""

    def __init__(self, data):
        self.title = data["title"]
        self.description = data.get("description")
        self._flows = flows_of(data)
        self.implicit_flow = "flows" not in data
        self.slices = [raw for flow in self._flows for raw in flow.slices]
        self.elements = {kind: {} for kind in KINDS}
        self.before = {event["name"]: event for event in data.get("before", [])}
        self.elements["event"].update(self.before)
        for raw in self.slices:
            for slot in ALL_SLOTS:
                value = raw.get(slot)
                for item in (value or []) if slot == "events" else [value]:
                    if isinstance(item, dict):
                        self.elements[SLOT_KIND[slot]][item["name"]] = item

    def flows(self):
        """Each flow in file order, a `slices` model's one flow named after its title."""
        return self._flows

    def lanes(self, flow=None):
        """Actor lanes by screen `to`, Automations when any, Commands and views, then streams, in the order
        the file defines the elements. A flow's lanes come from the screens and events its picture draws,
        without a flow they come from the whole file."""
        slices = self.slices if flow is None else flow.slices
        screens, events = self.elements["screen"], self.elements["event"]
        if flow is not None:
            drawn_screens, drawn_events = self._drawn(slices)
            screens = {n: d for n, d in screens.items() if n in drawn_screens}
            events = {n: d for n, d in events.items() if n in drawn_events}
        actors = dict.fromkeys(screen["to"] for screen in screens.values())
        streams = dict.fromkeys(event["stream"] for event in events.values())
        lanes = [Lane("actor", a) for a in actors]
        if any(raw["type"] == "automation" for raw in slices):
            lanes.append(Lane("automations", "Automations"))
        lanes.append(Lane("commands", "Commands and views"))
        return lanes + [Lane("stream", s) for s in streams]

    def _drawn(self, slices):
        """The screens and the events a picture of these slices draws, which are the slots, every event a
        drawn read model is built on and every event a drawn automation reacts to, as render.py's Builder draws them."""
        def name(value):
            return value if isinstance(value, str) else value["name"]
        screens, events = set(), set()
        for raw in slices:
            if "screen" in raw:
                screens.add(name(raw["screen"]))
            events.update(name(e) for e in raw.get("events", []))
            for view in [name(raw["readmodel"])] if "readmodel" in raw else []:
                events.update(self.elements["readmodel"][view]["on"])
        return screens, events
