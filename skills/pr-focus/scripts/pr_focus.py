#!/usr/bin/env python3
"""pr-focus: facts about a pull request, the checks on the content file, and the page built from both.

  pr_focus.py facts    --out DIR (--pr N | --head REV --base REV) [--repo DIR] [--repo-url URL]
  pr_focus.py sources  --out DIR
  pr_focus.py dispatch --out DIR [--escalate | --prose]
  pr_focus.py merge    --out DIR
  pr_focus.py validate --out DIR
  pr_focus.py build    --out DIR [--page PATH] [--github-connector NAME ...]
  pr_focus.py prose    --out DIR
  pr_focus.py prose-check --out DIR [--require]

DIR holds facts.json, sources.json, dispatch.json, notes/ (one file per reader), rules.json (optional, layer names for facts), content.json (written by the agent), stories/
and, after a build, page.html, page-checks.js and prose.md. facts.prev.json holds the facts of the head content.json was written for, from when
facts runs at a new head until the next build."""
import argparse
from datetime import datetime, timezone
import json
import os
import shutil
import subprocess
import sys
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build as B  # noqa: E402
import checks  # noqa: E402
import deps  # noqa: E402
import tests  # noqa: E402
import dispatch as D  # noqa: E402
import prose_review as PR  # noqa: E402
import scores  # noqa: E402
import facts as F  # noqa: E402
import merge as M  # noqa: E402
import sources as S  # noqa: E402
import stored  # noqa: E402
import validate as V  # noqa: E402
from source import DirPairSource, DirSource, GitSource  # noqa: E402


def sh(args, cwd=None):
    return subprocess.run(args, capture_output=True, text=True, cwd=cwd, check=True).stdout


def open_source(facts, repo=None):
    s = facts["source"]
    if s["kind"] == "dir":
        return DirSource(s["root"], facts["repo_url"])
    if s["kind"] == "pair":
        return DirPairSource(s["before"], s["after"], facts["repo_url"])
    return GitSource(facts["head"], facts["base"], remote_url=s.get("remote_url"), cwd=repo or s["repo"])


def cmd_facts(a):
    repo = os.path.abspath(a.repo or ".")
    pr = None
    if a.pr:
        raw = sh(["gh", "pr", "view", str(a.pr), "--json", "number,title,body,url,headRefOid,baseRefName,labels"], repo)
        pr = json.loads(raw)
        pr.update(reader_facts(repo, a.pr))
        pr.update(oversight_facts(pr.get("body")))
        pr.update(review_scope_facts(pr.pop("labels", None)))
        head, base = a.head or pr["headRefOid"], a.base or f"origin/{pr['baseRefName']}"
        sh(["git", "fetch", "origin", pr["baseRefName"]], repo)
    else:
        head = a.head or "HEAD"
        base = a.base or sh(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], repo).strip()
    src = GitSource(head, base, remote_url=a.repo_url, cwd=repo)
    rules_file = os.path.join(a.out, "rules.json")
    rules = json.load(open(rules_file)) if os.path.exists(rules_file) else None
    facts = F.compute(src, rules=rules, pr=pr)
    facts["source"] = dict(kind="git", repo=repo, remote_url=a.repo_url)
    facts.update(checks.compute(src, facts["files"], facts["edges"]))
    facts["tests"] = checks.timed(facts["timings"], "tests", lambda: tests.compute(src, facts["files"], facts["locks"]))
    keep_earlier_facts(a.out, facts["head"])
    sk = F.save(facts, a.out)
    S.save(src, facts, a.out)
    print_summary(facts, a.out)
    print("skeleton:", sk)


def reader_facts(repo, number):
    """The repository, and, when the pr-read skill is installed, whether the PR's author is the `gh` user the page is built for. Without an
    answer the key is left out and the page offers the read to anyone. Without the skill there is no read action, so the author and the user are not asked for."""
    out = {}
    try:
        name = sh(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], repo).strip()
        if name:
            out["repo"] = name
        if deps.find(deps.PR_READ, vendored=False):
            author = sh(["gh", "pr", "view", str(number), "--json", "author", "--jq", ".author.login"], repo).strip()
            viewer = sh(["gh", "api", "user", "--jq", ".login"], repo).strip()
            if author and viewer:
                out["authorIsViewer"] = author == viewer
    except Exception:
        pass
    return out


def oversight_facts(body):
    """The author's oversight scores as `{"oversight": ...}`, or nothing when the body has no readable block."""
    found = scores.compute(body)
    return dict(oversight=found) if found else {}


REVIEW_SCOPE_LABEL = "review-scope:"


def review_scope_facts(labels):
    """The review scope the PR's label gives, as `{"review_scope": {"level", "source": "label"}}`. An unknown level, or two review-scope labels, gives nothing."""
    found = [(l.get("name") if isinstance(l, dict) else l) for l in labels or []]
    levels = [n[len(REVIEW_SCOPE_LABEL):] for n in found if isinstance(n, str) and n.startswith(REVIEW_SCOPE_LABEL)]
    if len(levels) != 1 or levels[0] not in ("low", "medium", "high"):
        return {}
    return dict(review_scope=dict(level=levels[0], source="label"))


def keep_earlier_facts(out, head):
    """Keeps the facts content.json was written against when facts runs at a new head, so validate can say what to read again.
    An earlier facts.prev.json stays, since content.json has not been built against any later head."""
    cur, prev = os.path.join(out, "facts.json"), os.path.join(out, "facts.prev.json")
    if not (os.path.exists(cur) and os.path.exists(os.path.join(out, "content.json"))) or os.path.exists(prev):
        return
    if json.load(open(cur))["head"] != head:
        os.replace(cur, prev)


def print_summary(facts, out):
    files = facts["files"]
    arch = facts["architecture"]
    print(f'head {facts["head"][:9]}, base {facts["base"]}, style {arch["detected_style"]}, '
          f'{sum(f["kind"] == "code" and f["status"] != "D" for f in files)} code files in {len(facts["bands"])} bands, '
          f'{len(facts["edges"])} edges, {sum(f["kind"] == "test" for f in files)} tests left out, {sum(f["kind"] in ("doc", "config") for f in files)} docs and config')
    print(f'styles by module: {arch["styles_by_module"]}, {len(arch["rule_lines"])} architecture rule lines in tests')
    for b in facts["bands"]:
        group = f'{b["group"]}: ' if b["group"] else ""
        print(f'  {b["id"]} {group}{b["name"] or "(unnamed)"} [{b["role"] or "-"}] {b["pkg"]}, {len(b["paths"])} files')
    against = facts["against_band_order"]
    print(f'against the band order: {len(against)} edges' + "".join(f'\n  {a.rsplit("/", 1)[-1]} uses {b.rsplit("/", 1)[-1]}' for a, b in against))
    if os.path.exists(os.path.join(out, "facts.prev.json")):
        print("content.json was written for an earlier head, validate lists what to read again")
    print_checks(facts)
    if "stored_data" in facts:
        print(f"stored data: {stored.summary(stored.findings(facts))}")
    print(f"sources: {os.path.join(out, 'sources.json')}")


def print_checks(facts):
    locks, cyc, dia = facts.get("locks"), facts.get("cycles"), facts.get("diagrams")
    if locks is None:
        return
    unplaced = f", {locks['unplaced']} in files with no box" if locks.get("unplaced") else ""
    print("locks: " + (f"failed, {locks['error']}" if "error" in locks else f"{sum(h['kind'] == 'added' for h in locks['hits'])} added, {sum(h['kind'] == 'caller' for h in locks['hits'])} new callers of locking methods{unplaced}"))
    if "error" in cyc:
        print(f"cycles: failed, {cyc['error']}")
    else:
        drawn = sum(bool(e["a"] and e["b"]) for e in cyc["edges"])
        print(f"cycles: {len(cyc['edges'])} edges added to a cycle ({drawn} drawn), {len(cyc['runs'])} boundary runs checked, {len(cyc['skipped'])} untouched")
    t = facts.get("tests")
    if t:
        print("tests: " + (f"failed, {t['error']}" if "error" in t else f"{t['candidates']} candidates ({len(t['files'])} test files, {len(t['transactional'])} transactional, {len(t['untested'])} untested)"))
    if "error" in dia:
        print(f"diagrams: failed, {dia['error']}")
    else:
        print(f"diagrams: {len(dia['items'])} lenses and stories name a changed file" + "".join(f"\n  {n}" for n in dia["notes"]))
    print("checks took " + ", ".join(f"{k} {v}s" for k, v in facts["timings"].items()))


def cmd_sources(a):
    facts = json.load(open(os.path.join(a.out, "facts.json")))
    print("wrote", S.save(open_source(facts, a.repo), facts, a.out))
    return 0


def cmd_dispatch(a):
    if a.escalate:
        print(json.dumps(D.escalate(a.out), indent=1))
        return 0
    if a.prose:
        print(json.dumps(D.prose(a.out), indent=1))
        return 0
    print(json.dumps(D.save(a.out, lambda facts: open_source(facts, a.repo)), indent=1))
    return 0


def cmd_merge(a):
    report = M.save(a.out, lambda facts: open_source(facts, a.repo))
    print(f"merged {len(report['merged'])} files, {len(report['skipped'])} skipped, into {os.path.join(a.out, 'content.json')}")
    for key, label in (("broken", "notes not read"), ("missing", "still TODO"), ("rejected", "quote not found"),
                       ("read_first", "read first candidates"), ("decisions", "ADR decisions"), ("unwritten", "unwritten choices")):
        if report[key]:
            print(f"{label}:" + "".join(f"\n  {x}" for x in report[key]))
    return 1 if report["broken"] else 0


def load(a):
    facts = json.load(open(os.path.join(a.out, "facts.json")))
    content = json.load(open(os.path.join(a.out, "content.json")))
    return facts, content, open_source(facts, getattr(a, "repo", None))


def cmd_validate(a):
    facts, content, src = load(a)
    E, W = V.check(content, facts, src, a.out)
    for w in W:
        print("warning:", w)
    for e in E:
        print("error:", e)
    print(f"{len(E)} errors, {len(W)} warnings")
    prev_file = os.path.join(a.out, "facts.prev.json")
    if os.path.exists(prev_file):
        prev = json.load(open(prev_file))
        again = V.since(content, prev, facts, open_source(prev, getattr(a, "repo", None)), src)
        print(f"read again since {prev['head'][:9]}, the head content.json was written for:")
        for x in again:
            print("  " + x)
        if not again:
            print("  nothing")
    return 1 if E else 0


def write_state(facts):
    """Records which head the page of a PR shows, so a later step can tell whether its reader saw the
    current head. Skipped without a PR."""
    pr = facts.get("pr") or {}
    repo = pr.get("repo") or urlparse(facts.get("repo_url") or "").path.strip("/").split("/blob/")[0]
    if not pr.get("number") or repo.count("/") != 1:
        return
    base = os.environ.get("PR_FOCUS_STATE_DIR") or os.path.expanduser("~/.local/state/pr-focus")
    path = os.path.join(base, repo, f"{pr['number']}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    built = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(dict(repo=repo, pr=pr["number"], head=facts["head"], builtAt=built), fh)


def cmd_build(a):
    facts, content, src = load(a)
    E, W = V.check(content, facts, src, a.out)
    for w in W:
        print("warning:", w)
    if E:
        for e in E:
            print("error:", e)
        print("not built: fix the errors above")
        return 1
    page = B.Page(content, facts, src, a.out, github_servers=getattr(a, "github_connector", None))
    html = page.render()
    target = os.path.join(a.out, "page.html")
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(html)
    # The verification serves DIR, so the checks sit next to the page
    shutil.copy(os.path.join(B.ASSETS, "page-checks.js"), a.out)
    with open(os.path.join(a.out, "capabilities.json"), "w", encoding="utf-8") as fh:
        json.dump(B.capabilities(page.github_servers), fh)
    if a.page:
        os.makedirs(os.path.dirname(os.path.abspath(a.page)), exist_ok=True)
        shutil.copy(target, a.page)
    with open(os.path.join(a.out, "prose.md"), "w", encoding="utf-8") as fh:
        fh.write(page.prose())
    prev = os.path.join(a.out, "facts.prev.json")
    if os.path.exists(prev):
        os.remove(prev)
    write_state(facts)
    print(f"Cmd+click follows {page.names_linked} uses of the project's names and leaves out {page.names_left}")
    copy = f", copied to {a.page}," if a.page else ""
    print(f"wrote {target} ({len(html) // 1024} KB){copy} page-checks.js, capabilities.json and prose.md in {a.out}")
    return 0


def cmd_prose(a):
    facts, content, src = load(a)
    page = B.Page(content, facts, src, a.out)
    open(os.path.join(a.out, "prose.md"), "w").write(page.prose())
    print(f"wrote {a.out}/prose.md")
    return 0


def cmd_prose_check(a):
    status, lines = PR.check(a.out, a.require)
    for l in lines:
        print(l)
    if status == "open":
        print(f"{len(lines)} lines left: fix each in content.json or the story specs, build and dispatch the reader again, or decide each out loud")
    return {"ok": 0, "open": 2, "refused": 1}[status]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("facts", "sources", "dispatch", "merge", "validate", "build", "prose", "prose-check"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        p.add_argument("--repo")
        if name == "dispatch":
            p.add_argument("--escalate", action="store_true", help="the readers to run again, once important is marked")
        if name == "dispatch":
            p.add_argument("--prose", action="store_true", help="the entry for the prose reader, once build has written prose.md")
        if name == "prose-check":
            p.add_argument("--require", action="store_true", help="refuse when no review of the current prose.md exists")
        if name == "build":
            p.add_argument("--page", help="where to copy DIR/page.html as well")
            p.add_argument("--github-connector", action="append", metavar="NAME", help="declare this claude.ai GitHub connector so the page can post to the PR itself, repeat in order of preference; without it the page copies a gh command")
        if name == "facts":
            p.add_argument("--repo-url", dest="repo_url", help="web address of the repository, when origin is not a GitHub remote")
            p.add_argument("--pr", type=int)
            p.add_argument("--head")
            p.add_argument("--base")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    sys.exit({"facts": cmd_facts, "sources": cmd_sources, "dispatch": cmd_dispatch, "merge": cmd_merge, "validate": cmd_validate, "build": cmd_build, "prose": cmd_prose, "prose-check": cmd_prose_check}[a.cmd](a) or 0)


if __name__ == "__main__":
    main()
