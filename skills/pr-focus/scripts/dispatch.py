"""Which subagents a run dispatches, on which model and effort, and over which files. This module is the only place that says."""
import json
import os
import shutil

import content as C
import deps
import lang
from facts import changed_lines
from tests import is_candidate
import validate as V

REFERENCES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references")
CODE_LINES = 40      # a file with this many changed lines needs the stronger reader
CODE_GROUPS = 3
MAIN_BELOW = 8       # with fewer changed non-test files the main session reads them itself

TESTS_RULES = "oversight/tests-rules.md"

# role: model, effort, brief. A reader group takes "reader" when one of its files reaches CODE_LINES, else "short_reader".
TABLE = {
    "reader": ("sonnet", "low", "band-brief.md"),
    "short_reader": ("haiku", "low", "band-brief.md"),
    "docs": ("sonnet", "low", "band-brief.md"),
    "stories": ("sonnet", "medium", "stories.md"),
    "tests": ("sonnet", "low", "tests-brief.md"),
    "verifier": ("haiku", "low", "verification.md"),
    "escalated": ("sonnet", "medium", "band-brief.md"),
    # Judging prose for vague or compressed wording is a reading task a haiku read misses, so it is sonnet, at medium because it is the
    # only check on what a grep cannot see and the prose is a few pages
    "prose": ("sonnet", "medium", "prose-review.md"),
}


def entry(entry_id, rule, role, files=(), bands=(), sizes=None, mentions=(), locks=(), **extra):
    model, effort, brief = TABLE[rule]
    return dict(id=entry_id, role=role, model=model, effort=effort, brief=os.path.join(REFERENCES, brief),
                files=list(files), bands=list(bands), changed_lines=sum((sizes or {}).get(p, 0) for p in files),
                mentions=list(mentions), locks=[h for h in locks if h["path"] in set(files)], **extra)


def reader_groups(bands, sizes):
    """Bands packed into at most CODE_GROUPS groups of about equal changed lines, then one group of the bands whose files are all
    short. A band is never split."""
    short = [b for b in bands if all(sizes[p] < CODE_LINES for p in b["paths"])]
    code = [b for b in bands if b not in short]
    groups = [[] for _ in range(min(CODE_GROUPS, len(code)))]
    weight = [0] * len(groups)
    for b in sorted(code, key=lambda b: -sum(sizes[p] for p in b["paths"])):
        k = weight.index(min(weight))
        groups[k].append(b)
        weight[k] += sum(sizes[p] for p in b["paths"])
    order = {b["id"]: i for i, b in enumerate(bands)}
    groups = sorted((sorted(g, key=lambda b: order[b["id"]]) for g in groups), key=lambda g: order[g[0]["id"]])
    return groups + ([short] if short else [])


def tests_files(facts, again):
    """The files the tests reader gets: the candidate test files and the transactional and untested code. Nothing when the tests facts
    hold no candidate, or on a rerun when no changed file is a test or named in them."""
    t = facts.get("tests") or {}
    if not t.get("candidates"):
        return []
    paths = sorted({r["path"] for r in t["files"] if is_candidate(r, t["endpoints"])} | {x["path"] for x in t["transactional"]} | set(t["untested"]))
    if again is None:
        return paths
    named = {r["path"] for r in t["files"]} | {x["path"] for x in t["transactional"]} | set(t["untested"])
    return paths if any(p in named or lang.is_test(p) for p in again[0]) else []


def compute(facts, sources, again=None, stories_skipped=False):
    """The content of dispatch.json. `again` is (files, stories) on a rerun: only those files are read, and the stories are redrawn
    only when one of them is named."""
    files = {f["path"]: f for f in facts["files"] if f["kind"] != "test" and f["status"] != "D"}
    wanted = set(files) if again is None else set(files) & set(again[0])
    sizes = {p: changed_lines(f) for p, f in files.items()}
    named = {f["path"]: f.get("mentions", []) for f in sources["files"]}

    hits = (facts.get("locks") or {}).get("hits", [])
    bands = [dict(id=b["id"], paths=[p for p in b["paths"] if p in wanted]) for b in facts["bands"]]
    bands = [b for b in bands if b["paths"]]
    # Every reader gets the docs the change adds, since a new ADR explains code that cannot name it yet
    added = [p for p, f in files.items() if f["status"] == "A" and f["kind"] == "doc"]
    entries = []
    for i, group in enumerate(reader_groups(bands, sizes), 1):
        paths = [p for b in group for p in b["paths"]]
        rule = "reader" if any(sizes[p] >= CODE_LINES for p in paths) else "short_reader"
        entries.append(entry(f"reader-{i}", rule, "reader", paths, [b["id"] for b in group], sizes,
                             sorted({m for p in paths for m in named.get(p, [])} | set(added)), hits))
    docs = [p for p, f in files.items() if p in wanted and f["kind"] != "code"]
    mentioned = sorted({m for p in wanted for m in named.get(p, [])})
    if docs or mentioned:
        entries.append(entry("docs", "docs", "docs", docs + [m for m in mentioned if m not in docs], sizes=sizes, mentions=mentioned, locks=hits))
    if again[1] if again is not None else not stories_skipped:
        entries.append(entry("stories", "stories", "stories"))
    probe = tests_files(facts, again)
    if probe:
        entries.append(entry("tests", "tests", "tests", probe, sizes=sizes, rules=deps.find(TESTS_RULES)))
    entries.append(entry("verifier", "verifier", "verifier"))
    return dict(mode="main" if len(files) < MAIN_BELOW else "subagents", entries=entries)


def prose(out):
    """The entry for the prose reader, which can only run once build has written DIR/prose.md."""
    return dict(mode="subagents", entries=[entry("prose", "prose", "prose", prose_md=os.path.join(out, "prose.md"),
                                                  review=os.path.join(out, "prose-review.json"))])


def escalation(plan, content, notes_dir):
    """The readers responsible for important files with an unwritten reason."""
    unresolved, important = set(), set()
    for n in content.get("nodes", []):
        if not n.get("important"):
            continue
        important.add(n["path"])
        claims = [claim["why"] for claim in [n, *n.get("looks", [])] if "why" in claim]
        if any(isinstance(w, dict) and w.get("unwritten") for claim in claims for w in C.whys(claim)):
            unresolved.add(n["path"])
    out = []
    for e in plan["entries"]:
        if e["role"] != "reader":
            continue
        paths = set(e["files"])
        if paths & unresolved or file_unwritten(notes_dir, e["id"], paths & important):
            model, effort, _ = TABLE["escalated"]
            out.append(dict(e, model=model, effort=effort))
    return dict(mode="subagents", entries=out)


def file_unwritten(notes_dir, entry_id, paths):
    if not paths:
        return False
    try:
        with open(os.path.join(notes_dir, entry_id + ".json"), encoding="utf-8") as fh:
            notes = json.load(fh)
    except (FileNotFoundError, ValueError):
        return False
    return isinstance(notes, list) and any(isinstance(n, dict) and n.get("path") in paths and n.get("unwritten") for n in notes)


def load(out, name):
    path = os.path.join(out, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write(out, name, data):
    with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    return data


def save(out, open_source):
    """Writes DIR/dispatch.json and empties DIR/notes, so merge only ever reads this round's notes."""
    facts, sources = load(out, "facts.json"), load(out, "sources.json")
    content, prev = load(out, "content.json"), load(out, "facts.prev.json")
    again = V.read_again(content, prev, facts, open_source(prev), open_source(facts))[:2] if content and prev else None
    shutil.rmtree(os.path.join(out, "notes"), ignore_errors=True)
    os.makedirs(os.path.join(out, "notes"))
    if os.path.exists(os.path.join(out, "escalate.json")):
        os.remove(os.path.join(out, "escalate.json"))
    return write(out, "dispatch.json", compute(facts, sources, again, bool(content and content.get("stories_skipped"))))


def escalate(out):
    """Writes DIR/escalate.json when there is something to run again. A round escalates once, so a later call returns nothing."""
    if os.path.exists(os.path.join(out, "escalate.json")):
        return dict(mode="subagents", entries=[])
    result = escalation(load(out, "dispatch.json"), load(out, "content.json"), os.path.join(out, "notes"))
    return write(out, "escalate.json", result) if result["entries"] else result
