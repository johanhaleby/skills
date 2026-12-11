"""Tests of doctor.py: a missing tool, an old python, an unauthenticated gh, Impeccable in either place, and everything present.
Run: python3 test_doctor.py"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import doctor  # noqa: E402


def runner(auth=0, python="Python 3.12.1"):
    def run(cmd):
        if cmd[1:3] == ["auth", "status"]:
            return auth, ""
        return 0, python if cmd[0] == "python3" else cmd[0] + " 1.2.3"
    return run


def which_without(*gone):
    return lambda name: None if name in gone else "/usr/bin/" + name


class Doctor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name

    def rows(self, which=None, run=None):
        return {r[1]: r for r in doctor.check(which or which_without(), run or runner(), self.home)}

    def install_skill(self):
        os.makedirs(os.path.join(self.home, ".claude", "skills", "impeccable"))
        open(os.path.join(self.home, ".claude", "skills", "impeccable", "SKILL.md"), "w").close()

    def install_plugin(self, key="impeccable@impeccable", **record):
        os.makedirs(os.path.join(self.home, ".claude", "plugins"))
        with open(os.path.join(self.home, ".claude", "plugins", "installed_plugins.json"), "w") as fh:
            json.dump({"version": 2, "plugins": {key: [dict(scope="user", **record)]}}, fh)

    def test_all_present(self):
        self.install_skill()
        rows = doctor.check(which_without(), runner(), self.home)
        self.assertEqual([r for r in rows if r[0] == "missing"], [])

    def test_missing_tool_names_what_it_is_for_and_the_fix(self):
        self.install_skill()
        r = self.rows(which=which_without("jq"))["jq"]
        self.assertEqual(r[0], "missing")
        self.assertIn("state file", r[2])
        self.assertIn("brew install jq", r[3])

    def test_old_python(self):
        self.assertEqual(self.rows(run=runner(python="Python 3.8.10"))["python3"][0], "missing")

    def test_gh_not_authenticated(self):
        rows = self.rows(run=runner(auth=1))
        self.assertEqual(rows["gh auth"][0], "missing")
        self.assertIn("gh auth login", rows["gh auth"][3])
        self.assertEqual(rows["gh"][0], "ok")

    def test_missing_gh_does_not_report_auth(self):
        self.assertNotIn("gh auth", self.rows(which=which_without("gh")))

    def test_impeccable_missing(self):
        r = self.rows()["impeccable"]
        self.assertEqual(r[0], "missing")
        self.assertIn("/plugin marketplace add pbakaus/impeccable", r[3])

    def test_impeccable_as_skill_folder(self):
        self.install_skill()
        self.assertEqual(self.rows()["impeccable"][0], "ok")

    def test_impeccable_as_plugin(self):
        self.install_plugin(installPath=self.home)
        self.assertEqual(self.rows()["impeccable"][0], "ok")

    def test_other_plugin_does_not_count(self):
        self.install_plugin("other@market", installPath=self.home)
        self.assertEqual(self.rows()["impeccable"][0], "missing")

    def test_unreadable_plugin_file_is_missing_not_a_crash(self):
        os.makedirs(os.path.join(self.home, ".claude", "plugins"))
        with open(os.path.join(self.home, ".claude", "plugins", "installed_plugins.json"), "w") as fh:
            fh.write("{")
        self.assertEqual(self.rows()["impeccable"][0], "missing")

    def test_empty_skill_folder_is_missing(self):
        os.makedirs(os.path.join(self.home, ".claude", "skills", "impeccable"))
        self.assertEqual(self.rows()["impeccable"][0], "missing")

    def test_plugin_whose_install_folder_is_gone_is_missing(self):
        self.install_plugin(installPath=os.path.join(self.home, "gone"))
        self.assertEqual(self.rows()["impeccable"][0], "missing")

    def test_plugin_record_without_install_path_is_missing(self):
        self.install_plugin()
        self.assertEqual(self.rows()["impeccable"][0], "missing")

    def test_malformed_install_path_does_not_crash(self):
        self.install_plugin(installPath=[])
        self.assertEqual(self.rows()["impeccable"][0], "missing")

    def test_plugin_with_install_folder(self):
        self.install_plugin(installPath=self.home)
        self.assertEqual(self.rows()["impeccable"][0], "ok")

    def test_unreadable_python_version_is_missing(self):
        run = lambda cmd: (1, "") if cmd[0] == "python3" else (0, "x 1.0")
        self.assertEqual(self.rows(run=run)["python3"][0], "missing")

    def test_auth_check_does_not_refresh_or_look_at_other_accounts(self):
        seen = []
        doctor.gh_authenticated(lambda cmd: seen.append(cmd) or (0, ""))
        self.assertEqual(seen, [["gh", "auth", "status", "--active", "--no-refresh"]])

    def test_old_gh_without_the_flags_is_asked_the_plain_way(self):
        def run(cmd):
            return (0, "") if cmd == ["gh", "auth", "status"] else (1, "unknown flag: --active")
        self.assertTrue(doctor.gh_authenticated(run))

    def test_node_is_optional_never_missing(self):
        self.assertEqual(self.rows(which=which_without("node"))["node"][0], "optional")

    def test_exit_code_follows_the_required_pieces(self):
        from unittest import mock
        with mock.patch.object(doctor, "check", return_value=[("ok", "git", "found", None), ("optional", "pr-read", "x", None)]), \
                mock.patch("builtins.print"):
            self.assertEqual(doctor.main(), 0)
        with mock.patch.object(doctor, "check", return_value=[("missing", "jq", "x", "fix")]), mock.patch("builtins.print"):
            self.assertEqual(doctor.main(), 1)

    def test_pr_read_is_optional_never_missing(self):
        self.assertEqual(self.rows()["pr-read"][0], "optional")


if __name__ == "__main__":
    unittest.main()
