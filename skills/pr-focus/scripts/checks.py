"""Three facts that other skills' scripts compute, run by `facts` and stored in facts.json: where the change adds a pessimistic lock,
which boundary edges it adds to a cycle, and which diagrams the repository already holds for the code it changes. Nothing here
judges. The page shows what each script found, and a review does the judging.

Each script runs once, on the commit range and never on the working tree, and its wall time goes in `timings` so a slow one shows."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import deps

LOCK_HITS = "oversight/scripts/lock-hits.py"
BOUNDARY_CYCLES = "oversight/scripts/boundary-cycles.py"
FIND_LENSES = "visual-recap/scripts/find_lenses.py"
# The stories finder belongs to the domain-storytelling skill, which lives in the public repository, so it is looked for where build.py looks for story2egn.py
STORIES = [os.environ.get("REVIEW_MAP_FIND_STORIES", ""), os.path.expanduser("~/.claude/skills/domain-storytelling/scripts/find_stories.py"),
           os.path.join(deps.ROOT, "domain-storytelling", "scripts", "find_stories.py")]
CYCLE_CLASSES = ("new_cycle", "new_mutual", "deepens")
# A diagram's file names, the only files the two finders read
DIAGRAM_NAMES = ("manifest.json", "drawn.graph.json")
DIAGRAM_SUFFIXES = (".egn", ".egn.svg", ".dst", ".dst.svg")
# A class name this short or a single plain word names half the stories of a domain, so only a compound name or a path counts
MIN_NAME = 6


def run(args, cwd=None):
    """(stdout, error). The error is None on success."""
    done = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", cwd=cwd)
    return (done.stdout, None) if done.returncode == 0 else ("", (done.stderr.strip() or f"exit {done.returncode}").splitlines()[-1])


def script_json(args, cwd=None):
    out, error = run([sys.executable] + args, cwd)
    if error:
        return None, error
    try:
        return json.loads(out), None
    except ValueError as e:
        return None, f"not JSON: {e}"


def timed(timings, name, fn):
    start = time.monotonic()
    try:
        return fn()
    finally:
        timings[name] = round(time.monotonic() - start, 2)


# --- locks ---------------------------------------------------------------------------------------------------------------------
def locks(repo, base, head, placeable):
    """`lock-hits.py` over the change. A hit is an added lock construct (`kind` added) or an added call to a method that holds a lock
    (`kind` caller). It shows on the card of its file, so hits in a file with no box are counted as unplaced."""
    script = deps.find(LOCK_HITS)
    if not script:
        return dict(error="lock-hits.py was not found, so locks are not searched", hits=[], unplaced=0)
    data, error = script_json([script, "--repo", repo, "--base", base, "--head", head])
    if error:
        return dict(error=error, hits=[], unplaced=0)
    every = [dict(h, kind="added") for h in data["added"]] + [dict(c, kind="caller") for c in data["callers"]]
    hits = [h for h in every if h["path"] in placeable]
    return dict(hits=hits, unplaced=len(every) - len(hits))


# --- cycles --------------------------------------------------------------------------------------------------------------------
def load_cycles_module(script):
    spec = importlib.util.spec_from_file_location("boundary_cycles", script)
    mod = importlib.util.module_from_spec(spec)
    # The script imports its sibling `unpiped`
    folder = os.path.dirname(script)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    spec.loader.exec_module(mod)
    return mod


def cycles(repo, base, head, code_paths, uses):
    """`boundary-cycles.py` for each `--detect` run the change touches. `--detect` and not the bands, since a band is an architecture
    layer and a boundary is a bounded context or a feature folder, which the script finds from ArchUnit slices and directory names.
    `uses` maps a changed file to the changed files it uses, which is how the end of an edge in the second boundary is found."""
    script = deps.find(BOUNDARY_CYCLES)
    if not script:
        return dict(error="boundary-cycles.py was not found, so cycles are not searched", runs=[], edges=[])
    found, error = script_json([script, "--repo", repo, "--head", head, "--detect"])
    if error:
        return dict(error=error, runs=[], edges=[])
    bc = load_cycles_module(script)
    out, ran, skipped = [], [], []
    for run_globs in found["runs"]:
        bounds = bc.Boundaries(run_globs)
        owner = {}
        for p in code_paths:
            try:
                d = bounds.directory_of(p)
            except bc.GitError:
                d = None
            if d:
                owner[p] = bc.node_id(d)
        if not owner:
            skipped.append(run_globs)
            continue
        ran.append(run_globs)
        args = [script, "--repo", repo, "--base", base, "--head", head, "--format", "json"]
        for g in run_globs:
            args += ["--boundary", g]
        report, error = script_json(args)
        if error:
            return dict(error=error, runs=ran, edges=out)
        for e in report["added_edges"]:
            if e["class"] not in CYCLE_CLASSES:
                continue
            sources = [s for s in e["imports"] if s["file"] in code_paths]
            a = sources[0]["file"] if sources else None
            b = next((t for t in uses.get(a, []) if owner.get(t) == e["to"]), None) if a else None
            out.append(dict(**{"from": e["from"], "to": e["to"]}, cls=e["class"], run=run_globs, imports=e["imports"][:10],
                            count=len(e["imports"]), cycle=[h["from"] for h in e["shortest_cycle"]] + [e["from"]], a=a, b=b))
    return dict(runs=ran, skipped=skipped, containers=found.get("containers", []), edges=out)


# --- diagrams ------------------------------------------------------------------------------------------------------------------
def export_diagram_files(repo, head, into):
    """The files the finders read, as they are at head. A working tree may sit at another commit, and the export is a few files."""
    listing, error = run(["git", "ls-tree", "-r", "--name-only", head], repo)
    if error:
        return [error]
    paths = [p for p in listing.splitlines() if os.path.basename(p) in DIAGRAM_NAMES or p.endswith(DIAGRAM_SUFFIXES)]
    if not paths:
        return []
    archive = subprocess.run(["git", "archive", head, "--"] + paths, cwd=repo, capture_output=True)
    if archive.returncode:
        return [archive.stderr.decode("utf-8", "replace").strip().splitlines()[-1]]
    done = subprocess.run(["tar", "-x", "-C", into], input=archive.stdout, capture_output=True)
    return [] if done.returncode == 0 else ["tar failed"]


def names_of(changed):
    """Changed files by the name a diagram may use for them, the file name without its extension."""
    return {p: os.path.basename(p).rsplit(".", 1)[0] for p in changed}


def covers(text, path, name):
    if path in text:
        return "path"
    compound = len(name) >= MIN_NAME and re.search(r"[a-z][A-Z]", name)
    return "name" if compound and re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text) else None


def last_commit(repo, head, path):
    out, _ = run(["git", "log", "-1", "--format=%h", head, "--", path], repo)
    return out.strip() or None


def diagrams(repo, head, changed):
    """Lenses and stories the repository holds at head, and the changed files each one names. A diagram stores no list of the files it covers,
    so a changed file counts when the diagram's own text holds its path or its class name. That is a match by name, and the page says so."""
    stories_script = next((p for p in STORIES if p and os.path.exists(p)), None)
    notes = [] if stories_script else ["find_stories.py was not found, so stories are not searched"]
    lenses_script = deps.find(FIND_LENSES)
    if not lenses_script:
        notes.append("find_lenses.py was not found, so lenses are not searched")
    names = names_of(changed)
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        errors = export_diagram_files(repo, head, tmp)
        if errors:
            return dict(error=errors[0], items=[], notes=notes)
        lenses, error = script_json([lenses_script, tmp, "--json"]) if lenses_script else (None, None)
        if error:
            notes.append(f"find_lenses.py failed: {error}")
        for lens in (lenses or {}).get("lenses", []):
            text = ""
            graph = os.path.join(tmp, os.path.dirname(lens["path"]), "drawn.graph.json")
            if os.path.exists(graph):
                with open(graph, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            hits = {p: how for p in changed if (how := covers(text, p, names[p]))}
            if hits:
                found.append(dict(kind="lens", path=lens["path"], title=os.path.dirname(lens["path"]) or lens["path"],
                                  commit=lens.get("headSha"), copy=None if lens.get("marked") is None else ("pull request" if lens["marked"] else "documentation"),
                                  covers=hits))
        if stories_script:
            stories, error = script_json([stories_script, tmp, "--json"])
            if error:
                notes.append(f"find_stories.py failed: {error}")
            for story in (stories or {}).get("stories", []):
                with open(os.path.join(tmp, story["path"]), encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                hits = {p: how for p in changed if (how := covers(text, p, names[p]))}
                if hits:
                    found.append(dict(kind="story", path=story["path"], title=story["title"], commit=last_commit(repo, head, story["path"]),
                                      copy=None, covers=hits))
    return dict(items=found, notes=notes)


def compute(src, files, edges):
    """The three facts for a git source, and what each took. `files` is facts["files"] and `edges` is facts["edges"]."""
    repo, head, base = src.cwd, src.head, src.base_source().head
    timings = {}
    live = [f for f in files if f["kind"] != "test" and not f.get("test") and f["status"] != "D"]
    code = {f["path"] for f in live if f["kind"] == "code"}
    uses = {}
    for e in edges:
        uses.setdefault(e["a"], []).append(e["b"])
    out = dict(
        locks=timed(timings, "locks", lambda: locks(repo, base, head, {f["path"] for f in live})),
        cycles=timed(timings, "cycles", lambda: cycles(repo, base, head, code, uses)),
        diagrams=timed(timings, "diagrams", lambda: diagrams(repo, head, code)))
    out["timings"] = timings
    return out
