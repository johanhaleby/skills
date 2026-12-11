"""Reading the content file: inline markup, the sources behind a `why`, and the numbers of the reading order."""
import html
import os
import re

# Best first, the order references/why-rule.md gives for choosing a source
SOURCE_ORDER = ("adr", "doc", "rule", "kdoc", "comment", "pr-body", "commit")
SOURCE_KINDS = SOURCE_ORDER
FILE_SOURCES = SOURCE_ORDER[:5]
COMMENT_MARK = re.compile(r"^\s*(?:/\*\*?|\*/|\*|//+|#+|;+|>+|-)?\s*")


def esc(s):
    return html.escape(s, quote=False)


def wbr(name):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", "<wbr>", esc(name)) if len(name) > 16 and " " not in name else esc(name)


def inline(text, titles=None, ids=None):
    """Markup of the content file: `code`, [[node-id]] and [[node-id|text]]. Everything else is text.
    With titles ({title: id}), a code span naming a node, or one of its members as Name.member, links to it."""
    out = []
    for part in re.split(r"(`[^`]+`|\[\[[^\]]+\]\])", text):
        if part.startswith("`"):
            inner = part[1:-1]
            target = next((i for t, i in (titles or {}).items() if inner == t or inner.startswith(t + ".")), None)
            code = f"<code>{esc(inner)}</code>"
            out.append(f'<a href="#{target}">{code}</a>' if target else code)
        elif part.startswith("[["):
            nid, _, label = part[2:-2].partition("|")
            shown = esc(label) if label else (f'<code>{esc(ids[nid])}</code>' if ids and nid in ids else esc(nid))
            out.append(f'<a href="#{nid}">{shown}</a>')
        else:
            out.append(esc(part))
    return "".join(out)


def plain(text):
    """The sentence as the reader sees it, for the writing gate."""
    return re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", re.sub(r"\[\[([^\]|]+)\]\]", r"\1", text))


# --- quotes -------------------------------------------------------------------------------------------------
def squash(s):
    return re.sub(r"\s+", " ", s).strip()


def flatten(lines):
    """The file as one line of words, the comment marks of each line removed, and where each line starts in it."""
    joined, starts, pos = [], [], 0
    for line in lines:
        w = squash(COMMENT_MARK.sub("", line))
        starts.append(pos)
        joined.append(w)
        pos += len(w) + 1
    return " ".join(joined), starts


def find_quote(text_or_lines, quote):
    """The 1-based line where a quote starts in a text, comment marks and line breaks ignored, or None."""
    lines = text_or_lines.split("\n") if isinstance(text_or_lines, str) else text_or_lines
    flat, starts = flatten(lines)
    at = flat.find(squash(quote))
    if at < 0:
        return None
    return max(i for i, s in enumerate(starts) if s <= at) + 1


def adr_label(path):
    m = re.search(r"(?:^|/)0*(\d+)-[^/]+\.md$", path)
    return f"ADR {m.group(1)}" if m and "adr" in path.lower() else os.path.basename(path)


def resolve_why(src, pr, w, repo_url):
    """A why as the page shows it: dict(kind, text, label, url, quote), or dict(kind) for no reason to show, plus errors."""
    errs = []
    if not isinstance(w, dict):
        return None, ["a why is an object with source, unwritten or no_choice"]
    if w.get("unwritten"):
        return dict(kind="unwritten", about=w.get("about")), errs
    if "no_choice" in w:
        if not str(w["no_choice"]).strip():
            errs.append("no_choice says in a few words why this states no choice")
        return dict(kind="no_choice", note=w["no_choice"]), errs
    kind, quote = w.get("source"), w.get("quote", "")
    if kind not in SOURCE_KINDS:
        return None, [f"source is one of {', '.join(SOURCE_KINDS)}, not {kind!r}"]
    if not quote.strip():
        return None, [f"a {kind} source needs the quote that holds the reason"]
    text = w.get("text") or ""
    if kind in FILE_SOURCES:
        path = w.get("path")
        if not path or not src.exists(path):
            return None, [f"{kind} source: {path!r} is not a file at the head"]
        line = find_quote(src.lines(path), quote)
        if line is None:
            errs.append(f"{path} does not contain the quote {quote[:70]!r}")
        plain_md = "?plain=1" if path.endswith(".md") else ""
        return dict(kind=kind, text=text, quote=quote, label=w.get("label") or adr_label(path),
                    url=f"{repo_url}{path}{plain_md}#L{line}" if line else None), errs
    if kind == "commit":
        sha = w.get("sha", "")
        msg = ""
        if hasattr(src, "commits"):
            full = [h for h, _ in src.commits() if h.startswith(sha)] if sha else []
            if not full:
                return None, [f"commit {sha!r} is not in the PR's commits"]
            msg = src.commit_message(full[0])
            sha = full[0]
        if msg and find_quote(msg, quote) is None:
            errs.append(f"commit {sha[:9]} does not contain the quote {quote[:70]!r}")
        base = repo_url.split("/blob/")[0]
        return dict(kind=kind, text=text, quote=quote, label=f"commit {sha[:9]}", url=f"{base}/commit/{sha}"), errs
    body = (pr or {}).get("body") or ""
    if not body:
        errs.append("the PR has no body to quote")
    elif find_quote(body, quote) is None:
        errs.append(f"the PR body does not contain the quote {quote[:70]!r}")
    return dict(kind=kind, text=text, quote=quote, label="the PR description", url=(pr or {}).get("url")), errs


def whys(field):
    """A why field holds one why or a list of them."""
    return field if isinstance(field, list) else [field]


def why_html(resolved):
    """The line under a summary or a look: the reason and where it is written, or that it is not written down."""
    parts = []
    for r in resolved:
        if r["kind"] == "no_choice":
            continue
        if r["kind"] == "unwritten":
            about = f' for {esc(r["about"])}' if r.get("about") else ""
            parts.append(f'<p class="why"><b>Why.</b> <span class="none">No reason is written down{about}.</span></p>')
            continue
        body = inline(r["text"]) if r["text"] else f'“{esc(r["quote"])}”'
        link = f'<a href="{r["url"]}" target="_blank" rel="noopener" title="{html.escape(squash(r["quote"]))}">{esc(r["label"])}</a>' if r.get("url") else esc(r["label"])
        parts.append(f'<p class="why"><b>Why.</b> {body} <span class="src">Source: {link}</span></p>')
    return "".join(parts)


def why_plain(resolved):
    """The reasons written in the content file. A quote is the source's own words and stays out."""
    out = []
    for r in resolved:
        if r["kind"] == "unwritten" and r.get("about"):
            out.append(f'Why. No reason is written down for {r["about"]}.')
        elif r["kind"] not in ("unwritten", "no_choice") and r["text"]:
            out.append(f'Why. {plain(r["text"])}')
    return out


# --- the reading order ----------------------------------------------------------------------------------------
def numbering(content):
    """{node id: number} for every node in the reading list, counted from 1."""
    return {nid: i + 1 for i, nid in enumerate(content.get("reading", []))}
