"""What the authors wrote down next to a change. That is the KDoc, Javadoc and comments on each changed declaration, the ADRs and
docs they name, the commit messages and the pull request body. Read before the code, it says where a reason is written and at
which line, so the code is opened only where a summary needs more."""
import os
import re

import lang

ADR_NUMBER = re.compile(r"\bADR[- ]?0*(\d+)\b", re.I)
DOC_PATH = re.compile(r"[\w./-]+\.(?:md|adoc|yaml|yml)\b")


def comments_of(adapter, lines, d, members):
    """The doc comment of a declaration as {line, text}, and the comments in its body outside its members as [line, text] pairs."""
    doc = adapter.doc_comment(lines, d)
    kdoc = dict(line=doc[0], text=" ".join(w for i in doc if (w := adapter.words(lines[i - 1])))) if doc else None
    own = []
    for i in range(d["line"], d["end"] + 1):
        if any(m["start"] <= i <= m["end"] for m in members):
            continue
        comment = adapter.comment_at(lines, i)
        if comment and adapter.words(comment):
            own.append([i, adapter.words(comment)])
    return kdoc, own


def mentions(text, all_files):
    """Paths of the ADRs and docs a text names, by ADR number or by file name."""
    found = set()
    adrs = [f for f in all_files if "adr" in f.lower() and f.endswith(".md")]
    for n in ADR_NUMBER.findall(text):
        found.update(f for f in adrs if re.search(rf"(?:^|/)0*{int(n)}-[^/]*$", f))
    for p in DOC_PATH.findall(text):
        p = p.lstrip("./")
        found.update(f for f in all_files if f == p or f.endswith("/" + p))
    return sorted(found)


def compute(src, facts):
    """The content of sources.json for the changed non-test files of the facts."""
    changed = src.changed_lines()
    all_files = src.all_files()
    files = []
    for f in facts["files"]:
        if f["kind"] == "test" or f["status"] == "D":
            continue
        path, lines = f["path"], src.lines(f["path"])
        entry = dict(path=path)
        if f["kind"] == "code":
            touched = None if changed is None else changed.get(path, set())
            adapter = lang.adapter(path) or lang.generic
            decls = adapter.declarations(lines)
            out = []
            for d in decls:
                if touched is not None and not any(d["start"] <= i <= d["end"] for i in touched):
                    continue
                members = [m for m in decls if m is not d and d["line"] < m["line"] <= d["end"]]
                kdoc, own = comments_of(adapter, lines, d, members)
                item = dict(name=d["name"], lines=[d["start"], d["end"]])
                if kdoc:
                    item["kdoc"] = kdoc
                if own:
                    item["comments"] = own
                out.append(item)
            entry["declarations"] = out
            text = "\n".join([d["kdoc"]["text"] for d in out if "kdoc" in d] + [c for d in out for _, c in d.get("comments", [])])
            if adapter is lang.generic:
                # No declarations to read comments from, so the changed lines are searched as a config file's are
                text = "\n".join(t for i, t in enumerate(lines, 1) if touched is None or i in touched)
        else:
            if path.endswith(".md"):
                entry["headings"] = [[i, t] for i, t in enumerate(lines, 1) if re.match(r"#{1,6} ", t)]
            # Only the lines the change adds or alters, since a changelog names every ADR the project ever had
            touched = None if changed is None else changed.get(path, set())
            text = "\n".join(t for i, t in enumerate(lines, 1) if touched is None or i in touched)
        named = [m for m in mentions(text, all_files) if m != path]
        if named:
            entry["mentions"] = named
        files.append(entry)
    commits = [dict(sha=sha[:9], message=msg.strip()) for sha, msg in src.commit_messages()]
    return dict(head=facts["head"], pr_body=(facts.get("pr") or {}).get("body") or "", commits=commits, files=files,
                mentions=sorted({m for f in files for m in f.get("mentions", [])}))


def save(src, facts, out_dir):
    import json
    path = os.path.join(out_dir, "sources.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(compute(src, facts), fh, indent=1, ensure_ascii=False)
    return path
