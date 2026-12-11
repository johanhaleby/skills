"""Cutting a code excerpt out of a file at the head, from a selector written in the content file."""
import re

import lang


def find(lines, pattern, start=1):
    rx = re.compile(pattern)
    for i in range(start, len(lines) + 1):
        if rx.search(lines[i - 1]):
            return i
    raise KeyError(f"no line matches {pattern!r}")


def heading_at(lines, heading, start=1):
    """The line and level of a markdown heading, written with its hashes, such as `## Decision`, or as its text alone."""
    text = heading.strip()
    if text.startswith("#"):
        i = find(lines, "^" + re.escape(text) + r"\s*$", start)
    else:
        i = find(lines, r"^#{1,6}\s+" + re.escape(text) + r"\s*#*\s*$", start)
    return i, len(lines[i - 1]) - len(lines[i - 1].lstrip("#"))


def markdown_section(lines, heading, last=None):
    """From a heading to the line before the next heading of the same or a higher level."""
    s, level = heading_at(lines, heading)
    e0, level = heading_at(lines, last, s) if last else (s, level)
    e = len(lines)
    for i in range(e0, len(lines)):
        h = lines[i]
        if h.startswith("#") and len(h) - len(h.lstrip("#")) <= level:
            e = i
            break
    while e > s and not lines[e - 1].strip():
        e -= 1
    return s, e


def whole(lines):
    s = next(i for i, t in enumerate(lines, 1) if t.strip() and not t.startswith(("package ", "import ")))
    e = max(i for i, t in enumerate(lines, 1) if t.strip())
    return s, e


def resolve(src, path, sel):
    """sel is one of {lines:[s,e]}, {block:regex, to:regex|int}, {around:regex, before:n, after:n}, {section:heading, last:heading},
    {whole:true}. Returns dict(path, start, end, lang, text)."""
    lines = src.lines(path)
    try:
        if "lines" in sel:
            s, e = sel["lines"]
        elif "block" in sel:
            s, e = (lang.generic if lang.script_language(path, lines) else lang.syntax(path)).block(lines, find(lines, sel["block"]))
            to = sel.get("to")
            if to is not None:
                e = to if isinstance(to, int) else find(lines, to)
        elif "around" in sel:
            i = find(lines, sel["around"])
            s, e = max(1, i - sel.get("before", 0)), min(len(lines), i + sel.get("after", 0))
        elif "section" in sel:
            s, e = markdown_section(lines, sel["section"], sel.get("last"))
        elif sel.get("whole"):
            s, e = whole(lines)
        else:
            raise KeyError("a selector needs one of lines, block, around, section or whole")
    except KeyError as err:
        raise KeyError(f"{path}: {err.args[0]}") from None
    if not (1 <= s <= e <= len(lines)):
        raise KeyError(f"{path}: lines {s} to {e} are outside the file ({len(lines)} lines)")
    return dict(path=path, start=s, end=e, lang=lang.script_language(path, lines) or lang.lang(path), text="\n".join(lines[s - 1:e]))


def github_url(repo_url, ex):
    plain = "?plain=1" if ex["path"].endswith(".md") else ""
    return f'{repo_url}{ex["path"]}{plain}#L{ex["start"]}-L{ex["end"]}'


def marks_in(marks, start, end):
    """What the page needs to mark the lines start to end of a file, from its `marks` in the facts: `new` for a file the change adds,
    else `chg` (ranges of added or changed head lines inside the excerpt) and `rm` (points [after, count] where lines were deleted,
    from the line above the excerpt to its last line). Empty when the file is not part of the change or nothing in range changed."""
    if not marks:
        return {}
    if marks["new"]:
        return dict(new=True)
    out = {}
    chg = [[max(a, start), min(b, end)] for a, b in marks["added"] if a <= end and b >= start]
    rm = [[a, n] for a, n in marks["removed"] if start - 1 <= a <= end]
    if chg:
        out["chg"] = chg
    if rm:
        out["rm"] = rm
    return out
