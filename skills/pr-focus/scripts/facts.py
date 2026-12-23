"""Everything about a change that the code itself answers: which files changed, which class uses which, which band each
file sits in, and where the project states its architecture. An agent never writes these down, so they cannot drift."""
import json, os, re
from collections import defaultdict

import lang
import stored
from content import adr_label
from layers import Classifier, build_bands, common_prefix_all

DOC_EXT = (".md", ".adoc", ".rst", ".txt")
CONFIG_EXT = (".yaml", ".yml", ".json", ".xml", ".properties", ".toml", ".gradle", ".kts", ".sql", ".conf", ".tf")
DOC_DIR = re.compile(r"(^|/)(doc|docs|documentation)/")
CONFIG_DIR = re.compile(r"(^|/)(conf|config|configs|configuration)/")
TEST_SOURCE_SET = re.compile(r"(^|/)src/[^/]*[tT]est[^/]*/")
PROD_CONFIG_DIR = re.compile(r"(^|/)(prod|production)/")
ARCH_RULE = re.compile(r"layeredArchitecture|onionArchitecture|hexagonal|Architecture\.|assertArchitecture|Layer\(|\.layer\(|resideInAPackage|resideInAnyPackage|resideOutsideOfPackage|definedBy\(|whereLayer|dependOnClassesThat")


def changed_lines(f):
    """The lines a file changes: all of an added file, else the added or altered head lines and the deleted ones."""
    marks = f.get("marks") or {}
    if marks.get("new"):
        return f.get("lines", 0)
    return sum(b - a + 1 for a, b in marks.get("added", [])) + sum(n for _, n in marks.get("removed", []))

def kind_of(path):
    """Only source files in a test source set are tests. A config or doc file under a config folder such as `conf/test/` configures the
    test environment and stays a config file, unless it sits in a `src/test` source set."""
    if lang.is_test(path) and not (path.endswith(CONFIG_EXT + DOC_EXT) and CONFIG_DIR.search(path) and not TEST_SOURCE_SET.search(path)):
        return "test"
    return source_kind(path)


def source_kind(path):
    """The kind of a file apart from being a test."""
    if lang.is_code(path):
        return "code"
    if path.endswith(DOC_EXT) or (DOC_DIR.search(path) and path.endswith(CONFIG_EXT)):
        return "doc"
    return "config"


def stem(path):
    return os.path.basename(path).rsplit(".", 1)[0]


def default_title(path, kind):
    """A box's title when the content file gives none. Code shows the file name without its extension, an ADR shows `ADR 14`, and any
    other doc or config shows its file name."""
    if kind == "code":
        return stem(path)
    label = adr_label(path)
    return label if label.startswith("ADR ") else os.path.basename(path)


def evidence(src):
    """Lines of ArchUnit or Konsist rules and the module layout, as proof of how the project names its layers."""
    out = []
    for f in src.all_files():
        if not f.endswith(lang.jvm.EXTENSIONS):
            continue
        low = f.lower()
        if "arch" not in low and "konsist" not in low and "layer" not in low and "ArchTest" not in f:
            continue
        for i, t in enumerate(src.lines(f), 1):
            if ARCH_RULE.search(t):
                out.append(dict(path=f, line=i, text=t.strip()[:200]))
        if len(out) > 80:
            break
    modules = sorted({m for f in src.all_files() if f.endswith(("build.gradle", "build.gradle.kts", "pom.xml")) and (m := os.path.dirname(f))})
    return out[:80], modules


HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_diff(text, include_new=False):
    """{path: dict(new, added, removed)} from a `git diff -U0`. `added` is the ranges [first, last] of head lines the change adds or
    alters, `removed` the points [after, count] where a hunk only deletes lines, `after` being the head line the deleted lines sat
    below (0 for the top of the file). A hunk that replaces lines is marked as changed and not as removed, since the head has no
    line to show the old ones against. A file the change adds has `new` set and no ranges, since every line of it is added."""
    out, path, new, body = {}, None, False, 0
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            path, new, body = None, False, 0
        elif body > 0 and not line.startswith("@@ "):
            # A line of a hunk, which may read like a header (an added `++ x` is `+++ x`), so the counts of the hunk header decide
            if line.startswith(("+", "-")):
                body -= 1
            elif line.startswith(" "):
                body -= 2
        elif line.startswith("--- "):
            new = line[4:] == "/dev/null"
        elif line.startswith("+++ "):
            path = line[6:].rstrip("\t") if line.startswith("+++ b/") else None
            if path:
                out[path] = dict(new=new, added=[], removed=[])
        elif path and (m := HUNK.match(line)):
            old = int(m.group(1)) if m.group(1) is not None else 1
            start = int(m.group(2))
            count = int(m.group(3)) if m.group(3) is not None else 1
            body = old + count
            f = out[path]
            if f["new"] and not include_new:
                continue
            if count:
                if f["added"] and f["added"][-1][1] + 1 >= start:
                    f["added"][-1][1] = max(f["added"][-1][1], start + count - 1)
                else:
                    f["added"].append([start, start + count - 1])
            elif old:
                f["removed"].append([start, old])
    return out


def commentable_ranges(src, files):
    text = src.diff_text(context=3)
    if text is None:
        ranges = {}
        for f in files:
            if f["status"] == "A":
                count = len(src.text(f["path"]).splitlines())
                if count:
                    ranges[f["path"]] = [[1, count]]
        return ranges
    diff = parse_diff(text, include_new=True)
    return {path: f["added"] for path, f in diff.items() if f["added"]}


def marks_of(diff, row):
    """The line marks of one changed file. `diff` is the parsed diff, or None when the source has none, which is a fixture that adds
    every file."""
    if diff is None or row["status"] == "A":
        return dict(new=True, added=[], removed=[])
    return diff.get(row["path"]) or dict(new=False, added=[], removed=[])


def compute(src, rules=None, pr=None):
    changed = src.changed()
    main = src.main_code_files()
    # Beside code the scan reads, shell scripts are tooling, so they stay out of the bands
    tooling = lang.generic.SHELL if any(lang.adapter(f) is not lang.generic for f in main) else ()
    rows = [dict(path=p, status=s, kind="config" if p.endswith(tooling) and kind_of(p) == "code" else kind_of(p)) for s, p in changed]
    src.preload([r["path"] for r in rows if r["kind"] != "test" and r["status"] != "D"])
    # A file with no extension is code when its `#!` line names a language
    scripts = {}
    for r in rows:
        name = r["path"].rpartition("/")[2]
        if r["kind"] == "config" and r["status"] != "D" and "." not in name and name not in lang.BUILD_FILES:
            found = lang.script_language(r["path"], src.lines(r["path"]))
            if found:
                scripts[r["path"]] = found
                r["kind"] = "config" if tooling and found == "bash" else "code"
    # With no changed code outside the tests, the changed tests are what the map shows. `test` keeps them tests for the scripts that judge them.
    if not any(r["kind"] == "code" and r["status"] != "D" for r in rows):
        for r in rows:
            if r["kind"] == "test" and r["status"] != "D":
                r.update(kind=source_kind(r["path"]), test=True)
        main = main + [r["path"] for r in rows if r.get("test") and r["kind"] == "code"]
    code_rows = [r for r in rows if r["kind"] == "code" and r["status"] != "D"]
    src.preload(main)

    classifier = Classifier(src, rules)
    # Declarations, supertypes and uses of the whole main code, for the dependency edges and the calls through ports
    decl, pkg, supers, is_iface, uses, injected = {}, {}, {}, {}, defaultdict(dict), {}
    unresolved, unparsed = [], []
    for adapter in lang.ADAPTERS:
        g = adapter.edges(src, [f for f in main if lang.adapter(f) is adapter])
        decl.update(g["declares"])
        pkg.update(g["package"])
        supers.update(g["supertypes"])
        is_iface.update(g["interfaces"])
        uses.update(g["uses"])
        injected[adapter] = g["injected"]
        unresolved += g["unresolved"]
        unparsed += g["unparsed"]

    cpaths = [r["path"] for r in code_rows]
    changed_set = set(cpaths)
    def through_types(b, names):
        """The types of b that a uses when b's own class is not among them, so the arrow has to say which type it is about."""
        return sorted(set(names)) if stem(b) in decl[b] and stem(b) not in names else None

    edges = [dict(a=a, b=b, names=sorted(uses[a][b]), via=None, through=through_types(b, uses[a][b])) for a in cpaths for b in cpaths if b in uses[a]]
    direct = {(e["a"], e["b"]) for e in edges}
    # A call through a port: A names an interface this change does not touch, and what implements it leads to a changed class
    implementers = defaultdict(list)
    for f_ in main:
        for c, sups in supers[f_].items():
            for s_ in sups:
                implementers[s_].append(f_)
    for a in cpaths:
        for u in list(uses[a]):
            if u in changed_set or not is_iface[u]:
                continue
            for iface in sorted(is_iface[u] & set(uses[a][u])):
                for impl in implementers.get(iface, []):
                    if impl == a:
                        continue
                    # The implementer is itself changed, or it holds a changed class as an injected dependency: a delegates through the port
                    reach = [impl] if impl in changed_set else [y for y in uses[impl] if y in changed_set and y != a and injected[lang.adapter(impl)](impl, y)]
                    for b in reach:
                        if (a, b) not in direct:
                            edges.append(dict(a=a, b=b, names=[], via=iface, through=None))
                            direct.add((a, b))

    placed = {p: classifier.place(p) for p in cpaths}
    bands, against = build_bands(placed, [(e["a"], e["b"]) for e in edges])
    arch_lines, modules = evidence(src)
    roots = {m or ".": "/".join(r) for m, r in classifier.root.items()}
    for b in bands:
        b["pkg"] = band_label([rel_dir(p, roots) for p in b["paths"]]) or b["pkg"]

    text = src.diff_text()
    diff = None if text is None else parse_diff(text)
    files = []
    for r in rows:
        f = dict(r)
        if r["status"] != "D":
            f["marks"] = marks_of(diff, r)
            if f["marks"]["new"] and r["kind"] != "test":
                f["lines"] = len(src.lines(r["path"]))
        if r["kind"] == "code" and r["status"] != "D":
            f.update(declares=sorted(decl.get(r["path"], ())), package=pkg.get(r["path"], ""), lang=scripts.get(r["path"]) or lang.lang(r["path"]),
                     title=default_title(r["path"], "code"), place=placed[r["path"]],
                     band=next(b["id"] for b in bands if r["path"] in b["paths"]))
        elif r["kind"] in ("doc", "config") and r["status"] != "D":
            f.update(lang=scripts.get(r["path"]) or lang.lang(r["path"]), title=default_title(r["path"], r["kind"]))
        files.append(f)
    styles = sorted({v for v in classifier.style.values()})
    notes = [f"{what}: {', '.join(blind)}." for what, found in (
        ("These files load code by a path the scan cannot resolve, so arrows from them may be missing", unresolved),
        ("These files could not be parsed, so they have no arrows", unparsed)) if (blind := sorted(set(found) & changed_set))]
    unread = sorted(p for p in changed_set if lang.adapter(p) in (lang.generic, None))
    if unread:
        languages = ", ".join(sorted({lang.generic.SPOKEN[scripts.get(p) or lang.lang(p)] for p in unread}))
        shown = ", ".join(unread[:10]) + (f" and {len(unread) - 10} more" if len(unread) > 10 else "")
        notes.append(f"Arrows and callers are not computed for {languages} files: {shown}.")
    stored_data = stored.collect(src)
    extra = {} if stored_data is None else dict(stored_data=stored_data)
    return dict(**extra, **(dict(notes=notes) if notes else {}), head=src.head, base=src.base, repo_url=src.repo_url, files=files, edges=edges, bands=bands,
                against_band_order=[list(x) for x in against],
                architecture=dict(detected_style=classifier.style_of_project(cpaths), styles_by_module=classifier.style,
                                  roots=roots,
                                  rule_lines=arch_lines, modules=modules),
                pr=pr)


def rel_dir(path, roots):
    """The directory of a code file below its module's package root (the longest root that holds it), as the page shows it."""
    d = lang.syntax(path).rel_dir(os.path.dirname(path))
    best = max((r.strip("/") for r in roots.values() if r and (d == r.strip("/") or d.startswith(r.strip("/") + "/"))), key=len, default=None)
    return d[len(best):].lstrip("/") if best else d


def band_label(dirs):
    """The one directory a band sits in, or the two busiest ones when its files are spread."""
    common = common_prefix_all(dirs)
    distinct = sorted(set(dirs), key=lambda d: (-dirs.count(d), d))
    if len(distinct) == 1 or len(common.split("/")) >= 2:
        return common
    shown = distinct[:2]
    more = len(distinct) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def short_id(path, kind, taken):
    """A node id that the content file's id rule accepts, lower-case letters and digits starting with a letter, unique among `taken`."""
    s = re.sub(r"[^a-z0-9]", "", default_title(path, kind).lower())
    if not s[:1].isalpha():
        s = "f" + s
    return unique_id(s, taken)


def unique_id(base, taken):
    s, k = base, 2
    while s in taken:
        s = f"{base}{k}"
        k += 1
    taken.add(s)
    return s


def lock_hits(facts, path):
    """The lock hits of one file, which `skeleton` gives a look each and `validate` asks the content file to cover."""
    return [h for h in (facts.get("locks") or {}).get("hits", []) if h["path"] == path]


def is_production_config(f):
    """A config file under a `prod` or `production` folder, which can hold the secrets the real system runs with."""
    return f["kind"] == "config" and f["path"].endswith(CONFIG_EXT) and bool(PROD_CONFIG_DIR.search(f["path"]))


def skeleton(facts):
    """A content file with every changed file as a node and every prose field marked TODO. A production config file gets no node, since its
    excerpt would put the configuration on a published page, and is listed under `skipped` instead."""
    taken, nodes = set(), []
    for f in facts["files"]:
        if f["kind"] in ("test",) or f["status"] == "D" or is_production_config(f):
            continue
        nodes.append(dict(id=short_id(f["path"], f["kind"], taken), path=f["path"],
                          summary="TODO", why="TODO", looks=[dict(title="TODO", text="TODO", why="TODO", code={"whole": True})]))
    todo = stored.todo(facts)
    for n in nodes:
        for h in lock_hits(facts, n["path"]):
            n["looks"].append(dict(title="TODO", text="TODO", why="TODO", code={"lines": [h["line"], h["line"]]}))
    return dict(
        **(dict(stored_data=todo) if todo else {}),
        title="TODO", architecture=dict(style=facts["architecture"]["detected_style"], source="TODO"),
        executive_summary=dict(heading="TODO", paragraphs=["TODO", "TODO"]),
        stories=[], reading=[n["id"] for n in nodes], read_first=[], skim=dict(items=["TODO"]),
        skipped=[dict(path=f["path"], reason="deleted") for f in facts["files"] if f["status"] == "D" and f["kind"] != "test"]
                + [dict(path=f["path"], reason="production configuration, left off the page")
                   for f in facts["files"] if f["status"] != "D" and is_production_config(f)],
        nodes=nodes)


def save(facts, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "facts.json"), "w") as fh:
        json.dump(facts, fh, indent=1)
    sk = os.path.join(out_dir, "content.skeleton.json")
    with open(sk, "w") as fh:
        json.dump(skeleton(facts), fh, indent=1)
    return sk
