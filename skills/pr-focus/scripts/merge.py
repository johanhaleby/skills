"""Fills the content file from the notes the readers wrote to DIR/notes, picking one reason per claim."""
import glob
import json
import os
import re

import content as C
import excerpts
from dispatch import load, write
from facts import unique_id

LINKABLE = ("adr", "doc")
TESTS_NOTES = "tests"


def rank(candidate):
    """Where a candidate stands in SOURCE_ORDER. An ADR or doc the change neither adds nor links to ranks after a code comment."""
    kind = candidate.get("source")
    if kind not in C.SOURCE_ORDER:
        return len(C.SOURCE_ORDER), 0
    at = C.SOURCE_ORDER.index(kind)
    if kind in LINKABLE and not candidate.get("linked"):
        return C.SOURCE_ORDER.index("comment") + 0.5, at
    return at, 0


def as_why(candidate):
    return {k: candidate[k] for k in ("source", "path", "sha", "quote", "text", "label") if candidate.get(k)}


def spellings(why):
    """The why as written, then with the comment marks off its quote, since a reader often copies the `//` along."""
    yield why
    quote = why.get("quote")
    if isinstance(quote, str):
        bare = C.flatten(quote.split("\n"))[0]
        if bare and bare != quote:
            yield dict(why, quote=bare)


def pick(candidates, own, src, pr, repo_url, rejected):
    """The why of one claim: the best candidate whose quote is where it says, else unwritten. A claim with no candidate keeps the
    reader's no_choice or unwritten."""
    for c in sorted(candidates, key=rank):
        first = None
        for why in spellings(as_why(c)):
            resolved, errors = C.resolve_why(src, pr, why, repo_url)
            if resolved and not errors:
                return why
            first = first or errors
        rejected.append(f"{c.get('node')} {c.get('for')}: {'; '.join(first)}")
    if not candidates and isinstance(own, dict) and ("no_choice" in own or own.get("unwritten")):
        return own
    about = own.get("about") if isinstance(own, dict) else None
    return dict(unwritten=True, about=about) if about else dict(unwritten=True)


def literal_selector(code, src, path):
    """A reader that wrote the line itself where a regex is expected gets it escaped, when only the escaped one finds it."""
    if not isinstance(code, dict):
        return code
    path = code.get("path", path)
    for key in ("block", "around"):
        if isinstance(code.get(key), str):
            escaped = dict(code, **{key: re.escape(code[key])})
            if isinstance(code.get("to"), str):
                escaped["to"] = re.escape(code["to"])
            if not resolves(src, path, code) and resolves(src, path, escaped):
                return escaped
    return code


def resolves(src, path, code):
    try:
        excerpts.resolve(src, path, code)
        return True
    except Exception:  # a pattern that matches nothing, or is no regex at all
        return False


def read_notes(notes_dir):
    """{entry id: [file objects]} and the notes files that could not be read. The tests notes are no file notes, `read_tests` has them."""
    notes, broken = {}, []
    for path in sorted(glob.glob(os.path.join(notes_dir, "*.json"))):
        entry_id = os.path.basename(path)[:-5]
        if entry_id == TESTS_NOTES:
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, list) or not all(isinstance(x, dict) and x.get("path") for x in data):
                raise ValueError("not a list of objects with a path")
            for key in ("looks", "why_candidates"):
                if not all(isinstance(x.get(key, []), list) and all(isinstance(y, dict) for y in x.get(key, [])) for x in data):
                    raise ValueError(f"{key} is not a list of objects")
            notes[entry_id] = data
        except ValueError as e:
            broken.append(f"{path}: {e}")
    return notes, broken


def valid_test(x):
    """Whether a tests note has an id, path, title and text, and lines and convention in the shape the page reads."""
    lines, convention = x.get("lines"), x.get("convention")
    return (all(isinstance(x.get(k), str) and x[k] for k in ("id", "path", "title", "text"))
            and (lines is None or (isinstance(lines, list) and len(lines) == 2 and all(isinstance(n, int) and not isinstance(n, bool) for n in lines)))
            and (convention is None or (isinstance(convention, dict) and isinstance(convention.get("path"), str) and isinstance(convention.get("line"), int))))


def read_tests(notes_dir):
    """(the valid entries of DIR/notes/tests.json, what could not be read). The entries are None when there is no file, so
    the earlier ones stay."""
    path = os.path.join(notes_dir, TESTS_NOTES + ".json")
    if not os.path.exists(path):
        return None, []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, list):
            raise ValueError("not a list")
    except ValueError as e:
        return None, [f"{path}: {e}"]
    good = [x for x in data if isinstance(x, dict) and valid_test(x)]
    return good, [f"{path}: entry {i} is malformed" for i, x in enumerate(data) if not (isinstance(x, dict) and valid_test(x))]


def merge(content, skeleton, notes, src, pr, repo_url):
    """Content with the summary, looks and whys of every file the notes cover, and a report of what the main session still owes."""
    report = dict(merged=[], skipped=[], missing=[], rejected=[], read_first=[], decisions=[], unwritten=[])
    templates = {n["path"]: n for n in skeleton["nodes"]}
    nodes = {n["path"]: n for n in content["nodes"] if n["path"] in templates}
    candidates = [c for entry in notes.values() for f in entry for c in f.get("why_candidates", [])]
    # Band readers come after the docs reader, so a file both describe keeps the band reader's summary and looks
    order = sorted(notes, key=lambda k: (k.startswith("reader"), k))
    described = {}
    for entry_id in order:
        for f in notes[entry_id]:
            path = f["path"]
            if f.get("read_first"):
                report["read_first"].append(path)
            if f.get("decision"):
                report["decisions"].append(f"{path}: {f['decision']}")
            if f.get("unwritten"):
                report["unwritten"] += [f"{path}: {u}" for u in f["unwritten"]]
            if path in templates and (f.get("summary") or f.get("skip")):
                described[path] = f
    skipped = {s["path"]: s for s in skeleton.get("skipped", [])}
    current_paths = templates.keys() | skipped.keys()
    skipped.update((s["path"], s) for s in content.get("skipped", []) if s["path"] in current_paths)
    retained_ids = {n["id"] for p, n in nodes.items() if not described.get(p, {}).get("skip")}
    taken = {n["id"] for n in content["nodes"]}
    for path, f in described.items():
        node = nodes.get(path)
        if f.get("skip"):
            skipped[path] = dict(path=path, reason=f["skip"])
            nodes.pop(path, None)
            report["skipped"].append(path)
            continue
        skipped.pop(path, None)
        if node is None:
            template = templates[path]
            node = nodes[path] = dict(template, id=unique_id(template["id"], taken))
        mine = [c for c in candidates if c.get("node") in (path, node["id"])]
        node["summary"] = f["summary"]
        node["why"] = pick([c for c in mine if c.get("for") == "summary"], f.get("why"), src, pr, repo_url, report["rejected"])
        looks = []
        own = f.get("why_candidates", [])
        for look in f.get("looks", []):
            look_id = look.get("id")
            claims = [c for c in own if look_id and c.get("for") == look_id and c.get("node") in (path, node["id"])]
            out = {k: v for k, v in look.items() if k not in ("id", "why")}
            out["why"] = pick(claims, look.get("why"), src, pr, repo_url, report["rejected"])
            if "code" in out:
                out["code"] = literal_selector(out["code"], src, path)
            looks.append(out)
        if looks:
            node["looks"] = looks
        report["merged"].append(path)
    order_of = [n["path"] for n in content["nodes"]]
    kept = [nodes[p] for p in order_of if p in nodes] + [n for p, n in nodes.items() if p not in order_of]
    numbered = {n["id"] for n in kept if not n.get("skim")}
    retained_numbered = numbered & retained_ids
    read_first = [i for i in content.get("read_first", []) if i in retained_numbered]
    reading = list(dict.fromkeys(read_first + [i for i in content.get("reading", []) if i in retained_numbered]))
    reading += [n["id"] for n in kept if n["id"] in numbered and n["id"] not in reading]
    out = dict(content, nodes=kept, skipped=list(skipped.values()), reading=reading,
               read_first=read_first)
    report["missing"] = [n["path"] for n in kept if n.get("summary") == "TODO" or "TODO" in json.dumps(n.get("looks", []))]
    return out, report


def save(out_dir, open_source):
    """Merges DIR/notes into DIR/content.json, starting from content.skeleton.json when there is no content yet."""
    facts, skeleton = load(out_dir, "facts.json"), load(out_dir, "content.skeleton.json")
    content = load(out_dir, "content.json") or skeleton
    notes, broken = read_notes(os.path.join(out_dir, "notes"))
    merged, report = merge(content, skeleton, notes, open_source(facts), facts.get("pr"), facts["repo_url"])
    found, unread = read_tests(os.path.join(out_dir, "notes"))
    if found is not None:
        merged["tests"] = found
    write(out_dir, "content.json", merged)
    report["broken"] = broken + unread
    return report
