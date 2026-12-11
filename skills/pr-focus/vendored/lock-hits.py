#!/usr/bin/env python3
"""Report the pessimistic locks and raised isolation levels a change adds, as JSON.

The locking check of a review, shared so that a review and pr-focus use one search.
It reads the change from BASE to HEAD without a checkout and prints three lists:

    added       each added line of production source or migration SQL that holds a lock construct
    locking     each line that holds one at HEAD, with the method it belongs to
    callers     each added line that calls a method of `locking`, with the lock site it reaches

A method that holds a lock is followed one level up. When it is private, the methods in its own file that
call it count as holders too, because a lock-mode wrapper sits one level down from its first public caller.
`OPTIMISTIC*` modes and `@Version` are never a hit. Test sources, documentation and locks outside SQL (ShedLock,
Redis, `synchronized`) are out of scope. The script decides nothing: whether a hit is justified is the
reviewer's question.


    python3 lock-hits.py --base REV --head REV [--repo DIR]

Exit 2 with a message on stderr when a revision is missing from the clone, so empty lists mean no hit.
Standard library only.
"""
import argparse
import json
import re
import subprocess
import sys

LOCK = (r"PESSIMISTIC_(READ|WRITE|FORCE_INCREMENT)|@Lock\((LockModeType\.)?PESSIMISTIC|Lock(Mode|Options)\.UPGRADE|"
        r"FOR (NO KEY )?UPDATE\b|FOR (KEY )?SHARE\b|LOCK IN SHARE MODE|SKIP LOCKED|NOWAIT|LOCK TABLE|"
        r"pg_(try_)?advisory(_xact)?_lock|GET_LOCK\(|Isolation\.(SERIALIZABLE|REPEATABLE_READ)|"
        r"TRANSACTION_(SERIALIZABLE|REPEATABLE_READ)|ISOLATION LEVEL (SERIALIZABLE|REPEATABLE READ)|\.for(NoKey|Key)?(Update|Share)\(")
# Each space of the expression matches a run of spaces or tabs
LOCK_RE = re.compile(LOCK.replace(" ", r"[ \t]+"), re.IGNORECASE)
# `git grep -E` cannot read `\b`, so it gets the expression without it and the line is read again with the full one
GIT_ERE = LOCK.replace("\\b", "").replace(" ", "[[:blank:]]+")
SPEC = [".", ":(exclude,glob)**/src/*[tT]est*/**", ":(exclude,glob)**/*test-support/**", ":(exclude,glob)**/__tests__/**",
        ":(exclude,glob)**/*.test.*", ":(exclude,glob)**/*.spec.*", ":(exclude,glob)**/*.md"]
# Where a method is declared: a Kotlin or Python `fun`/`def`, or a Java or TypeScript method signature
DECL = re.compile(r"^\s*(?:(?:public|protected|private|internal|static|final|abstract|synchronized|override|suspend|async|open)\s+)*"
                  r"(?:(?:fun|def|function)\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(?P<k>\w+)\s*\("
                  r"|(?!(?:return|new|throw|else|yield|await)\b)(?:[\w<>\[\],.?]+\s+)+(?P<j>\w+)\s*\()")
NOT_A_METHOD = {"if", "for", "while", "switch", "catch", "return", "new", "else", "when", "synchronized"}
MAX_TEXT = 200
MAX_CALLERS = 50


class GitError(Exception):
    pass


def git(args, repo):
    done = subprocess.run(["git"] + args, cwd=repo, capture_output=True, encoding="utf-8", errors="replace")
    if done.returncode not in (0, 1) or (done.returncode == 1 and done.stderr.strip()):
        raise GitError(f"git {' '.join(args[:2])} failed: {done.stderr.strip()}")
    return done.stdout


def verify(repo, rev):
    done = subprocess.run(["git", "rev-parse", "--verify", f"{rev}^{{commit}}"], cwd=repo, capture_output=True, encoding="utf-8")
    if done.returncode:
        raise GitError(f"{rev} is not a commit in this clone, fetch it first")
    return done.stdout.strip()


def added_lines(repo, base, head):
    """(path, line, text) of every line the change adds to production source, from `git diff -U0`."""
    out, path, line, body = [], None, 0, False
    for raw in git(["diff", "-U0", "--no-color", base, head, "--"] + SPEC, repo).splitlines():
        # Inside a hunk a line is read by its first character, since added content such as `++ x` shows as `+++ x`
        if raw.startswith("diff --git "):
            body = False
        elif body and raw.startswith("+"):
            out.append((path, line, raw[1:]))
            line += 1
        elif not body and raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
        elif raw.startswith("@@"):
            line, body = int(re.search(r"\+(\d+)", raw).group(1)), path is not None
    return out


def hit(path, line, text):
    return dict(path=path, line=line, text=text.strip()[:MAX_TEXT])


def declared(text):
    """The method a line declares, or None."""
    m = DECL.match(text)
    name = m and (m.group("k") or m.group("j"))
    return name if name and name not in NOT_A_METHOD else None


def method_at(lines, index):
    """The method a lock line belongs to. An annotation above a declaration belongs to the next one, any other line to the
    nearest one above."""
    decl = lambda i: declared(lines[i])
    if lines[index].lstrip().startswith("@"):
        for i in range(index + 1, min(index + 8, len(lines))):
            if decl(i):
                return decl(i), lines[i]
    for i in range(index, max(index - 60, -1), -1):
        if decl(i):
            return decl(i), lines[i]
    return None, ""


def locking_at_head(repo, head):
    """Every line holding a lock construct at head, with its method, from `git grep` and the files it names."""
    out = git(["grep", "-nIiE", GIT_ERE, head, "--"] + SPEC, repo)
    sites, files = [], {}
    for raw in out.splitlines():
        _, path, number, text = raw.split(":", 3)
        if not LOCK_RE.search(text):
            continue
        if path not in files:
            files[path] = git(["show", f"{head}:{path}"], repo).splitlines()
        name, declaration = method_at(files[path], int(number) - 1)
        sites.append(dict(hit(path, int(number), text), method=name, private=bool(re.search(r"\bprivate\b", declaration))))
    return sites, files


def holders(sites, files):
    """Method names that hold a lock, with the first lock site each reaches. A private one adds the methods of its file that call it."""
    named = {}
    for s in sites:
        if s["method"]:
            named.setdefault(s["method"], s)
    for s in sites:
        if not (s["method"] and s["private"]):
            continue
        call = re.compile(rf"\b{re.escape(s['method'])}\s*\(")
        lines = files[s["path"]]
        for i, text in enumerate(lines):
            if call.search(text) and declared(text) != s["method"]:
                outer, _ = method_at(lines, i)
                if outer and outer != s["method"]:
                    named.setdefault(outer, s)
    return named


def new_callers(added, named):
    """Added lines that call a method that holds a lock. Declarations and lines that are themselves lock hits are left out."""
    out = []
    for name, site in sorted(named.items()):
        call = re.compile(rf"\b{re.escape(name)}\s*\(")
        found = [(p, n, t) for p, n, t in added if call.search(t) and declared(t) != name and not LOCK_RE.search(t)]
        out += [dict(hit(p, n, t), method=name, locked_at=dict(path=site["path"], line=site["line"]))
                for p, n, t in found[:MAX_CALLERS]]
    return out


def analyse(repo, base, head):
    base, head = verify(repo, base), verify(repo, head)
    added = added_lines(repo, base, head)
    sites, files = locking_at_head(repo, head)
    return dict(base=base, head=head,
                added=[hit(p, n, t) for p, n, t in added if LOCK_RE.search(t)],
                locking=sites,
                callers=new_callers(added, holders(sites, files)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog=__doc__.split("\n\n", 1)[1])
    parser.add_argument("--repo", default=".", help="repository checkout (default .)")
    parser.add_argument("--base", required=True, help="the merge base of the change")
    parser.add_argument("--head", required=True, help="the head commit")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(analyse(args.repo, args.base, args.head), indent=2))
    except GitError as error:
        print(f"lock-hits: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
