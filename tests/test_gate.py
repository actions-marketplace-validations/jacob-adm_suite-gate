# SPDX-License-Identifier: Apache-2.0
"""suite-gate gate: verdicts from the released tools on a fixture repository, and the rules."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from suite_gate import gate, mcp
from suite_gate.envelope import validate

from tests import session_fixture
from tests.test_mcp import PINNED, installed

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(installed() == PINNED, "needs the audit tools in requirements-test.txt")
class Verdicts(unittest.TestCase):
    """One branch per verdict; release-drift reads a package cache, so no registry is asked."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="suite-gate-gate-")
        root = os.path.realpath(cls.tmp)
        cls.repo, cls.cache, home = session_fixture.build_gate(root)
        cls.env = dict(session_fixture.env(home), PYTHONPATH=str(ROOT))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_gate(self, ref, *extra, env=None):
        proc = subprocess.run([sys.executable, "-m", "suite_gate", "gate", "--repo", self.repo,
                               "--lockfile-cache", self.cache, "--json", "main", ref] + list(extra),
                              env=env or self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True)
        result = json.loads(proc.stdout) if proc.stdout else None
        if result is not None:
            self.assertEqual(result["exit"], proc.returncode)
            for check in result["checks"]:
                if "result" in check:
                    self.assertEqual(validate(check["result"]), [])
        return proc, result

    def statuses(self, result):
        return [(c["tool"], c["status"]) for c in result["checks"]]

    def test_clean_branch_passes(self):
        proc, result = self.run_gate("clean")
        self.assertEqual((proc.returncode, result["verdict"]), (0, "pass"))
        self.assertEqual(self.statuses(result), [("git-surface", "ran"), ("trust-path", "skipped"),
                                                 ("release-drift", "skipped"), ("git-overlap", "ran")])
        self.assertEqual(result["changed"], ["app.py"])

    def test_workflow_change_fails_and_runs_trust_path(self):
        proc, result = self.run_gate("ci")
        self.assertEqual((proc.returncode, result["verdict"]), (1, "fail"))
        trust = [c for c in result["checks"] if c["tool"] == "trust-path"][0]
        self.assertEqual((trust["status"], trust["reason"]), ("ran", "changed: .github/workflows/ci.yml"))
        surface = [c for c in result["checks"] if c["tool"] == "git-surface"][0]["result"]
        self.assertEqual([(f["rule"], f["severity"]) for f in surface["findings"]],
                         [("git-surface.ci", "high")])

    def test_overlap_alone_warns(self):
        proc, result = self.run_gate("notes-a")
        self.assertEqual((proc.returncode, result["verdict"]), (0, "warn"))
        overlap = [c for c in result["checks"] if c["tool"] == "git-overlap"][0]["result"]
        self.assertEqual(overlap["findings"][0]["message"], "notes-a and notes-b both change NOTES.md")

    def test_lockfile_upgrade_runs_release_drift(self):
        proc, result = self.run_gate("deps")
        self.assertEqual((proc.returncode, result["verdict"]), (1, "fail"))
        drift = [c for c in result["checks"] if c["tool"] == "release-drift"][0]
        self.assertEqual((drift["path"], drift["reason"]), ("requirements.txt", "changed: requirements.txt"))
        high = [f["message"] for f in drift["result"]["findings"] if f["severity"] == "high"]
        self.assertEqual(high, ["demo 1.0 -> 1.1: New .pth file demo_init.pth, with an import line "
                                "that Python runs at every start"])

    def test_new_lockfile_is_skipped_with_its_reason(self):
        _, result = self.run_gate("newlock")
        drift = [c for c in result["checks"] if c["tool"] == "release-drift"][0]
        self.assertEqual((drift["status"], drift["reason"]),
                         ("skipped", "package-lock.json added; nothing to compare"))

    def test_results_are_the_tools_own(self):
        """The gate adds nothing to a finding: git-surface run by hand gives the same object."""
        _, result = self.run_gate("ci")
        embedded = [c for c in result["checks"] if c["tool"] == "git-surface"][0]["result"]
        proc = subprocess.run([shutil.which("git-surface"), "--audit-json", "main"], input="ci\n",
                              cwd=self.repo, env=self.env, stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(embedded, json.loads(proc.stdout))

    def test_result_names_rules_and_commits(self):
        _, result = self.run_gate("clean")
        data = Path(gate.DEFAULT_RULES).read_bytes()
        self.assertEqual(result["rules"], {"name": "default", "version": 1,
                                           "sha256": hashlib.sha256(data).hexdigest()})
        head = subprocess.run(["git", "-C", self.repo, "rev-parse", "clean"], stdout=subprocess.PIPE,
                              universal_newlines=True, env=self.env).stdout.strip()
        self.assertEqual(result["ref"], {"name": "clean", "commit": head})

    def test_text_output(self):
        proc = subprocess.run([sys.executable, "-m", "suite_gate", "gate", "--repo", self.repo,
                               "--lockfile-cache", self.cache, "main", "ci"], env=self.env,
                              stdout=subprocess.PIPE, universal_newlines=True)
        lines = proc.stdout.splitlines()
        self.assertEqual(lines[0], "FAIL: ci into main (rules default 1)")
        self.assertIn("  trust-path     ran      nothing found (changed: .github/workflows/ci.yml)", lines)
        self.assertEqual(lines[-1], "high   git-surface.ci  ci modifies CI file .github/workflows/ci.yml"
                                    "  [.github/workflows/ci.yml]")

    def test_documented_example_is_real_output(self):
        proc = subprocess.run([sys.executable, "-m", "suite_gate", "gate", "--repo", self.repo,
                               "--lockfile-cache", self.cache, "main", "ci"], env=self.env,
                              stdout=subprocess.PIPE, universal_newlines=True)
        text = (ROOT / "docs" / "gate.md").read_text()
        block = text.split("For the `ci` branch", 1)[1].split("```\n", 1)[1].split("```", 1)[0]
        self.assertEqual(block, proc.stdout)

    def test_readme_quick_start_is_real_output(self):
        proc = subprocess.run([sys.executable, "-m", "suite_gate", "gate", "--repo", self.repo,
                               "--lockfile-cache", self.cache, "main", "ci"], env=self.env,
                              stdout=subprocess.PIPE, universal_newlines=True)
        text = (ROOT / "README.md").read_text()
        block = text.split("## Quick start", 1)[1].split("```text\n", 1)[1].split("```", 1)[0]
        self.assertEqual(block, proc.stdout)

    def test_ignore_paths_on_a_real_branch(self):
        """The ci branch's only high finding is a workflow change; ignoring workflows passes it,
        and the finding is still in git-surface's result and in the ignored list."""
        rules = json.loads(Path(gate.DEFAULT_RULES).read_text())
        rules["ignore_paths"] = ["^\\.github/workflows/"]
        path = os.path.join(self.tmp, "rules-ignore.json")
        Path(path).write_text(json.dumps(rules))
        proc, result = self.run_gate("ci", "--rules", path)
        self.assertEqual((proc.returncode, result["verdict"]), (0, "pass"))
        self.assertEqual(result["ignored"], [{"tool": "git-surface", "rule": "git-surface.ci",
                                              "severity": "high", "path": ".github/workflows/ci.yml"}])
        surface = [c for c in result["checks"] if c["tool"] == "git-surface"][0]["result"]
        self.assertEqual([f["rule"] for f in surface["findings"]], ["git-surface.ci"])
        text = subprocess.run([sys.executable, "-m", "suite_gate", "gate", "--repo", self.repo,
                               "--lockfile-cache", self.cache, "--rules", path, "main", "ci"],
                              env=self.env, stdout=subprocess.PIPE, universal_newlines=True).stdout
        self.assertIn("  git-surface    ran      nothing found (always runs)", text)
        self.assertIn("  ignored        1 finding(s) whose path matches the rules' ignore_paths", text)

    def test_warn_rules_on_a_real_branch(self):
        """The ci branch's only high finding is git-surface.ci; listing that rule in warn_rules
        makes the verdict warn and exit 0, and the finding is counted, not ignored."""
        rules = json.loads(Path(gate.DEFAULT_RULES).read_text())
        rules["warn_rules"] = ["git-surface.ci"]
        path = os.path.join(self.tmp, "rules-warn.json")
        Path(path).write_text(json.dumps(rules))
        proc, result = self.run_gate("ci", "--rules", path)
        self.assertEqual((proc.returncode, result["verdict"]), (0, "warn"))
        self.assertEqual(result["ignored"], [])
        proc, result = self.run_gate("ci")
        self.assertEqual((proc.returncode, result["verdict"]), (1, "fail"))

    def test_missing_tools_make_an_error_verdict(self):
        """With no audit tool on PATH every check errors, and the gate cannot pass."""
        bare = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bare, True)
        os.symlink(shutil.which("git"), os.path.join(bare, "git"))
        proc, result = self.run_gate("clean", env=dict(self.env, PATH=bare))
        self.assertEqual((proc.returncode, result["verdict"]), (2, "error"))
        surface = result["checks"][0]
        self.assertEqual(surface["error"], "git-surface is not installed: pip install 'git-surface>=0.4.0'")

    def test_unknown_ref_is_a_usage_error(self):
        proc, result = self.run_gate("nope")
        self.assertEqual((proc.returncode, result), (2, None))
        self.assertEqual(proc.stderr, "suite-gate: not a commit: nope\n")


class MissingObject(unittest.TestCase):
    """A partial clone: git would run the remote's uploadpack command to fetch the object."""

    def test_a_missing_lockfile_is_an_error_and_is_not_fetched(self):
        with tempfile.TemporaryDirectory(prefix="suite-gate-partial-") as tmp:
            root = os.path.realpath(tmp)
            repo, cache, home = session_fixture.build_gate(root)
            env = dict(session_fixture.env(home), PYTHONPATH=str(ROOT))
            script, ran = (os.path.join(root, n).replace("\\", "/") for n in ("f", "ran"))
            with open(script, "w", newline="\n") as handle:
                handle.write("#!/bin/sh\ntouch '%s'\nexit 1\n" % ran)
            os.chmod(script, 0o755)

            def git(*args):
                return subprocess.run(["git", "-C", repo] + list(args), env=env, check=True,
                                      stdout=subprocess.PIPE, universal_newlines=True).stdout
            for key, value in (("core.repositoryformatversion", "1"),
                               ("extensions.partialClone", "o"), ("remote.o.promisor", "true"),
                               ("remote.o.url", root), ("remote.o.uploadpack", script)):
                git("config", key, value)
            # Only the gate itself reads the lockfile, to hand both versions to release-drift.
            rules = os.path.join(root, "rules.json")
            with open(rules, "w") as handle:
                json.dump({"format": "gate-rules/1", "name": "t", "version": 1, "checks": [
                    {"tool": "release-drift", "for_each_changed": ["requirements[.]txt$"]}],
                    "verdict": {"fail": ["high"], "warn": []}}, handle)
            for ref in ("main", "deps"):
                with self.subTest(ref):
                    oid = git("rev-parse", ref + ":requirements.txt").strip()
                    blob = os.path.join(repo, ".git", "objects", oid[:2], oid[2:])
                    os.chmod(blob, 0o600)
                    os.rename(blob, blob + ".kept")
                    proc = subprocess.run(
                        [sys.executable, "-m", "suite_gate", "gate", "--repo", repo, "--rules", rules,
                         "--lockfile-cache", cache, "main", "deps"], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
                    os.rename(blob + ".kept", blob)
                    self.assertFalse(os.path.exists(ran), "the remote's uploadpack command ran")
                    self.assertEqual((proc.returncode, proc.stdout), (2, ""))
                    self.assertIn("partial clone", proc.stderr)


def check(tool="git-surface", severities=(), exit=None, status="ran"):
    """A check entry holding a result with findings of SEVERITIES."""
    findings = [{"severity": s} for s in severities]
    found = any(s != "info" for s in severities)
    result = {"findings": findings, "exit": exit if exit is not None else (1 if found else 0)}
    return {"tool": tool, "status": status, "result": result}


class Precedence(unittest.TestCase):
    """fail, then error, then warn, then pass."""

    def setUp(self):
        self.rules = gate.load_rules()[0]

    def test_order(self):
        cases = [
            ([check(severities=["low"]), check(severities=["high"])], "fail"),
            ([check(exit=2), check(severities=["high"])], "fail"),
            ([check(exit=2), check(severities=["medium"])], "error"),
            ([{"tool": "x", "status": "error", "error": "e"}, check(severities=["low"])], "error"),
            ([check(severities=["medium", "info"])], "warn"),
            ([check(severities=["info"]), {"tool": "x", "status": "skipped"}], "pass"),
            ([], "pass"),
        ]
        for checks, want in cases:
            with self.subTest(want=want, checks=checks):
                self.assertEqual(gate.verdict(checks, self.rules), want)

    def test_rules_decide_what_fails(self):
        rules = dict(self.rules, verdict={"fail": ["high", "medium"], "warn": ["low"]})
        self.assertEqual(gate.verdict([check(severities=["medium"])], rules), "fail")


class IgnorePaths(unittest.TestCase):
    """Findings on paths the rules ignore stay in the result but do not decide the verdict."""

    def setUp(self):
        self.rules = dict(gate.load_rules()[0], ignore_paths=["(^|/)dist/"])

    def finding(self, severity, path):
        return {"rule": "t.x", "severity": severity, "message": "m", "evidence": {"path": path}}

    def check(self, *findings, path=None):
        c = {"tool": "git-surface", "status": "ran",
             "result": {"findings": list(findings), "exit": 1, "errors": []}}
        if path:
            c["path"] = path
        return c

    def test_ignored_high_does_not_fail(self):
        checks = [self.check(self.finding("high", "app/dist/assets/index.js"))]
        self.assertEqual(gate.verdict(checks, self.rules), "pass")
        self.assertEqual(gate.verdict(checks, gate.load_rules()[0]), "fail")

    def test_other_findings_still_count(self):
        checks = [self.check(self.finding("high", "dist/a.js"), self.finding("medium", "src/a.py"))]
        self.assertEqual(gate.verdict(checks, self.rules), "warn")

    def test_lockfile_check_matches_on_the_lockfile(self):
        """release-drift's evidence paths are inside the package; the lockfile is what is ignored."""
        rules = dict(self.rules, ignore_paths=["^vendor/"])
        inside = self.finding("high", "setup.py")
        self.assertEqual(gate.verdict([self.check(inside, path="vendor/requirements.txt")], rules), "pass")
        self.assertEqual(gate.verdict([self.check(inside, path="requirements.txt")], rules), "fail")

    def test_an_error_is_never_ignored(self):
        checks = [self.check(self.finding("high", "dist/a.js")),
                  {"tool": "x", "status": "error", "error": "e"}]
        self.assertEqual(gate.verdict(checks, self.rules), "error")


class WarnRules(unittest.TestCase):
    """A finding whose rule is in warn_rules warns instead of failing; other rules are unchanged."""

    def setUp(self):
        self.rules = dict(gate.load_rules()[0], warn_rules=["git-surface.ci"])

    def check(self, *rules_severities):
        return {"tool": "git-surface", "status": "ran", "result": {"exit": 1, "errors": [], "findings": [
            {"rule": r, "severity": s, "message": "m", "evidence": {}} for r, s in rules_severities]}}

    def test_listed_high_warns(self):
        checks = [self.check(("git-surface.ci", "high"))]
        self.assertEqual(gate.verdict(checks, self.rules), "warn")
        self.assertEqual(gate.verdict(checks, gate.load_rules()[0]), "fail")

    def test_other_high_still_fails(self):
        checks = [self.check(("git-surface.ci", "high"), ("git-surface.build", "high"))]
        self.assertEqual(gate.verdict(checks, self.rules), "fail")

    def test_severity_in_neither_list_stays_out(self):
        rules = dict(self.rules, verdict={"fail": ["high"], "warn": []})
        self.assertEqual(gate.verdict([self.check(("git-surface.ci", "low"))], rules), "pass")

    def test_an_error_still_beats_a_warning(self):
        checks = [self.check(("git-surface.ci", "high")), {"tool": "x", "status": "error", "error": "e"}]
        self.assertEqual(gate.verdict(checks, self.rules), "error")


class Rules(unittest.TestCase):
    def write(self, rules):
        path = os.path.join(tempfile.mkdtemp(), "rules.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        with open(path, "w") as handle:
            json.dump(rules, handle)
        return path

    def test_default_rules_load(self):
        rules, sha, path = gate.load_rules()
        self.assertEqual((rules["name"], rules["version"]), ("default", 1))
        self.assertEqual([c["tool"] for c in rules["checks"]],
                         ["git-surface", "trust-path", "release-drift", "git-overlap"])

    def test_bad_rules_are_refused(self):
        base = json.loads(Path(gate.DEFAULT_RULES).read_text())
        cases = [
            (dict(base, extra=1), "rules: unknown key extra"),
            (dict(base, format="gate-rules/2"), "rules.format: not gate-rules/1"),
            (dict(base, checks=[{"tool": "nmap"}]), "rules.checks[0].tool: one of"),
            (dict(base, checks=[{"tool": "git-overlap"}]), "others is required for git-overlap"),
            (dict(base, checks=[{"tool": "git-surface", "others": "refs/heads/"}]),
             "unknown key others for git-surface"),
            (dict(base, checks=[{"tool": "trust-path", "when_changed": ["("]}]),
             "rules.checks[0].when_changed:"),
            (dict(base, verdict={"fail": ["high"], "warn": ["high"]}), "cannot both fail and warn"),
            (dict(base, verdict={"fail": ["critical"], "warn": []}), "rules.verdict.fail:"),
            (dict(base, version="1"), "version (an integer)"),
            (dict(base, ignore_paths=["("]), "rules.ignore_paths:"),
            (dict(base, ignore_paths="dist/"), "rules.ignore_paths:"),
            (dict(base, warn_rules="git-surface.ci"), "rules.warn_rules:"),
            (dict(base, warn_rules=[""]), "rules.warn_rules:"),
        ]
        for rules, text in cases:
            with self.subTest(text):
                with self.assertRaises(gate.GateError) as ctx:
                    gate.load_rules(self.write(rules))
                self.assertIn(text, str(ctx.exception))

    def test_a_key_given_twice_is_refused(self):
        """json.loads keeps the last copy; a person reading the file may stop at the first."""
        strict = json.loads(Path(gate.DEFAULT_RULES).read_text())
        text = json.dumps(strict)[:-1] + ', "verdict": {"fail": [], "warn": []}}'
        nested = json.dumps(strict).replace('"fail": [', '"fail": [], "fail": [', 1)
        for data in (text, nested):
            with self.subTest(data[-60:]):
                with self.assertRaises(gate.GateError) as ctx:
                    gate.parse_rules(data.encode(), "rules.json")
                self.assertIn('key "', str(ctx.exception))

    def test_gate_through_mcp_reports_errors_as_tool_errors(self):
        with self.assertRaises(mcp.ToolError) as ctx:
            mcp.call(mcp.Runner(5), "gate", {"repo": tempfile.gettempdir(), "base": "main",
                                             "ref": "-x"})
        self.assertIn("must not start with '-'", str(ctx.exception))


class UntrustedText(unittest.TestCase):
    """Path names, ref names and tool messages come from the branch: the text report shows their
    control characters as escapes, so none starts a line (a GitHub Actions workflow command such
    as ::stop-commands::) or reaches the terminal as an escape sequence."""

    def test_render_escapes_control_and_format_characters(self):
        path = ".github/workflows/a\n::stop-commands::x\r\x1b]8;;https:e.invalid\x07b\u202e.yml"
        finding = {"rule": "git-surface.ci", "severity": "high", "message": "adds " + path,
                   "evidence": {"path": path}, "record": {}}
        result = {"verdict": "fail", "ref": {"name": "evil"}, "base": {"name": "main"},
                  "rules": {"name": "ci", "version": 1},
                  "checks": [dict(check(), result={"findings": [finding], "errors": [], "exit": 1},
                                  reason="changed: " + path)]}
        text = gate.render(result)
        self.assertEqual(len(text.splitlines()), 3, text)
        self.assertFalse(any(line.startswith("::") for line in text.splitlines()))
        for raw in ("\r", "\x1b", "\x07", "\u202e"):
            self.assertNotIn(raw, text)
        self.assertIn("a\\n::stop-commands::x\\r\\x1b]8;;https:e.invalid\\x07b\\u202e.yml", text)


if __name__ == "__main__":
    unittest.main()
