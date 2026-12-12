#!/usr/bin/env python3
"""Checks that everything pr-focus needs is installed, and says how to fix what is not.

    doctor.py
    doctor.py --impeccable    prints the path of the Impeccable launcher, exit 3 when it is not installed

Exits 0 when every required piece is there and 1 otherwise. The optional pr-read button is reported and never fails the check."""
import json
import os
import re
import shutil
import subprocess
import sys

# The scripts use str.removeprefix, which came in with Python 3.9
MIN_PYTHON = (3, 9)

IMPECCABLE_FIX = ("/plugin marketplace add pbakaus/impeccable, then open /plugin, choose Discover and install Impeccable. "
                  "Or copy the skill to ~/.claude/skills/impeccable")

# name, what it is for, how to install it. `minimum` is a version tuple the tool must reach.
TOOLS = [
    dict(name="python3", minimum=MIN_PYTHON, why="runs every pr-focus script",
         fix="brew install python (macOS), sudo apt install python3 (Debian, Ubuntu), or https://www.python.org/downloads/"),
    dict(name="git", why="reads the pull request's commits and files",
         fix="brew install git (macOS), sudo apt install git (Debian, Ubuntu), or https://git-scm.com/downloads"),
    dict(name="jq", why="records the published page's URL in the state file",
         fix="brew install jq (macOS), sudo apt install jq (Debian, Ubuntu), or https://jqlang.github.io/jq/download/"),
    dict(name="gh", why="reads the pull request from GitHub",
         fix="brew install gh (macOS), sudo apt install gh (Debian, Ubuntu), or https://cli.github.com/"),
]
# Exit status of `--impeccable` when no launcher is installed. Status 1 and 2 stay with Python, such as an uncaught exception or a missing script
NOT_INSTALLED = 3
GH_AUTH_FIX = "gh auth login, or gh auth refresh when the login has only expired"
# Only pr-focus's own test suite runs node, so a missing node never blocks a review
NODE = dict(name="node", why="runs pr-focus's own test suite, not needed to review a pull request",
            fix="brew install node (macOS), sudo apt install nodejs (Debian, Ubuntu), or https://nodejs.org/")


def run(cmd):
    """(exit code, output) of `cmd`, or (None, "") when it cannot start."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return p.returncode, (p.stdout + p.stderr).strip()


def version_of(name, runner):
    """The (major, minor) a tool reports for `--version`, or None."""
    code, out = runner([name, "--version"])
    m = re.search(r"(\d+)\.(\d+)", out) if code == 0 else None
    return (int(m.group(1)), int(m.group(2))) if m else None


def gh_authenticated(runner):
    """Whether the active account of each configured host is logged in. The check does not refresh a token. A gh that does not know
    those flags is asked the plain way."""
    code, out = runner(["gh", "auth", "status", "--active", "--no-refresh"])
    if code != 0 and "unknown flag" in out:
        code, _ = runner(["gh", "auth", "status"])
    return code == 0


def _runnable(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _launcher_in(folder):
    """The runnable `scripts/impeccable` below `folder`, looking at most four levels down, else None."""
    for root, dirs, files in os.walk(folder):
        # Depth from `folder` itself, whatever its spelling, so the count never depends on trailing separators or on `..`
        if os.path.relpath(root, folder).count(os.sep) >= 3:
            dirs[:] = []
        if os.path.basename(os.path.realpath(root)) == "scripts" and "impeccable" in files and _runnable(os.path.join(root, "impeccable")):
            return os.path.join(root, "impeccable")
    return None


def impeccable_found(home):
    """The Impeccable launcher the verify step runs, from the skill folder or from a Claude Code plugin install, as
    (launcher path, where it was found), else None. The doctor and the verify step both ask this."""
    folder = os.path.join(home, ".claude", "skills", "impeccable")
    if os.path.isfile(os.path.join(folder, "SKILL.md")):
        launcher = os.path.join(folder, "scripts", "impeccable")
        if _runnable(launcher):
            return launcher, folder
    try:
        with open(os.path.join(home, ".claude", "plugins", "installed_plugins.json")) as fh:
            plugins = json.load(fh).get("plugins", {})
    except (OSError, ValueError, AttributeError):
        return None
    if isinstance(plugins, dict):
        for key, records in plugins.items():
            if "impeccable" not in key.lower():
                continue
            # A record counts only while the install folder it names exists
            paths = [r.get("installPath") for r in records if isinstance(r, dict)] if isinstance(records, list) else []
            for path in paths:
                launcher = _launcher_in(path) if isinstance(path, str) and os.path.isdir(path) else None
                if launcher:
                    return launcher, "plugin " + key
    return None


def check(which=shutil.which, runner=run, home=os.path.expanduser("~")):
    """[(status, label, detail, fix)] with status ok, missing or optional. `fix` is None for ok."""
    rows = []
    for t in TOOLS:
        if not which(t["name"]):
            rows.append(("missing", t["name"], "not on PATH, " + t["why"], t["fix"]))
            continue
        need = t.get("minimum")
        have = version_of(t["name"], runner) if need else None
        if need and have is None:
            rows.append(("missing", t["name"], "version could not be read, %d.%d or later is needed" % need, t["fix"]))
        elif need and have < need:
            rows.append(("missing", t["name"], "version %d.%d is too old, %d.%d or later is needed" % (have + need), t["fix"]))
        else:
            rows.append(("ok", t["name"], "found", None))
    if which(NODE["name"]):
        rows.append(("ok", "node", "found, optional", None))
    else:
        rows.append(("optional", "node", "not on PATH, optional: " + NODE["why"] + ". " + NODE["fix"], None))
    if which("gh"):
        if gh_authenticated(runner):
            rows.append(("ok", "gh auth", "authenticated", None))
        else:
            rows.append(("missing", "gh auth", "gh is not authenticated, " + TOOLS[-1]["why"], GH_AUTH_FIX))
    found = impeccable_found(home)
    if found:
        rows.append(("ok", "impeccable", "found at " + found[1], None))
    else:
        rows.append(("missing", "impeccable", "skill not found, it checks the finished page", IMPECCABLE_FIX))
    if os.path.exists(os.path.join(home, ".claude", "skills", "pr-read", "SKILL.md")):
        rows.append(("ok", "pr-read", "found, optional", None))
    else:
        rows.append(("optional", "pr-read", "not installed, optional: the page then leaves out its read button", None))
    return rows


def main(argv):
    if argv[1:] == ["--impeccable"]:
        # The verify step runs this to learn where its design check is, so it and the doctor cannot disagree
        found = impeccable_found(os.path.expanduser("~"))
        if not found:
            print("Impeccable not found. Run pr-focus doctor.", file=sys.stderr)
            return NOT_INSTALLED
        print(found[0])
        return 0
    rows = check()
    for status, label, detail, fix in rows:
        print("%-8s %-11s %s" % ({"ok": "ok", "missing": "MISSING", "optional": "optional"}[status], label, detail))
        if fix:
            print("         fix: " + fix)
    missing = [r for r in rows if r[0] == "missing"]
    print("\n%s" % ("pr-focus is set up." if not missing else "%d required piece%s missing." % (len(missing), "" if len(missing) == 1 else "s")))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
