"""Tests of the prose reader's check (prose_review.py, `pr_focus.py prose-check`) and its dispatch entry. Run: python3 test_prose_review.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import dispatch  # noqa: E402
import prose_review  # noqa: E402

PR_FOCUS = os.path.join(HERE, "pr_focus.py")
PROSE = "# A page\n\nSome prose.\n"


class Dir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = self._tmp.name

    def write(self, name, text):
        with open(os.path.join(self.out, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def review(self, **data):
        self.write("prose-review.json", json.dumps(data))

    def sha(self):
        return prose_review.sha256_of(os.path.join(self.out, "prose.md"))

    def cli(self, *args):
        p = subprocess.run([sys.executable, PR_FOCUS, "prose-check", "--out", self.out, *args], capture_output=True, text=True)
        return p.returncode, p.stdout


class CheckTest(Dir):
    def test_missing_review_with_require_is_refused(self):
        self.write("prose.md", PROSE)
        self.assertEqual(prose_review.check(self.out, True)[0], "refused")

    def test_missing_review_without_require_is_ok(self):
        self.write("prose.md", PROSE)
        self.assertEqual(prose_review.check(self.out)[0], "ok")

    def test_sha_mismatch_is_refused(self):
        self.write("prose.md", PROSE)
        self.review(sha256="0" * 64, changes=[])
        status, lines = prose_review.check(self.out)
        self.assertEqual(status, "refused")
        self.assertIn("sha256", lines[0])

    def test_matching_sha_without_changes_is_ok(self):
        self.write("prose.md", PROSE)
        self.review(sha256=self.sha(), changes=[])
        self.assertEqual(prose_review.check(self.out, True)[0], "ok")

    def test_matching_sha_with_changes_is_open_and_lists_them(self):
        self.write("prose.md", PROSE)
        self.review(sha256=self.sha(), changes=[{"line": 3, "text": "Some prose.", "rewrite": "Clearer prose."}])
        status, lines = prose_review.check(self.out)
        self.assertEqual(status, "open")
        self.assertEqual(lines, ["line 3: Some prose. -> Clearer prose."])

    def test_malformed_review_is_refused(self):
        self.write("prose.md", PROSE)
        for body in ("{not json", json.dumps({"sha256": self.sha()}), json.dumps({"sha256": self.sha(), "changes": "x"})):
            self.write("prose-review.json", body)
            self.assertEqual(prose_review.check(self.out)[0], "refused", body)

    def test_missing_prose_is_refused_even_without_require(self):
        self.review(sha256="x", changes=[])
        self.assertEqual(prose_review.check(self.out)[0], "refused")


class ProseCheckCommandTest(Dir):
    def test_exit_codes(self):
        self.write("prose.md", PROSE)
        self.assertEqual(self.cli("--require")[0], 1)
        self.assertEqual(self.cli()[0], 0)
        self.review(sha256=self.sha(), changes=[])
        self.assertEqual(self.cli("--require")[0], 0)
        self.review(sha256=self.sha(), changes=[{"line": 1, "text": "a", "rewrite": "b"}])
        code, out = self.cli()
        self.assertEqual(code, 2)
        self.assertIn("line 1: a -> b", out)
        self.review(sha256="0" * 64, changes=[])
        self.assertEqual(self.cli()[0], 1)

    def test_missing_prose_exits_1(self):
        self.assertEqual(self.cli()[0], 1)


class DispatchProseTest(Dir):
    def check(self, entry_set):
        self.assertEqual(entry_set["mode"], "subagents")
        (e,) = entry_set["entries"]
        self.assertEqual((e["model"], e["effort"]), ("sonnet", "medium"))
        self.assertTrue(e["brief"].endswith(os.path.join("references", "prose-review.md")))
        self.assertTrue(os.path.exists(e["brief"]))
        self.assertEqual(e["prose_md"], os.path.join(self.out, "prose.md"))
        self.assertEqual(e["review"], os.path.join(self.out, "prose-review.json"))

    def test_function(self):
        self.check(dispatch.prose(self.out))

    def test_cli(self):
        p = subprocess.run([sys.executable, PR_FOCUS, "dispatch", "--out", self.out, "--prose"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.check(json.loads(p.stdout))


class PublicReleaseTest(Dir):
    FILES = ("prose_review.py", "dispatch.py", "pr_focus.py", os.path.join("..", "references", "prose-review.md"))

    def test_public_install_without_a_review_passes(self):
        self.write("prose.md", PROSE)
        self.assertEqual(self.cli()[0], 0)


if __name__ == "__main__":
    unittest.main()
