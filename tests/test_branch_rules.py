# SPDX-License-Identifier: Apache-2.0
"""A branch cannot change the rules that judge it, and what the gate leaves out says why."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from suite_gate import gate

from tests import session_fixture
from tests.test_mcp import PINNED, installed

ROOT = Path(__file__).resolve().parent.parent
RULES = "ci/gate-rules.json"
STRICT = dict(json.loads(Path(gate.BUILTIN["ci"]).read_text()), name="repo", version=3)
LOOSE = dict(STRICT, name="loose", verdict={"fail": [], "warn": []})
PLAIN = {"name": "app", "version": "1.0.0"}
HOOKED = dict(PLAIN, scripts={"postinstall": "node setup.js"})


class Repo(unittest.TestCase):
    """main has a rules file; each branch changes something about it."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="suite-gate-rules-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.repo = os.path.join(self.tmp, "app")
        os.makedirs(self.home)
        os.makedirs(self.repo)
        self.env = dict(session_fixture.env(self.home), PYTHONPATH=str(ROOT))
        self.git("init", "-q", "-b", "main")
        self.commit({"package.json": PLAIN, "yarn.lock": "# 1\n", "Cargo.lock": "# 1\n"})
        self.git("branch", "before-rules")
        self.commit({RULES: STRICT})

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo] + list(args), check=True, env=self.env,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()

    def commit(self, files, branch=None, start="main"):
        if branch:
            self.git("checkout", "-q", "-b", branch, start)
        for name, data in files.items():
            path = Path(self.repo, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data if isinstance(data, str) else json.dumps(data))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")

    def rules(self, base, ref, path=None, builtin="default"):
        base_commit, ref_commit = gate._commit(self.repo, base), gate._commit(self.repo, ref)
        ctx = {"repo": self.repo, "base": base, "ref": ref, "base_commit": base_commit,
               "ref_commit": ref_commit,
               "paths": gate.changed(self.repo, base_commit, ref_commit)[1]}
        rules, _, note = gate.branch_rules(ctx, path or os.path.join(self.repo, RULES), builtin)
        return rules["name"], note


class WhichRules(Repo):
    """Which copy of the rules file is read. Needs only git."""

    def test_a_changed_file_is_read_at_base_and_reported(self):
        self.commit({RULES: LOOSE}, "loose")
        name, note = self.rules("main", "loose")
        self.assertEqual(name, "repo")
        self.assertEqual((note["path"], note["used"]), (RULES, "base"))
        self.assertIn("loose changes the gate's rules file " + RULES, note["message"])

    def test_a_deleted_file_is_read_at_base(self):
        self.git("checkout", "-q", "-b", "gone")
        self.git("rm", "-q", RULES)
        self.git("commit", "-q", "-m", "gone")
        name, note = self.rules("main", "gone")
        self.assertEqual((name, note["used"]), ("repo", "base"))

    def test_uncommitted_edits_are_not_read(self):
        self.commit({"package.json": HOOKED}, "work")
        Path(self.repo, RULES).write_text(json.dumps(LOOSE))
        self.assertEqual(self.rules("main", "work"), ("repo", None))

    def test_the_tip_of_base_counts_not_the_merge_base(self):
        """A branch cut before the rules were tightened is judged by today's rules."""
        self.commit({RULES: LOOSE}, "old-main", "before-rules")
        self.commit({"package.json": HOOKED}, "old-branch", "old-main")
        self.git("checkout", "-q", "old-main")
        self.commit({RULES: STRICT})
        self.git("checkout", "-q", "old-branch")
        self.assertEqual(self.rules("old-main", "old-branch"), ("repo", None))

    def test_a_file_only_the_branch_has_is_not_used(self):
        self.commit({RULES: LOOSE}, "adds", "before-rules")
        for builtin in ("default", "ci"):
            name, note = self.rules("before-rules", "adds", builtin=builtin)
            self.assertEqual((name, note["used"]), (builtin, "built-in"))

    @unittest.skipIf(os.name == "nt", "symbolic links need a privilege on Windows")
    def test_a_link_to_a_file_the_branch_has_is_not_used(self):
        self.commit({"lax/gate-rules.json": LOOSE}, "link", "before-rules")
        os.symlink("lax", os.path.join(self.repo, "ci"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "link")
        name, note = self.rules("before-rules", "link")
        self.assertEqual((name, note["used"]), ("default", "built-in"))

    def test_a_name_that_differs_only_in_case_is_not_used(self):
        """On macOS and Windows the file system opens CI/Gate-Rules.json as ci/gate-rules.json."""
        for name in ("CI/Gate-Rules.json", "ci/gate-rule\u017f.json"):
            with self.subTest(name):
                branch = "case-%d" % len(self.git("branch", "--list").splitlines())
                self.commit({name: LOOSE}, branch, "before-rules")
                path, write = Path(self.repo, RULES), not Path(self.repo, RULES).exists()
                if write:   # a case-sensitive file system: the file as macOS would show it
                    path.parent.mkdir(exist_ok=True)
                    path.write_text(json.dumps(LOOSE))
                name_used, note = self.rules("before-rules", branch)
                if write:
                    path.unlink()
                self.assertEqual((name_used, note and note["used"]), ("default", "built-in"))

    def test_a_file_in_a_submodule_the_branch_adds_is_not_used(self):
        """A checkout with submodules fills ci/ from a repository the branch names."""
        self.git("checkout", "-q", "-b", "sub", "before-rules")
        commit = self.git("rev-parse", "HEAD")
        self.git("update-index", "--add", "--cacheinfo", "160000,%s,ci" % commit)
        self.git("commit", "-q", "-m", "submodule")
        Path(self.repo, "ci").mkdir()
        Path(self.repo, RULES).write_text(json.dumps(LOOSE))   # the submodule's file
        name, note = self.rules("before-rules", "sub")
        self.assertEqual((name, note and note["used"]), ("default", "built-in"))

    def test_the_callers_own_file_is_read_as_it_is(self):
        outside = os.path.join(self.tmp, "mine.json")
        untracked = os.path.join(self.repo, "mine.json")
        for path in (outside, untracked):
            Path(path).write_text(json.dumps(dict(LOOSE, name="mine")))
            self.assertEqual(self.rules("main", "main", path), ("mine", None))

    def test_a_broken_file_at_base_is_an_error(self):
        self.commit({RULES: "{"})
        with self.assertRaises(gate.GateError) as ctx:
            self.rules("main", "main")
        self.assertIn("cannot read rules %s at main" % RULES, str(ctx.exception))


@unittest.skipUnless(installed() == PINNED, "needs the audit tools in requirements-test.txt")
class EndToEnd(Repo):
    def cli(self, base, ref, *extra):
        proc = subprocess.run([sys.executable, "-m", "suite_gate", "gate", base, ref] + list(extra),
                              cwd=self.repo, env=self.env, stdout=subprocess.PIPE,
                              universal_newlines=True)
        return proc.returncode, proc.stdout

    def action(self, head):
        work = tempfile.mkdtemp(dir=self.tmp)
        self.git("clone", "-q", "file://" + self.repo, work)
        subprocess.run(["git", "-C", work, "checkout", "-q", "--detach", "origin/" + head],
                       check=True, env=self.env)
        summary = os.path.join(work, ".git", "summary.md")
        env = dict(self.env, GITHUB_WORKSPACE=work, GITHUB_BASE_REF="main", GITHUB_HEAD_REF=head,
                   RUNNER_TEMP=self.tmp, GATE_RULES=RULES, GITHUB_STEP_SUMMARY=summary)
        proc = subprocess.run([sys.executable, "-m", "suite_gate", "action"], cwd=work, env=env,
                              stdout=subprocess.PIPE, universal_newlines=True)
        return proc.returncode, proc.stdout, Path(summary).read_text()

    def test_emptying_the_verdict_does_not_pass_an_install_script(self):
        self.commit({"package.json": HOOKED, RULES: LOOSE}, "sneaky")
        code, out = self.cli("main", "sneaky", "--rules", RULES)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("FAIL: sneaky into main (rules repo 3)\n"), out)
        self.assertIn("  rules          warn     sneaky changes the gate's rules file " + RULES, out)
        code, out, summary = self.action("sneaky")
        self.assertEqual(code, 1, out)
        self.assertIn("::error file=package.json,", out)
        self.assertIn("::warning file=%s,title=suite-gate rules::" % RULES, out)
        self.assertIn("**Rules:** HEAD changes the gate's rules file " + RULES, summary)

    def test_a_rules_change_alone_warns(self):
        self.commit({RULES: LOOSE}, "loose")
        code, out = self.cli("main", "loose", "--rules", RULES)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("WARN: "), out)

    def test_unread_lockfiles_are_named(self):
        self.commit({"yarn.lock": "# 2\n", "sub/Cargo.lock": "# 2\n"}, "locks")
        _, out = self.cli("main", "locks")
        self.assertIn("  release-drift  skipped  changed: sub/Cargo.lock, yarn.lock; release-drift "
                      "does not read this format", out)

    def test_a_branch_ref_contains_is_not_an_overlap(self):
        self.commit({"app.py": "1\n"}, "feature")
        self.git("update-ref", "refs/heads/pushed", "feature")
        self.commit({"app.py": "2\n"})
        code, out = self.cli("main", "feature")
        self.assertTrue(out.startswith("PASS: "), out)
        self.assertNotIn("pushed", out)
        self.commit({"app.py": "3\n"}, "other")
        code, out = self.cli("main", "feature")
        self.assertIn("feature and other both change app.py", out)
        self.assertIn("against 1 other branch(es) under refs/heads/", out)


if __name__ == "__main__":
    unittest.main()
