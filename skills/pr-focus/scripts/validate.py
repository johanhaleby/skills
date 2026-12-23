"""Checks a content file against the facts of the change and the files at the head. Errors stop the build, warnings do not."""
import json
import os
import re

import content as C
import callers
import excerpts
import lang
import stored
import tested_by

TOP = {"title", "page_title", "architecture", "executive_summary", "stories_intro", "stories", "stories_skipped", "read_first",
       "reading", "skim", "skipped", "nodes", "stored_data", "tests"}
NODE = {"id", "path", "title", "important", "skim", "tag", "anchor", "summary", "why", "looks"}
LOOK = {"title", "text", "why", "code", "callers", "named_tests"}
NAMED_TEST = {"path", "method", "line", "how"}
STYLES = ("hexagonal", "layered", "feature-folders", "unstructured")
CHOICE_WORDS = re.compile(r"\b(so that|because|since|in order to|to avoid|to keep|instead of|rather than|must|never|only (?:when|if|after))\b",
                          re.I)
ID = re.compile(r"^[a-z][a-z0-9]*$")


def selector_keys(sel):
    return [k for k in ("lines", "block", "around", "section", "whole") if k in sel]


def lock_coverage(content, facts, src):
    """{(path, line)} of the lock hits that some look's excerpt covers."""
    hits = {(h["path"], h["line"]) for h in (facts.get("locks") or {}).get("hits", [])}
    out = set()
    for n in content.get("nodes", []):
        for l in n.get("looks", []):
            if not isinstance(l.get("code"), dict) or not any(p == l["code"].get("path", n.get("path")) for p, _ in hits):
                continue
            try:
                ex = excerpts.resolve(src, l["code"].get("path", n["path"]), l["code"])
            except Exception:
                continue
            out |= {(p, ln) for p, ln in hits if p == ex["path"] and ex["start"] <= ln <= ex["end"]}
    return out


def check(content, facts, src, content_dir="."):
    E, W = [], []

    def err(where, msg):
        E.append(f"{where}: {msg}")

    for k in content:
        if k not in TOP:
            err("content", f"unknown key {k!r}")
    if "TODO" in json.dumps(content):
        err("content", "still holds TODO from the skeleton")
    for k in ("title", "architecture", "executive_summary", "skim", "nodes", "reading"):
        if k not in content:
            err("content", f"missing {k}")
    if E:
        return E, W

    files = {f["path"]: f for f in facts["files"]}
    wanted = {p for p, f in files.items() if f["kind"] != "test" and f["status"] != "D"}
    repo_url, pr = facts["repo_url"], facts.get("pr")

    # nodes
    nodes, by_path = {}, {}
    for i, n in enumerate(content["nodes"]):
        w = f"nodes[{i}] {n.get('id', '?')}"
        for k in n:
            if k not in NODE:
                err(w, f"unknown key {k!r}")
        nid = n.get("id", "")
        if not ID.match(nid):
            err(w, "id is lower-case letters and digits, starting with a letter")
        if nid in nodes:
            err(w, "duplicate id")
        nodes[nid] = n
        path = n.get("path")
        if path not in wanted:
            err(w, f"path {path!r} is not a changed non-test file of this PR")
        elif path in by_path:
            err(w, f"path {path} already has the box {by_path[path]}: one box per file")
        else:
            by_path[path] = nid
        if not str(n.get("summary", "")).strip():
            err(w, "summary is empty")
        check_why(w, n.get("why"), "summary", n.get("summary", ""), src, pr, repo_url, err, W)
        looks = n.get("looks")
        if not looks:
            err(w, "needs at least one look")
        for j, l in enumerate(looks or []):
            lw = f"{w} look[{j}]"
            for k in l:
                if k not in LOOK:
                    err(lw, f"unknown key {k!r}")
            if not str(l.get("title", "")).strip() or not str(l.get("text", "")).strip():
                err(lw, "title and text are both needed")
            check_why(lw, l.get("why"), "text", l.get("text", ""), src, pr, repo_url, err, W)
            code = l.get("code")
            if code is not None:
                if len(selector_keys(code)) != 1:
                    err(lw, f"code names exactly one of lines, block, around, section or whole, got {selector_keys(code)}")
                else:
                    try:
                        ex = excerpts.resolve(src, code.get("path", path), code)
                        # A whole file, or a block with `to`, is meant to span several declarations
                        spans = code.get("whole") or ("block" in code and code.get("to") is not None)
                        adapter = lang.adapter_of_lang(ex["lang"])
                        if adapter and not spans:
                            more = adapter.declarations_after_first(src.lines(ex["path"]), ex["start"], ex["end"])
                            if more:
                                W.append(f"{lw}: lines {ex['start']} to {ex['end']} run into the next declaration at line {more[0]}, "
                                         f"check the excerpt ends where the look's code does")
                        if l.get("callers") is False and adapter and adapter.opens_on_function(ex["text"]):
                            W.append(f"{lw}: callers is false on an excerpt that opens on a function, keep \"Called from\" "
                                     f"unless the built list is wrong, and say why in the report")
                    except Exception as e:
                        err(lw, f"code does not resolve: {e}")
            if l.get("callers") is not None and l["callers"] is not False:
                if code is None:
                    err(lw, "callers needs a code excerpt")
                c = l["callers"]
                sym = c if isinstance(c, str) else c.get("symbol") if isinstance(c, dict) else None
                if not sym:
                    err(lw, "callers is a symbol name, {symbol, receiver} or false")
    check_named_tests(nodes, src, err)
    covered = lock_coverage(content, facts, src)
    for h in (facts.get("locks") or {}).get("hits", []):
        if h["path"] in by_path and (h["path"], h["line"]) not in covered:
            err(f"nodes {by_path[h['path']]}", f"has no look over line {h['line']}, where the change adds a lock ({h['text'][:60]}). "
                f"Add a look whose code covers it and says what the lock protects and why it is not @Version")
    for p in sorted(wanted - set(by_path)):
        skipped = {s.get("path") for s in content.get("skipped", [])}
        if p not in skipped:
            err("nodes", f"{p} has no box and is not listed under skipped with a reason")
    for s in content.get("skipped", []):
        if s.get("path") not in files or not str(s.get("reason", "")).strip():
            err("skipped", f"{s.get('path')!r} needs to be a changed file with a reason")

    # reading order
    reading, read_first = content["reading"], content.get("read_first", [])
    for nid in reading + read_first:
        if nid not in nodes:
            err("reading", f"{nid!r} is not a node")
    for nid in read_first:
        if nodes.get(nid, {}).get("skim"):
            err("read_first", f"{nid} is a skim box")
    if reading[:len(read_first)] != read_first:
        err("reading", "starts with the read_first nodes, in their order")
    numbered = {i for i, n in nodes.items() if not n.get("skim")}
    if len(reading) != len(set(reading)) or set(reading) != numbered:
        missing, extra = sorted(numbered - set(reading)), sorted(set(reading) - numbered)
        err("reading", f"lists every node that is not skim, once each (missing {missing}, extra {extra})")
    imp = [i for i, n in nodes.items() if n.get("important")]
    if not imp:
        err("nodes", "at least one node is important, so the map has its big boxes")
    if len(imp) > 4:
        W.append(f"{len(imp)} important nodes: a map with more than four big boxes stops saying which matter")

    # architecture
    a = content["architecture"]
    if a.get("style") not in STYLES:
        err("architecture", f"style is one of {', '.join(STYLES)}")
    elif a["style"] != facts["architecture"]["detected_style"]:
        W.append(f"architecture.style is {a['style']} and the code reads as {facts['architecture']['detected_style']}")
    src_w = a.get("source")
    if src_w is None:
        if facts["architecture"]["detected_style"] != "unstructured":
            err("architecture", "needs a source (a rule file, an ADR or a doc) or {unwritten: true}")
    else:
        r, es = C.resolve_why(src, pr, src_w, repo_url)
        for e in es:
            err("architecture.source", e)

    # prose
    ex = content["executive_summary"]
    if not str(ex.get("heading", "")).strip() or not ex.get("paragraphs"):
        err("executive_summary", "needs a heading and paragraphs")
    elif not 2 <= len(ex["paragraphs"]) <= 7:
        W.append("executive_summary: two to seven paragraphs read as a summary")
    if not content["skim"].get("items"):
        err("skim", "needs items")

    # stories
    stories = content.get("stories", [])
    if not stories and not str(content.get("stories_skipped", "")).strip():
        err("stories", "needs at least one story, or stories_skipped with the reason there is none")
    for i, s in enumerate(stories):
        w = f"stories[{i}]"
        if bool(s.get("spec")) == bool(s.get("svg")):
            err(w, "names exactly one of spec and svg")
            continue
        ref = s.get("spec") or s.get("svg")
        full = os.path.join(content_dir, ref)
        if not os.path.exists(full):
            err(w, f"{ref} does not exist")
        elif s.get("spec"):
            spec = json.load(open(full))
            if not any(x.get("changed") for x in spec.get("sentences", [])):
                err(w, "marks no sentence as changed: the story shows what the PR touches")
        if not s.get("where"):
            err(w, "where lists the code behind each step")
        for x in s.get("where", []):
            if not isinstance(x.get("step"), int) or not str(x.get("text", "")).strip():
                err(w, "each where entry has a step number and text")

    stored.check(content, facts, src, err)
    check_tests(content.get("tests", []), src, err, W)

    # references and prose
    texts = [ex.get("heading", ""), *ex.get("paragraphs", []), content.get("stories_intro", ""), *content["skim"].get("items", []),
             *[n.get("summary", "") for n in nodes.values()],
             *[t for n in nodes.values() for l in n.get("looks", []) for t in (l.get("title", ""), l.get("text", ""))],
             *[x.get("text", "") for s in stories for x in s.get("where", [])]]
    for t in texts:
        for ref in re.findall(r"\[\[([^\]|]+)", t):
            if ref not in nodes:
                err("prose", f"[[{ref}]] is not a node")
    for pair in facts.get("against_band_order", []):
        W.append(f"edge against the band order: {pair[0].rsplit('/', 1)[-1]} uses {pair[1].rsplit('/', 1)[-1]}")
    return E, W


def check_named_tests(nodes, src, err):
    """Each `named_tests` entry of a look names one test method at head."""
    tested = tested_by.TestedBy(callers.Callers(src))
    for nid, n in nodes.items():
        for j, l in enumerate(n.get("looks") or []):
            w = f"nodes {nid} look[{j}] named_tests"
            entries = l.get("named_tests", [])
            if not isinstance(entries, list):
                err(w, "is a list")
                continue
            for t in entries:
                if (not isinstance(t, dict) or set(t) - NAMED_TEST or not isinstance(t.get("how", ""), str)
                        or not all(isinstance(t.get(k), str) and t[k].strip() for k in ("path", "method"))):
                    err(w, "each entry is {path, method}, with an optional line and how")
                    continue
                try:
                    tested.named(t["path"], t["method"], t.get("line"))
                except ValueError as e:
                    err(w, str(e))


def check_tests(entries, src, err, W):
    """Each tests entry names a file at head, with lines inside it, and a title and text. A convention that is gone is a warning."""
    for i, t in enumerate(entries):
        w = f"tests[{i}] {t.get('id', '?')}"
        if not str(t.get("title", "")).strip() or not str(t.get("text", "")).strip():
            err(w, "needs a title and text")
        if not src.exists(t.get("path", "")):
            err(w, f"{t.get('path')} is not at the head")
        elif t.get("lines"):
            total = len(src.lines(t["path"]))
            first, last = t["lines"]
            if not 1 <= first <= last <= total:
                err(w, f"lines {first}-{last} are outside {t['path']}, which has {total} lines")
        convention = t.get("convention")
        if convention and not src.exists(convention.get("path", "")):
            W.append(f"{w}: convention {convention.get('path')} is not at the head")


def check_why(where, w, field, text, src, pr, repo_url, err, W):
    if w is None:
        err(where, f"needs a why for the {field}: a source, unwritten, or no_choice with the reason it states no choice")
        return
    for one in C.whys(w):
        r, es = C.resolve_why(src, pr, one, repo_url)
        for e in es:
            err(where, f"why: {e}")
        if r and r["kind"] == "no_choice" and CHOICE_WORDS.search(C.plain(text)):
            W.append(f"{where}: the {field} says no_choice and reads like a design choice ({CHOICE_WORDS.search(text).group(0)!r}), check it needs a why")


def read_again(content, prev_facts, facts, prev_src, src):
    """(files, stories, lines) since the head the content file was written for: the changed files to read again, the indexes of the
    stories to redraw, and one line per reason. A quote that no longer matches is already an error of check."""
    out, files, redraw = [], set(), []
    before = {f["path"] for f in prev_facts["files"]}
    nodes = {n.get("path"): n.get("id") for n in content.get("nodes", [])}
    moved = src.changed_between(prev_facts["head"])
    for path in sorted(set(nodes) & moved):
        out.append(f"{nodes[path]}: {path} changed")
        files.add(path)
    for f in facts["files"]:
        if f["kind"] != "test" and f["status"] != "D" and f["path"] not in before and f["path"] not in nodes:
            out.append(f"new file {f['path']}")
            files.add(f["path"])
    changed_names = {n.get("title") or os.path.splitext(os.path.basename(n["path"]))[0]
                     for n in content.get("nodes", []) if n.get("path") in moved}
    for k, s in enumerate(content.get("stories", [])):
        texts = " ".join(x.get("text", "") for x in s.get("where", []))
        hit = sorted(c for c in changed_names if re.search("`" + re.escape(c) + "[`.]", texts))
        if hit:
            out.append(f"stories[{k}]: its where names {', '.join(hit)}, which changed")
            redraw.append(k)
    for n in content.get("nodes", []):
        for j, l in enumerate(n.get("looks", [])):
            code = l.get("code")
            if not code:
                continue
            path = code.get("path", n.get("path"))
            if path not in moved:
                continue
            try:
                old, new = excerpts.resolve(prev_src, path, code), excerpts.resolve(src, path, code)
            except Exception:
                continue  # A selector that fails at the head is an error of check, and one that failed before has nothing to compare
            if old["text"] != new["text"]:
                at = "" if (old["start"], old["end"]) == (new["start"], new["end"]) else f", now lines {new['start']} to {new['end']}"
                out.append(f"{n.get('id')} look[{j}]: the code of lines {old['start']} to {old['end']} changed{at}")
                files.add(n.get("path"))
    return files, redraw, out


def since(content, prev_facts, facts, prev_src, src):
    return read_again(content, prev_facts, facts, prev_src, src)[2] + stored.since(prev_facts, facts)
