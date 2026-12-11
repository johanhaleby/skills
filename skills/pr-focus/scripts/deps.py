"""Where the files that other skills own are found. One resolver, so a script that runs through a symlinked install and one that runs
from a copy of the repository look in the same places.

The skills root is the folder that holds this skill's folder, taken from the real path of this file. A symlink such as
`~/.claude/skills/pr-focus` therefore leads to the folder the skill really lives in, and its siblings are the ones found there."""
import os

PR_FOCUS = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
ROOT = os.path.dirname(PR_FOCUS)
VENDORED = os.path.join(PR_FOCUS, "vendored")
# The optional companion skill that records an author's read of a pull request. The page offers the read only where it is found
PR_READ = "pr-read/SKILL.md"


def find(relpath, vendored=True):
    """The path of `relpath` below the skills root, else, when `vendored` is true, the file of the same base name in this skill's
    `vendored` folder, else None. A caller that asks for a skill itself, which is never vendored, passes `vendored=False`."""
    original = os.path.join(ROOT, relpath)
    if os.path.exists(original):
        return original
    if vendored:
        copy = os.path.join(VENDORED, os.path.basename(relpath))
        if os.path.exists(copy):
            return copy
    return None
