"""Assembles the review map page and the prose the writing gate reads, from the facts, the content file and the files at the head."""
import glob
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse

import callers as callers_mod
import content as C
import deps
import excerpts
import facts as facts_mod
import lang
import nav
import stored
import tested_by as tested_mod
from content import esc, inline, plain, wbr

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(os.path.dirname(HERE), "assets")
STORY2EGN = [os.environ.get("REVIEW_MAP_STORY2EGN", ""), os.path.expanduser("~/.claude/skills/domain-storytelling/scripts/story2egn.py"),
             os.path.join(deps.ROOT, "domain-storytelling", "scripts", "story2egn.py")]
HLJS = "https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0"
ICON = {
    "close": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
    "code": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 7l-5 5 5 5M16 7l5 5-5 5"/></svg>',
    "ext": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg>',
    "prev": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>',
    "check": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
    "flow": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4v6a4 4 0 0 0 4 4h8M14 10l4 4-4 4"/></svg>',
    "next": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>',
    "expand": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 9l4-4 4 4M8 15l4 4 4-4"/></svg>',
    "collapse": '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5l4 4 4-4M8 19l4-4 4 4"/></svg>',
}
GITHUB_TOOLS = ["pull_request_review_write", "add_comment_to_pending_review", "pull_request_read"]


def capabilities(servers):
    result = {"comments": {"customAnchors": True}, "user": {}}
    if servers:
        result["mcp"] = {"servers": [dict(server=name, tools=GITHUB_TOOLS) for name in servers]}
    return result


CAPABILITIES = capabilities([])
INTRO = {
    "hexagonal": "Each band is a layer of the hexagonal architecture, in dependency order. A layer uses the layers below it, except the driven adapters at the bottom, which use the domain above them.",
    "layered": "Each band is a layer of the layered architecture, in dependency order. A layer uses the layers below it.",
    "feature-folders": "Each group is a feature, and the bands inside it are its layers, in dependency order. A band uses the bands below it.",
    "unstructured": "The project has no layer structure to read, so the bands follow the dependencies. A band uses the bands below it.",
}
MAP_HOW = ("An arrow points from a class to a class it uses. Green boxes are the most important classes. The map draws only the arrows between them, "
           "or the one green box's own arrows, until you point at a class. "
           "Small boxes are small files. Click a class to read what it does, what to look at, and its code. The numbers are the reading order. "
           "Under each piece of code, \"Called from\" lists the functions that call it, each with its own callers, up to the endpoint, listener "
           "or job where the call starts. \"Tested by\" lists the tests that name the function, found by name, so a test that reaches it another way, such as over HTTP, is listed only when marked \"named by the reader\". A dashed arrow labelled \"through X\" is a call through the port X, which this PR doesn't change. A solid "
           "arrow labelled \"uses X\" means the class uses a name X that is declared in the other class's file, and not the class that file is named after.")
STORIES_HEADING = "Domain stories"
DRAWER_HEADINGS = ["Uses", "Used by", "Points to check"]
LEGEND = ["most important", "uses", "uses through code this PR doesn't change", "what the class you point at uses", "what uses it"]
CYCLE_LABEL = {"new_cycle": "new cycle", "new_mutual": "new mutual dependency", "deepens": "deepens a cycle"}
STORIES_HOW = ("Red marks what this PR adds or changes. Each story is drawn from the code, so nobody who does the work has checked it. "
               "The numbers give the order. The place of a picture on the board says nothing about when its step happens.")


def story_svg(path):
    """The board picture of a domain story spec, rendered by the domain-storytelling skill."""
    gen = next((p for p in STORY2EGN if p and os.path.exists(p)), None)
    if not gen:
        raise SystemExit("story2egn.py not found: install the domain-storytelling skill or set REVIEW_MAP_STORY2EGN")
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([sys.executable, gen, path, "--out-dir", tmp], capture_output=True, text=True)
        if r.returncode:
            raise SystemExit(f"story2egn failed for {path}:\n{r.stderr}")
        if r.stderr.strip():
            print(f"story2egn warnings for {path}:\n{r.stderr}", file=sys.stderr)
        svg = open(glob.glob(os.path.join(tmp, "*.board.svg"))[0]).read()
    return re.sub(r"^<\?xml[^>]*\?>\s*", "", svg)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def default_title(repo_url, number):
    """The repository and the PR number, as the tab title when content.json sets none, since a number alone is shared by every repository.
    A `-service` suffix is dropped to fit the tab."""
    repo = (repo_url or "").split("/blob/")[0].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").removesuffix("-service")
    if number:
        return f"{repo} #{number}" if repo else f"PR #{number}"
    return f"{repo} focus" if repo else "PR focus"


class Page:
    def __init__(self, content, facts, src, content_dir, github_servers=None):
        self.c, self.f, self.src, self.dir = content, facts, src, content_dir
        self.files = {f["path"]: f for f in facts["files"]}
        self.nodes = {n["id"]: n for n in content["nodes"]}
        self.order = list(content["nodes"])
        self.num = C.numbering(content)
        self.path_id = {n["path"]: n["id"] for n in content["nodes"]}
        self.titles = {self.title(i): i for i in self.nodes}
        self.ids = {i: self.title(i) for i in self.nodes}
        self.bands = self.map_bands()
        self.on_map = {i for _, ids in self.bands for i in ids}
        self.imp = [i for i, n in self.nodes.items() if n.get("important")]
        self.pr = facts.get("pr") or {}
        self.github = bool(self.pr.get("number") and self.pr.get("repo"))
        self.github_servers = list(github_servers or []) if self.github else []
        self.resolved = {}
        self.warn = []

    # --- nodes -------------------------------------------------------------------------------------------
    def title(self, nid):
        n = self.nodes[nid]
        return n.get("title") or facts_mod.default_title(n["path"], self.files[n["path"]]["kind"])

    def map_bands(self):
        out = []
        for b in self.f["bands"]:
            ids = [self.path_id[p] for p in b["paths"] if p in self.path_id]
            if ids:
                out.append((b, self.box_order(ids)))
        return out

    def box_order(self, ids):
        """Reading order with the small boxes last, and the boxes of one package together at the place of its first box."""
        skim = lambda i: bool(self.nodes[i].get("skim"))
        pkg = lambda i: (skim(i), os.path.dirname(self.nodes[i]["path"]))
        read = sorted(ids, key=lambda i: (skim(i), 0 if skim(i) else self.num.get(i, 0)))
        first = {}
        for k, i in enumerate(read):
            first.setdefault(pkg(i), k)
        return sorted(read, key=lambda i: (skim(i), first[pkg(i)]))

    def status(self, nid):
        return "new" if self.files[self.nodes[nid]["path"]]["status"] == "A" else "changed"

    def sub(self, nid):
        f = self.files[self.nodes[nid]["path"]]
        return facts_mod.rel_dir(f["path"], self.f["architecture"]["roots"]) if f["kind"] == "code" else os.path.dirname(f["path"])

    def layer(self, nid):
        for b, ids in self.bands:
            if nid in ids:
                return f'{b["group"]}, {b["name"]} layer' if b["group"] else f'{b["name"]} layer'
        return None

    def file_links(self, nid):
        n = self.nodes[nid]
        plain_md = "?plain=1" if n["path"].endswith(".md") else ""
        label = C.adr_label(n["path"]) if C.adr_label(n["path"]).startswith("ADR ") else os.path.basename(n["path"])
        return [[label, f'{self.f["repo_url"]}{n["path"]}{plain_md}{n.get("anchor", "")}']]

    def resolve_whys(self, field):
        out = []
        for w in C.whys(field):
            r, errs = C.resolve_why(self.src, self.pr, w, self.f["repo_url"])
            if errs or r is None:
                raise SystemExit(f"why does not resolve: {errs}")
            out.append(r)
        return out

    def tests_note(self):
        rest = 'every other changed file has a box in the map or is named under "Left out of the map".'
        if any(f.get("test") for f in self.f["files"]):
            return "Only tests changed, so the changed tests have boxes, and " + rest
        return "Tests are left out on purpose, and " + rest

    # --- the map -----------------------------------------------------------------------------------------
    def arch_html(self):
        a = self.c["architecture"].get("source")
        if a and not a.get("unwritten"):
            r, _ = C.resolve_why(self.src, self.pr, a, self.f["repo_url"])
            where = (f'<a href="{r["url"]}" target="_blank" rel="noopener" title="{esc(C.squash(r["quote"]))}">{esc(r["label"])}</a>'
                     if r.get("url") else esc(r["label"]))
            return f"The layers and their names come from {where}."
        return "The project writes no rule for its layers, so the layers and their names come from its package names and dependencies."

    def node_button(self, nid):
        n = self.nodes[nid]
        big, skim = bool(n.get("important")), bool(n.get("skim"))
        num = "" if skim else f'<span class="n">{self.num[nid]}</span>'
        tag = ""
        if n.get("tag") and not skim:
            tag = f'<span class="tag k{2 + sum(map(ord, n["tag"])) % 4}">{esc(n["tag"])}</span>'
        cls = "node" + (" big" if big else "") + (" skim" if skim else "")
        return (f'<button type="button" class="{cls}" data-id="{nid}" aria-controls="drawer" aria-expanded="false">{num}'
                f'<span class="nt"><span class="name">{wbr(self.title(nid))}</span></span>'
                f'<span class="meta"><span class="st">{self.status(nid)}</span>{tag}</span></button>')

    def band_html(self, k):
        b, ids = self.bands[k]
        prev = self.bands[k - 1][0] if k else None
        head = ""
        if b["group"] and (prev is None or prev["group"] != b["group"]):
            head = f'<div class="grp"><b>{esc(b["group"])}</b></div>'
        cont = prev is not None and prev["group"] == b["group"] and prev["name"] == b["name"]
        name = "" if cont else f'<b>{esc(b["name"])}</b>'
        return (f'{head}<div class="layer{" cont" if cont else ""}" data-layer="{b["id"]}"><div class="lab">{name}'
                f'<span>{esc(b["pkg"]).replace("/", "/<wbr>")}</span></div><div class="row">'
                + "".join(self.node_button(i) for i in ids) + "</div></div>")

    def row(self, label, sub, ids, cls):
        return (f'<div class="{cls}"><div class="lab"><b>{label}</b><span>{sub}</span></div><div class="row">'
                + "".join(self.node_button(i) for i in ids) + "</div></div>")

    def unit(self):
        """What a box of the map is: a class where the change has JVM code, else a file."""
        return "class" if any(f.get("lang") in lang.jvm.LANGS and f["kind"] == "code" for f in self.f["files"]) else "file"

    def map_section(self):
        c, style = self.c, self.c["architecture"]["style"]
        note = self.arch_html()
        first = [i for i in c.get("read_first", [])]
        docs = [n["id"] for n in c["nodes"] if n["id"] not in self.on_map and n["id"] not in first]
        refs = self.diagram_refs()
        read_first = ""
        if first or refs:
            read_first = (f'<div class="first"><div class="lab"><b>Background reading</b><span>{"doc" if not refs else "doc and diagrams"}</span></div><div class="row">'
                          + "".join(self.node_button(i) for i in first) + "".join(refs) + "</div></div>")
        after = self.row("Docs and config", "doc", docs, "after") if docs else ""
        legend = "".join(f'<span><i class="sw {k}"></i>{t}</span>' for k, t in zip(("imp", "dep", "via", "uses", "usedby"), LEGEND))
        if self.cycle_edges():
            legend += '<span><i class="sw cyc"></i>adds to a dependency cycle between boundaries</span>'
        bands = "".join(self.band_html(k) for k in range(len(self.bands)))
        heading, how = "Classes by layer", MAP_HOW
        if self.unit() == "file":
            # Code with no classes to speak of is drawn file by file
            heading = "Files by band"
            how = MAP_HOW.replace("other class's file", "other file").replace("class", "file")
        blind = "".join(f'\n<p class="rule-note">{esc(n)}</p>' for n in self.f.get("notes", []))
        return f'''<section class="band" style="padding-top:0"><div class="wrap">
<h2>{heading}</h2>
<details class="how"><summary>Reading the map</summary><p class="intro">{esc(INTRO[style])} {esc(how)}</p></details>
<p class="rule-note">{note}</p>{blind}
<div class="legend" aria-hidden="true">{legend}</div>
{read_first}
<div class="map" id="map"><svg class="edges" id="edges"><defs><marker id="ah" viewBox="0 0 10 8" refX="7.5" refY="4" markerWidth="10" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 0L10 4L0 8z" fill="context-stroke"/></marker></defs><g id="eg"></g></svg>
{bands}
</div>
{after}
</div></section>'''

    # --- stories -----------------------------------------------------------------------------------------
    def stories_section(self):
        c = self.c
        if not c.get("stories"):
            return ""
        figs = []
        for s in c["stories"]:
            full = os.path.join(self.dir, s.get("spec") or s["svg"])
            svg = story_svg(full) if s.get("spec") else re.sub(r"^<\?xml[^>]*\?>\s*", "", open(full).read())
            items = "".join(f'<li value="{x["step"]}">{inline(x["text"], self.titles)}</li>' for x in s["where"])
            figs.append(f'<figure class="story"><div class="pic">{svg}</div><figcaption><b>Step locations</b><ol>{items}</ol></figcaption></figure>')
        intro = " ".join(x for x in (STORIES_HOW, c.get("stories_intro", "")) if x)
        n = len(c["stories"])
        return (f'<section class="band" style="padding-top:0"><div class="wrap">\n<h2>{STORIES_HEADING}</h2>\n'
                f'<p>{inline(intro, self.titles)}</p>\n{"".join(figs)}\n</div></section>')

    # --- stored data -------------------------------------------------------------------------------------
    def stored_why(self, fid):
        field = self.c.get("stored_data", {}).get(fid)
        return self.resolve_whys(field) if field else []

    def evidence_links(self, found):
        urls = dict(head=self.f["repo_url"], base=self.f["stored_data"]["base_url"])
        links = []
        for e in found["evidence"]:
            label = f'{os.path.basename(e["path"])} line {e["line"]}' + (" before" if e["side"] == "base" else "")
            links.append(f'<a href="{html.escape(urls[e["side"]] + e["path"])}#L{e["line"]}" target="_blank" rel="noopener">{esc(label)}</a>')
        return ", ".join(links)

    def finding_html(self, found):
        level = found["level"]
        values = [(k, found[k]) for k in ("before", "after") if found[k] is not None]
        shown = "".join(f"<dt>{k.title()}</dt><dd><code>{esc(v)}</code></dd>" for k, v in values)
        return (f'<li class="finding {level}"><p class="subject"><span class="level"><i aria-hidden="true">{stored.LEVELS[level]}</i> {level}</span> '
                f'<code>{esc(found["subject"])}</code></p><p>{inline(found["reason"])}</p>'
                + (f"<dl>{shown}</dl>" if shown else "")
                + C.why_html(self.stored_why(found["id"]))
                + f'<p class="note">{self.evidence_links(found)}</p></li>')

    def stored_section(self):
        found = stored.findings(self.f)
        if not found:
            return ""
        count = ", ".join(f'<span class="level {level}"><i aria-hidden="true">{stored.LEVELS[level]}</i> {n} {level}</span>'
                          for level, n in stored.counts(found).items())
        open_rows = "".join(self.finding_html(f) for f in found if f["level"] != "compatible")
        quiet = [f for f in found if f["level"] == "compatible"]
        rows = f'<ul class="findings">{open_rows}</ul>' if open_rows else ""
        if quiet:
            rows += (f'<details class="how"><summary>Compatible changes ({len(quiet)})</summary>'
                     f'<ul class="findings">{"".join(self.finding_html(f) for f in quiet)}</ul></details>')
        unread = [f'<li><code>{esc(n["path"])}</code>: {esc(n["reason"])}</li>'
                  for e in self.f["stored_data"]["extractors"] for n in e["not_checked"]]
        unread += [f"<li>{inline(t)}</li>" for e in self.f["stored_data"]["extractors"] for t in e["limitations"]]
        left = f'<h3>Not checked</h3><ul class="skip">{"".join(unread)}</ul>' if unread else ""
        return (f'<section class="band stored" style="padding-top:0"><div class="wrap">\n<h2>Stored data</h2>\n'
                f'<p class="counts">{count}</p>\n{rows}\n{left}\n</div></section>\n')

    # --- table, skim -------------------------------------------------------------------------------------
    def table_section(self):
        rows = []
        for i in self.c["reading"] + [n["id"] for n in self.order if n.get("skim")]:
            n = self.nodes[i]
            looks = "".join(f'<li><b>{inline(l["title"])}</b>. {inline(l["text"])}</li>' for l in n["looks"])
            files = ", ".join(f'<a href="{u}">{esc(t)}</a>' for t, u in self.file_links(i))
            num = self.num.get(i, "")
            rows.append(f'<tr><td>{num}</td><td class="file"><a href="#{i}" class="open">{wbr(self.title(i))}</a><small>{files}</small></td>'
                        f'<td data-l="Summary">{inline(n["summary"])}</td><td data-l="Points to check"><ul>{looks}</ul></td></tr>')
        return f'''<section class="band" style="padding-top:0"><div class="wrap">
<details class="all"><summary><h2>{self.unit().capitalize()} table</h2></summary>
<div class="scroll"><table class="stack"><thead><tr><th>#</th><th>Class</th><th>Summary</th><th>Points to check</th></tr></thead><tbody>
{"".join(rows)}
</tbody></table></div></details>
</div></section>'''

    def skim_section(self):
        items = "\n".join(f"<li>{inline(t, self.titles)}</li>" for t in self.c["skim"]["items"])
        left = ""
        if self.c.get("skipped"):
            left = '<p class="note">Left out of the map: ' + ", ".join(f'<code>{esc(s["path"])}</code> ({esc(s["reason"])})' for s in self.c["skipped"]) + ".</p>"
        return f'''<section class="band" style="padding-top:0"><div class="wrap">
<h2>Changes to skim</h2>
<ul class="skip">
{items}
</ul>
{left}
</div></section>'''

    # --- the data the drawer reads -----------------------------------------------------------------------
    def marks(self, path, start, end):
        """The line marks of an excerpt or call site, for a file the change touches."""
        return excerpts.marks_in(self.files.get(path, {}).get("marks"), start, end)

    def whole_file(self, path):
        """The head's whole file and its marks, for the expander under an excerpt or a row. Kept once per file."""
        lines = self.src.lines(path)
        return dict(text="\n".join(lines), n=len(lines), **self.marks(path, 1, len(lines)))

    def whole_method(self, path, m):
        """One test method for the "Show the whole test" button: its lines from the annotation to the closing brace, cut at tested_by.MAX_WHOLE,
        `n` the full length, `gh` the lines past the cut when there are any, and the line marks."""
        lines = self.src.lines(path)[m["start"] - 1:m["shown"]]
        out = dict(text="\n".join(lines), start=m["start"], n=m["end"] - m["start"] + 1, **self.marks(path, m["start"], m["shown"]))
        if m["shown"] < m["end"]:
            out["gh"] = excerpts.github_url(self.f["repo_url"], dict(path=path, start=m["shown"] + 1, end=m["end"]))
            out["rest"] = m["end"] - m["shown"]
        return out

    def helper(self, helpers, key, here):
        """The page id of one helper, embedded once however many tests call it. Its code is added when a test of its own file lists it."""
        found = self.tested.helpers.found
        hid = f"h{list(found).index(key)}"
        h = found[key]
        out = helpers.setdefault(hid, dict(name=h["name"], owner=h["owner"], path=h["path"], gh=h["gh"], start=h["start"], end=h["end"], lang=lang.lang(h["path"])))
        if here and "text" not in out:
            shown = min(h["end"], h["start"] + tested_mod.MAX_WHOLE - 1)
            method = self.whole_method(h["path"], dict(start=h["start"], end=h["end"], shown=shown))
            out["restGh"] = method.pop("gh", None)
            out.update(method)
        return hid

    def payload(self):
        repo_url, languages = self.f["repo_url"], set()
        self.callers = self.tested = None
        nodes, sites, whole, methods, helpers = {}, {}, {}, {}, {}
        site_ids = {}
        for nid in [n["id"] for n in self.order]:
            n = self.nodes[nid]
            path = n["path"]
            looks = []
            for l in n["looks"]:
                code = None
                if l.get("code"):
                    ex = excerpts.resolve(self.src, l["code"].get("path", path), l["code"])
                    languages.add(ex["lang"])
                    if ex["path"] in self.files and ex["path"] not in whole:
                        whole[ex["path"]] = self.whole_file(ex["path"])
                    code = dict(path=ex["path"], start=ex["start"], end=ex["end"], lang=ex["lang"], text=ex["text"], gh=excerpts.github_url(repo_url, ex), whole=ex["path"] in self.files,
                                **self.marks(ex["path"], ex["start"], ex["end"]))
                calls, tested, rcv, scan = [], None, None, None
                want = l.get("callers")
                if want is not False and code and not self.files.get(code["path"], {}).get("test") and (adapter := lang.adapter_of_lang(code["lang"])) and getattr(adapter, "CALLERS", True):
                    if self.callers is None:
                        self.callers = callers_mod.Callers(self.src)
                    if want is None:
                        calls = self.callers.inferred_for_excerpt(ex["path"], ex["start"], ex["end"])
                    else:
                        sym, rcv = (want, None) if isinstance(want, str) else (want["symbol"], want.get("receiver"))
                        calls = self.callers.for_excerpt(ex["path"], sym, ex["start"], ex["end"], receiver=rcv)
                    sym = sym if want is not None else self.callers.symbol_at(ex["path"], ex["start"], ex["end"])
                    if sym:
                        scan = (ex["path"], sym, self.callers.def_line(ex["path"], sym, ex["start"], ex["end"]), calls, rcv)
                named = l.get("named_tests", [])
                if scan or named:
                    if self.callers is None:
                        self.callers = callers_mod.Callers(self.src)
                    if self.tested is None:
                        self.tested = tested_mod.TestedBy(self.callers)
                    tested = self.tested.for_card(*(scan or (None, None, None, [])), named=named)
                looks.append(dict(title=inline(l["title"]), text=inline(l["text"]), why=C.why_html(self.resolve_whys(l["why"])), code=code,
                                  calls=calls, tests=tested))
            nodes[nid] = dict(n=self.num.get(nid), title=self.title(nid), sub=self.sub(nid), layer=self.layer(nid), status=self.status(nid),
                              skim=bool(n.get("skim")), files=self.file_links(nid), summary=inline(n["summary"], self.titles),
                              why=C.why_html(self.resolve_whys(n["why"])), look=looks)
        if self.callers:
            for i, key in enumerate(self.callers.sites):
                site_ids[key] = f"s{i}"
            for key, s in self.callers.sites.items():
                languages.add(lang.lang(s["path"]))
                sites[site_ids[key]] = dict(path=s["path"], name=s["name"], cls=s["cls"], within=s["within"], lines=s["lines"], start=s["start"], end=s["end"],
                                            text=s["text"], gh=s["gh"], entry=s["entry"], lang=lang.lang(s["path"]), calls=[site_ids[k] for k in s["calls"]],
                                            **self.marks(s["path"], s["start"], s["end"]))
            for nd in nodes.values():
                for l in nd["look"]:
                    l["calls"] = [site_ids[k] for k in l["calls"]]
        if self.tested:
            for i, key in enumerate(self.tested.sites):
                site_ids[key] = f"t{i}"
            for key, s in self.tested.sites.items():
                languages.add(lang.lang(s["path"]))
                whole_id = None
                if s.get("method"):
                    # A method is embedded once however many cards and call lines show it
                    whole_id = f'{s["path"]}:{s["method"]["fl"]}'
                    if whole_id not in methods:
                        methods[whole_id] = self.whole_method(s["path"], s["method"])
                sites[site_ids[key]] = dict(kind=s["kind"], level=s["level"], path=s["path"], name=s["name"], cls=s["cls"], within=s["within"], lines=s["lines"],
                                            start=s["start"], end=s["end"], text=s["text"], gh=s["gh"], entry=None, lang=lang.lang(s["path"]), calls=[],
                                            whole=whole_id, **self.marks(s["path"], s["start"], s["end"]))
                if s.get("helpers"):
                    sites[site_ids[key]].update(helpers=[[self.helper(helpers, k, here), here] for k, here in s["helpers"]], helpersMore=s["helpers_more"])
            for nd in nodes.values():
                for l in nd["look"]:
                    if l["tests"]:
                        l["tests"]["items"] = [[site_ids[k], g, via] for k, g, via in l["tests"]["items"]]
        # The file of each row the page shows, a test's same-file helpers included, so the row can show it whole
        for sid in [k for nd in nodes.values() for l in nd["look"] for k in l["calls"] + [i[0] for i in (l["tests"] or {}).get("items", [])]]:
            s = sites[sid]
            for path in [s["path"]] + [helpers[h]["path"] for h, here in s.get("helpers", []) if here]:
                if path not in whole:
                    whole[path] = self.whole_file(path)
        shown = set(whole) | {l["code"]["path"] for nd in nodes.values() for l in nd["look"] if l["code"]}
        names = self.navigation(shown, whole, languages)
        node_of = self.path_id
        edges = [dict(a=node_of[e["a"]], b=node_of[e["b"]], via=e["via"], through=e.get("through")) for e in self.f["edges"]
                 if e["a"] in node_of and e["b"] in node_of and node_of[e["a"]] in self.on_map and node_of[e["b"]] in self.on_map]
        for c in self.cycle_edges():
            a, bb = node_of.get(c["a"]), node_of.get(c["b"])
            if not (a in self.on_map and bb in self.on_map):
                continue
            short = lambda n: "/".join(n.split("/")[-2:])
            mark = dict(text=f'{CYCLE_LABEL[c["cls"]]}, {short(c["from"])} to {short(c["to"])}')
            same = next((e for e in edges if e["a"] == a and e["b"] == bb), None)
            if same:
                same["cycle"] = mark
            else:
                edges.append(dict(a=a, b=bb, via=None, through=None, cycle=mark))
        layer_of = {i: b["id"] for b, ids in self.bands for i in ids}
        self.languages = languages
        return dict(repo=repo_url, reading=self.c["reading"] + [n["id"] for n in self.order if n.get("skim")], icon=ICON, imp=self.imp,
                    layerOf=layer_of, edges=edges, nodes=nodes, sites=sites, files=whole, methods=methods, notes=self.notes_data(), helpers=helpers, nav=names)

    def navigation(self, shown, whole, languages):
        """The names Cmd+click follows in the files the page shows: one table of targets `[path, first line, last line]`, and per file a
        flat list of line, column, length and target number. The whole file of each target one click away is added to `whole`, and the
        links of those files are read too, which add no further file."""
        index = nav.Index(self.src)
        targets, links, self.names_linked, self.names_left = {}, {}, 0, 0

        def read_links(path):
            found, left = index.uses(path)
            if found:
                links[path] = [v for line, col, size, to in found for v in (line, col, size, targets.setdefault(to, len(targets)))]
            self.names_linked += len(found)
            self.names_left += left

        first = sorted(shown)
        for path in first:
            read_links(path)
        added = sorted({to[0] for to in targets} - set(whole))
        for path in added:
            whole[path] = self.whole_file(path)
            languages.add(lang.lang(path))
        for path in added:
            if path not in shown:
                read_links(path)
        return dict(targets=[list(t) for t in targets], links=links)

    def cycle_edges(self):
        """The edges the change adds to a cycle that have both ends in a changed file, so the map can draw them."""
        return [c for c in (self.f.get("cycles") or {}).get("edges", []) if c["a"] and c["b"]]

    def cycles_section(self):
        found = (self.f.get("cycles") or {}).get("edges", [])
        if not found:
            return ""
        items = []
        for c in found:
            drawn = c["a"] and c["b"] and self.path_id.get(c["a"]) in self.on_map and self.path_id.get(c["b"]) in self.on_map
            site = c["imports"][0] if c["imports"] else None
            where = (f' First import: <a href="{html.escape(self.f["repo_url"] + site["file"])}#L{site["line"]}" target="_blank" rel="noopener">'
                     f'{esc(os.path.basename(site["file"]))} line {site["line"]}</a>.') if site else ""
            how = "Drawn on the map." if drawn else "Not drawn on the map, since both ends are not changed files that use each other."
            items.append(f'<li><span class="cls">{CYCLE_LABEL[c["cls"]]}</span><code>{esc(c["from"])}</code> now depends on <code>{esc(c["to"])}</code> '
                         f'through {c["count"]} import{"s" if c["count"] != 1 else ""}. The shortest cycle is {esc(" to ".join(c["cycle"]))}.{where} {how}</li>')
        return (f'<section class="band cycles" style="padding-top:0"><div class="wrap">\n<h2>Dependency cycles between boundaries</h2>\n'
                f'<p class="note">Found by boundary-cycles.py on the import graph, and only the edges this PR adds to a cycle. Cycles that were there before are left out, '
                f'and so are cycles in names a boundary borrows from another, which an import graph cannot see.</p>\n<ul class="skip">{"".join(items)}</ul>\n</div></section>\n')

    def tests_section(self):
        found = self.c.get("tests") or []
        if not found:
            return ""
        items = []
        for t in found:
            lines = t.get("lines")
            anchor = f"#L{lines[0]}-L{lines[1]}" if lines else ""
            label = f'{t["path"]}:{lines[0]}-{lines[1]}' if lines else t["path"]
            link = f'<a href="{html.escape(self.f["repo_url"] + t["path"])}{anchor}" target="_blank" rel="noopener">{esc(label)}</a>'
            c = t.get("convention")
            rule = (f' Convention: <a href="{html.escape(self.f["repo_url"] + c["path"])}#L{c["line"]}" target="_blank" rel="noopener">'
                    f'{esc(c["path"])}:{c["line"]}</a>') if c else ""
            items.append(f'<li><strong>{esc(t["title"])}</strong> {inline(t["text"], self.titles)} {link}.{rule}</li>')
        return (f'<section class="band tests" style="padding-top:0"><div class="wrap">\n<h2>Notable tests</h2>\n'
                f'<p class="note">Found by tests.py from mock counts, test levels, transactional code and which tests name each changed class, '
                f'then read by an agent against the repository\'s test conventions.</p>\n<ul class="skip">{"".join(items)}</ul>\n</div></section>\n')

    def diagram_refs(self):
        """Lenses and stories the repository already holds that name a changed file, as links in the read-first row."""
        out = []
        for d in (self.f.get("diagrams") or {}).get("items", []):
            when = (f'drawn against {d["commit"][:9]}' if d["kind"] == "lens" else f'last changed in {d["commit"]}') if d.get("commit") else "no commit recorded"
            files = ", ".join(os.path.basename(p) for p in sorted(d["covers"]))
            out.append(f'<a class="ref" href="{html.escape(urllib.parse.quote(self.f["repo_url"] + d["path"], safe=":/"))}" target="_blank" rel="noopener">'
                       f'<b>{esc(d["title"])}</b><small>{"Lens" if d["kind"] == "lens" else "Story"}, {esc(when)}. Names {esc(files)}.</small></a>')
        return out

    def notes_data(self):
        """What the line notes put in front of each batch: the head the lines belong to and the pull request they are about."""
        pr = self.pr
        data = dict(head=self.f["head"], number=pr.get("number"), title=pr.get("title", ""), url=pr.get("url", ""), repo=pr.get("repo", ""))
        if self.github:
            data["github"] = dict(servers=self.github_servers, ranges=facts_mod.commentable_ranges(self.src, self.f["files"]),
                                  changed=[f["path"] for f in self.f["files"]])
        if self.reads():
            data.update(readable=pr.get("authorIsViewer") is not False, readCommand=f'/pr-read {pr["repo"] + "#" if pr.get("repo") else "#"}{pr.get("number")}')
        return data

    def reads(self):
        """Whether the page offers the author's read, which it does where the pr-read skill is installed. Asked at each build and never stored, so facts from an
        earlier run cannot switch the action off."""
        return bool(deps.find(deps.PR_READ, vendored=False))

    def oversight_badge(self):
        """The author's risk and understanding scores from the PR body's oversight block, risk first and larger. Each level is written out and drawn as one to three
        bars, so it reads without colour, and each reason shows on hover and focus. Shown wherever the block exists, whether or not the read action is."""
        scores = self.pr.get("oversight")
        if not scores:
            return self.review_scope_badge()
        parts = []
        for key, name in (("risk", "Risk"), ("understanding", "Understanding")):
            level, reason = scores[key]["level"], scores[key]["reason"]
            bars = "<i></i>" * (("low", "medium", "high").index(level) + 1)
            why = f'<span class="ovs-why" role="tooltip" id="ovs-{key}-why">{esc(reason)}</span>' if reason else ""
            described = f' tabindex="0" aria-describedby="ovs-{key}-why"' if reason else ""
            parts.append(f'<span class="ovs-k {key}" data-level="{level}"{described}><span class="ovs-name">{name}</span>'
                         f'<span class="ovs-bars" aria-hidden="true">{bars}</span><b class="ovs-level">{level.capitalize()}</b>{why}</span>')
        return f'<div class="ovs" role="group" aria-label="What this change needs from a reader">{"".join(parts)}</div>'

    def review_scope_badge(self):
        """The review scope from the PR's label, for a PR whose body has no oversight marker: one level, written out and drawn as one to three bars, with
        a tooltip that says where it comes from and no understanding row."""
        scope = self.pr.get("review_scope")
        if not scope or scope.get("level") not in ("low", "medium", "high"):
            return ""
        level = scope["level"]
        bars = "<i></i>" * (("low", "medium", "high").index(level) + 1)
        return (f'<div class="ovs" role="group" aria-label="What this change needs from a reader"><span class="ovs-k scope" data-level="{level}" tabindex="0" '
                f'aria-describedby="ovs-scope-why"><span class="ovs-name">Review scope</span><span class="ovs-bars" aria-hidden="true">{bars}</span>'
                f'<b class="ovs-level">{level.capitalize()}</b><span class="ovs-why" role="tooltip" id="ovs-scope-why">The level comes from the PR\'s review-scope label.</span></span></div>')

    def read_action(self):
        """The place for the author's read of this PR, which notes.js fills in when it may be shown."""
        if not self.reads() or not self.pr.get("number") or self.pr.get("authorIsViewer") is False:
            return ""
        return '<p class="read-act"><button type="button" class="ghost" id="read-btn" hidden></button> <span id="read-status" role="status"></span></p>'

    def pr_link(self):
        """A visible link to the PR above the heading, for a run that has a PR. A --head/--base run has none, so no link."""
        if not self.github:
            return ""
        url = self.pr.get("url") or f'https://github.com/{self.pr["repo"]}/pull/{self.pr["number"]}'
        return f'<p class="pr-link"><a href="{html.escape(url)}" target="_blank" rel="noopener">PR {esc(str(self.pr["number"]))} on GitHub</a></p>\n' if url.startswith("https://") else ""

    # --- the page ----------------------------------------------------------------------------------------
    def render(self):
        c, pr = self.c, self.pr
        data = self.payload()
        ex = c["executive_summary"]
        hero = f'''<section class="band"><div class="wrap">
{self.pr_link()}<h1>{esc(c["title"])}</h1>
<div class="exec">
<h2>{esc(ex["heading"])}</h2>
{"".join(f"<p>{inline(p, self.titles)}</p>" for p in ex["paragraphs"])}
</div>
{self.oversight_badge()}{self.read_action()}
<p class="note">The links and the code point at the PR head <code>{self.f["head"][:9]}</code>. {self.tests_note()}</p>
</div></section>'''
        scripts = "".join(f'<script src="{HLJS}/languages/{l}.min.js" defer></script>\n' for l in sorted(self.languages & lang.HIGHLIGHT) if l != "plaintext")
        css, js, notes_js = (read(os.path.join(ASSETS, n)) for n in ("page.css", "page.js", "notes.js"))
        if stored.findings(self.f):
            css += read(os.path.join(ASSETS, "stored.css"))
        payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        title = c.get("page_title") or default_title(self.f.get("repo_url"), pr.get("number"))
        page = f'''<meta charset="utf-8">
<title>{esc(title)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">
<script src="{HLJS}/highlight.min.js" defer></script>
{scripts}<style>
{css}
</style>
<main id="main">
{hero}
{self.stored_section()}{self.stories_section()}
{self.map_section()}
{self.cycles_section()}{self.tests_section()}{self.table_section()}
{self.skim_section()}
</main>
<aside class="drawer" id="drawer" aria-labelledby="d-title" tabindex="-1"></aside>
<div class="grip" id="grip" role="separator" aria-orientation="vertical" aria-controls="drawer" aria-label="Panel width" aria-keyshortcuts="ArrowLeft ArrowRight Home End" tabindex="0" title="Drag to resize the panel, double-click to reset"></div>
<script type="application/json" id="route-data">{payload}</script>
<script>
{js}
</script>
<script>
{notes_js}
</script>
'''
        return page

    def story_prose(self, story):
        """The title, description and notes of a story spec, which the story subagent writes and the picture prints."""
        if not story.get("spec"):
            return []
        with open(os.path.join(self.dir, story["spec"]), encoding="utf-8") as fh:
            spec = json.load(fh)
        notes = [x["note"] for x in spec.get("actors", []) + spec.get("sentences", []) if x.get("note")]
        return [f'### {spec.get("title", "")}', "", spec.get("description", ""), ""] + [f"- {n}" for n in notes] + ([""] if notes else [])

    def page_headings(self):
        """The fixed headings and section titles this page shows, which the writing gate and the prose review would otherwise never read."""
        html_ = "".join(f() for f in (self.stored_section, self.map_section, self.cycles_section,
                                      self.tests_section, self.table_section, self.skim_section))
        found = re.findall(r"<(?:h[23]|summary|figcaption><b|div class=\"lab\"><b)(?: [^>]*)?>(?:<h2>)?([^<]+)", html_)
        found = [t for t in found if not t.startswith("Compatible changes")]
        stories = [STORIES_HEADING] if self.c.get("stories") else []
        return list(dict.fromkeys(html.unescape(t) for t in stories + found + DRAWER_HEADINGS))

    def prose(self):
        """The prose written in the content file, for the writing gate, then the page's fixed headings under one heading of their own.
        The quotes of a source and the rest of the page's fixed text are left out."""
        c, P = self.c, []
        ex = c["executive_summary"]
        P += [c["title"], "", f'## {ex["heading"]}', ""] + [plain(p) for p in ex["paragraphs"]] + [""]
        for found in stored.findings(self.f):
            if found["id"] in c.get("stored_data", {}):
                P += C.why_plain(self.stored_why(found["id"]))
        if c.get("stories"):
            P += ["## Stories", "", plain(c.get("stories_intro", "")), ""]
            for s in c["stories"]:
                P += self.story_prose(s)
                P += [f'{x["step"]}. {plain(x["text"])}' for x in s["where"]] + [""]
        for i in c["reading"] + [n["id"] for n in self.order if n.get("skim")]:
            n = self.nodes[i]
            P += [f"## {self.title(i)}", "", plain(n["summary"]), ""] + C.why_plain(self.resolve_whys(n["why"])) + [""]
            for l in n["looks"]:
                P.append(f'- {plain(l["title"])}. {plain(l["text"])}')
                P += [f"  {w}" for w in C.why_plain(self.resolve_whys(l["why"]))]
            P.append("")
        P += [plain(f'{t["title"]}. {t["text"]}') for t in c.get("tests", [])]
        P += [plain(t) for t in c["skim"]["items"]] + [s["reason"] for s in c.get("skipped", [])]
        P += ["", "## Page headings", ""] + [f"- {t}" for t in self.page_headings()]
        return "\n".join(P) + "\n"
