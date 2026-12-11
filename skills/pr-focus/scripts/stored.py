"""How a change alters the data the service has already stored.

An extractor reads the merge base and the head and returns None when the repository has none of what it reads, else
dict(name, config, limitations, not_checked, findings). A finding is built with `finding`. Its id holds stored names and the
rule, never a line number, so a declaration that only moved is not a finding. Path and line go in its evidence. The rules live
in the skill, so a pull request cannot change how its own diff is judged."""
import json

import content as C

# Most severe first, with the glyph the page shows beside the word
LEVELS = {"breaking": "✕", "check": "?", "compatible": "✓"}

# Each is a function of the source. Imported on call, since an extractor imports this module for `finding`.
EXTRACTORS = [lambda src: __import__("mongo").extract(src), lambda src: __import__("flyway").extract(src)]


def evidence(path, line, side):
    """A place that backs a finding. `side` is "base" for a line of the merge base and "head" for one of the head."""
    return dict(path=path, line=line, side=side)


def finding(extractor, rule, level, subject_id, subject, reason, before=None, after=None, evidence=()):
    if level not in LEVELS:
        raise ValueError(f"level is one of {', '.join(LEVELS)}, not {level!r}")
    return dict(id=f"{extractor}:{subject_id}#{rule}", extractor=extractor, rule=rule, level=level, subject=subject, reason=reason,
                before=before, after=after, evidence=list(evidence))


def merged(findings):
    """One finding per id, the most severe winning, with the evidence of all of them."""
    rank = {level: i for i, level in enumerate(LEVELS)}
    by_id = {}
    for f in sorted(findings, key=lambda f: (rank[f["level"]], f["id"], canonical(f))):
        kept = by_id.setdefault(f["id"], dict(f, evidence=[]))
        kept["evidence"] += [e for e in f["evidence"] if e not in kept["evidence"]]
    for f in by_id.values():
        f["evidence"].sort(key=lambda e: (e["side"] != "head", e["path"], e["line"]))
    return sorted(by_id.values(), key=lambda f: (rank[f["level"]], f["id"]))


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, indent=1)


def collect(src):
    """The `stored_data` of facts.json, or None when no extractor applies to the repository."""
    runs = [r for extract in EXTRACTORS if (r := extract(src)) is not None]
    if not runs:
        return None
    extractors = [dict(name=r["name"], config=r.get("config", {}), limitations=sorted(set(r.get("limitations", []))),
                       not_checked=sorted({(n["path"], n["reason"]) for n in r.get("not_checked", [])}))
                  for r in sorted(runs, key=lambda r: r["name"])]
    for e in extractors:
        e["not_checked"] = [dict(path=p, reason=why) for p, why in e["not_checked"]]
    base = src.base_source()
    data = dict(base_url=base.repo_url if base else None, extractors=extractors,
                findings=merged([f for r in runs for f in r["findings"]]))
    return json.loads(canonical(data))


def findings(facts):
    return (facts.get("stored_data") or {}).get("findings", [])


def counts(found):
    """{level: how many}, the levels with none left out."""
    return {level: n for level in LEVELS if (n := sum(f["level"] == level for f in found))}


def summary(found):
    return ", ".join(f"{n} {level}" for level, n in counts(found).items()) or "no findings"


def todo(facts):
    """The skeleton's `stored_data`: a why to write for every breaking finding."""
    return {f["id"]: "TODO" for f in findings(facts) if f["level"] == "breaking"}


def check(content, facts, src, err):
    """Every breaking finding needs a why. The other levels show without one and may carry one."""
    whys = content.get("stored_data", {})
    known = {f["id"]: f for f in findings(facts)}
    if not isinstance(whys, dict):
        err("stored_data", "is an object of {finding id: why}")
        return
    for fid, f in known.items():
        if f["level"] == "breaking" and fid not in whys:
            err("stored_data", f"{fid} is breaking and needs a why: a source saying why it is safe or deliberate, or unwritten")
    pr, repo_url = facts.get("pr"), facts["repo_url"]
    for fid, why in whys.items():
        if fid not in known:
            err("stored_data", f"{fid!r} is not a finding of this change")
            continue
        for one in C.whys(why) or [None]:
            r, errs = C.resolve_why(src, pr, one, repo_url)
            for e in errs:
                err("stored_data", f"{fid}: why: {e}")
            if r and r["kind"] == "no_choice":
                err("stored_data", f"{fid}: a finding's why is a source or unwritten, not no_choice")


def since(prev_facts, facts):
    """One line per finding that is new or reads differently than at the earlier head. Moved evidence lines do not count."""
    judged = lambda f: (f["level"], f["reason"], f["before"], f["after"])
    before = {f["id"]: judged(f) for f in findings(prev_facts)}
    return [f"stored data: {'new' if f['id'] not in before else 'changed'} {f['level']} finding {f['id']}"
            for f in findings(facts) if before.get(f["id"]) != judged(f)]
