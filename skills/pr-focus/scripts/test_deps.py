"""Tests of deps.py: where the files of other skills are found, from the original skills root, from the vendored copy, and through a
symlinked install of this skill. Run: python3 test_deps.py"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import deps  # noqa: E402

LOCK_HITS = "oversight/scripts/lock-hits.py"


def touch(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    return path


class Find(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.vendored = os.path.join(tmp.name, "skills"), os.path.join(tmp.name, "skills", "pr-focus", "vendored")
        for name in ("ROOT", "VENDORED"):
            patcher = mock.patch.object(deps, name, self.root if name == "ROOT" else self.vendored)
            patcher.start()
            self.addCleanup(patcher.stop)

    def original(self):
        return touch(os.path.join(self.root, LOCK_HITS))

    def copy(self):
        return touch(os.path.join(self.vendored, "lock-hits.py"))

    def test_the_original_is_preferred_when_the_vendored_copy_exists_too(self):
        original = self.original()
        self.copy()
        self.assertEqual(deps.find(LOCK_HITS), original)

    def test_the_vendored_copy_is_used_when_the_original_is_missing(self):
        copy = self.copy()
        self.assertEqual(deps.find(LOCK_HITS), copy)

    def test_nothing_is_found_when_neither_exists(self):
        self.assertIsNone(deps.find(LOCK_HITS))

    def test_a_search_without_vendored_ignores_the_vendored_copy(self):
        self.copy()
        self.assertIsNone(deps.find(LOCK_HITS, vendored=False))

    def test_a_search_without_vendored_still_finds_the_original(self):
        original = self.original()
        self.assertEqual(deps.find(LOCK_HITS, vendored=False), original)

    def test_the_vendored_copy_is_looked_up_by_base_name(self):
        copy = touch(os.path.join(self.vendored, "tests-rules.md"))
        self.assertEqual(deps.find("oversight/tests-rules.md"), copy)


class ThroughASymlink(unittest.TestCase):
    """The install at ~/.claude/skills/pr-focus is a symlink to the folder the skill really lives in, whose siblings are the other skills."""

    def run_find(self, scripts_dir, relpath, *args):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import deps; print(deps.find(sys.argv[2], *map(eval, sys.argv[3:])))"
        r = subprocess.run([sys.executable, "-c", code, scripts_dir, relpath, *args], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_the_original_under_the_real_root_is_found_through_a_symlinked_skill_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            real = os.path.join(tmp, "real")
            shutil.copy(os.path.join(HERE, "deps.py"), touch(os.path.join(real, "pr-focus", "scripts", "deps.py")))
            sibling = touch(os.path.join(real, LOCK_HITS))
            os.makedirs(os.path.join(tmp, "skills"))
            os.symlink(os.path.join(real, "pr-focus"), os.path.join(tmp, "skills", "pr-focus"))
            found = self.run_find(os.path.join(tmp, "skills", "pr-focus", "scripts"), LOCK_HITS)
            self.assertEqual(found, sibling)

    def test_a_sibling_next_to_the_symlink_and_not_next_to_the_real_folder_is_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            real = os.path.join(tmp, "real")
            shutil.copy(os.path.join(HERE, "deps.py"), touch(os.path.join(real, "pr-focus", "scripts", "deps.py")))
            touch(os.path.join(tmp, "skills", LOCK_HITS))
            os.symlink(os.path.join(real, "pr-focus"), os.path.join(tmp, "skills", "pr-focus"))
            self.assertEqual(self.run_find(os.path.join(tmp, "skills", "pr-focus", "scripts"), LOCK_HITS), "None")

    def test_the_constants_name_the_real_folder_of_the_skill(self):
        self.assertEqual(deps.PR_FOCUS, os.path.dirname(HERE))
        self.assertEqual(deps.ROOT, os.path.dirname(deps.PR_FOCUS))
        self.assertEqual(deps.VENDORED, os.path.join(deps.PR_FOCUS, "vendored"))
        self.assertEqual(deps.PR_READ, "pr-read/SKILL.md")


if __name__ == "__main__":
    unittest.main()
