# SPDX-License-Identifier: Apache-2.0
"""suite-gate gate: one verdict for a branch, from fixed rules over the audit tools.

The rules file says which audit tool runs when, and which severities fail or warn. The verdict
follows a fixed precedence (fail, then error, then warn, then pass); no model takes part. Each
tool's audit result is kept in the gate result, so every finding keeps its evidence; trust-path's
leaves out the paths already at the merge base.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import unicodedata

from .mcp import Runner, ToolError, _text, printable

FORMAT = "gate-result/1"
RULES_FORMAT = "gate-rules/1"
RULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules")
DEFAULT_RULES = os.path.join(RULES_DIR, "default.json")
# Built-in rules by name: default (local branches) and ci (a CI checkout, branches under origin/).
BUILTIN = {"default": DEFAULT_RULES, "ci": os.path.join(RULES_DIR, "ci.json")}
SEVERITIES = ("high", "medium", "low")
# The keys each check may have, besides "tool"; a key in brackets is required.
CHECK_KEYS = {"git-surface": {}, "trust-path": {"when_changed": False},
              "release-drift": {"for_each_changed": True}, "git-overlap": {"others": True}}
# Lockfiles release-drift does not read. A change to one is named in the skip reason.
UNREAD_LOCKFILES = ("yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb", "Cargo.lock", "go.sum",
                    "Gemfile.lock", "composer.lock", "Pipfile.lock", "pdm.lock")
EXIT = {"pass": 0, "warn": 0, "fail": 1, "error": 2}


class GateError(Exception):
    """The gate cannot run at all: bad rules, or BASE or REF is not a commit."""


# --- rules ------------------------------------------------------------------------------------

def _patterns(value, where):
    if not isinstance(value, list) or not value or not all(isinstance(p, str) for p in value):
        raise GateError("%s: a non-empty list of regular expressions" % where)
    try:
        return [re.compile(p) for p in value]
    except re.error as exc:
        raise GateError("%s: %s" % (where, exc))


def load_rules(path=None):
    """Read and check a rules file; return (rules, its sha256, the path read)."""
    path = BUILTIN.get(path, path) if path else DEFAULT_RULES
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise GateError("cannot read rules %s: %s" % (path, exc))
    return parse_rules(data, path) + (path,)


def _object(pairs):
    """A JSON object; a key given twice is refused, as a reader of the file may see the first."""
    keys = [k for k, _ in pairs]
    for key in keys:
        if keys.count(key) > 1:
            raise ValueError("key %s given twice" % json.dumps(key))
    return dict(pairs)


def parse_rules(data, path):
    """Check the bytes of a rules file, named PATH in errors; return (rules, their sha256)."""
    try:
        rules = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, RecursionError) as exc:
        raise GateError("cannot read rules %s: %s" % (path, exc))
    if not isinstance(rules, dict):
        raise GateError("rules: not an object")
    extra = sorted(set(rules) - {"format", "name", "version", "checks", "verdict", "ignore_paths",
                                   "warn_rules"})
    if extra:
        raise GateError("rules: unknown key %s" % extra[0])
    if rules.get("format") != RULES_FORMAT:
        raise GateError("rules.format: not %s" % RULES_FORMAT)
    if not isinstance(rules.get("name"), str) or type(rules.get("version")) is not int:
        raise GateError("rules: name (a string) and version (an integer) are required")
    checks = rules.get("checks")
    if not isinstance(checks, list) or not checks:
        raise GateError("rules.checks: a non-empty list")
    for i, check in enumerate(checks):
        where = "rules.checks[%d]" % i
        if not isinstance(check, dict) or check.get("tool") not in CHECK_KEYS:
            raise GateError("%s.tool: one of %s" % (where, ", ".join(sorted(CHECK_KEYS))))
        allowed = CHECK_KEYS[check["tool"]]
        for key in sorted(set(check) - {"tool"} - set(allowed)):
            raise GateError("%s: unknown key %s for %s" % (where, key, check["tool"]))
        for key, required in allowed.items():
            if required and key not in check:
                raise GateError("%s: %s is required for %s" % (where, key, check["tool"]))
        for key in ("when_changed", "for_each_changed"):
            if key in check:
                _patterns(check[key], "%s.%s" % (where, key))
        if "others" in check and (not isinstance(check["others"], str)
                                  or not check["others"].startswith("refs/")):
            raise GateError("%s.others: a ref prefix such as refs/heads/" % where)
    if "ignore_paths" in rules:
        _patterns(rules["ignore_paths"], "rules.ignore_paths")
    if "warn_rules" in rules and (not isinstance(rules["warn_rules"], list) or not all(
            isinstance(r, str) and r for r in rules["warn_rules"])):
        raise GateError("rules.warn_rules: a list of rule ids such as git-surface.ci")
    verdict = rules.get("verdict")
    if not isinstance(verdict, dict) or set(verdict) != {"fail", "warn"}:
        raise GateError("rules.verdict: an object with fail and warn")
    for key in ("fail", "warn"):
        if not isinstance(verdict[key], list) or not set(verdict[key]) <= set(SEVERITIES):
            raise GateError("rules.verdict.%s: a list of %s" % (key, ", ".join(SEVERITIES)))
    if set(verdict["fail"]) & set(verdict["warn"]):
        raise GateError("rules.verdict: a severity cannot both fail and warn")
    return rules, hashlib.sha256(data).hexdigest()


# --- git --------------------------------------------------------------------------------------

def _run_git(repo, *args):
    """One git run. It may not use any transport: fetching a missing object of a partial clone
    runs commands that the repository's config names, such as remote.NAME.uploadpack. A missing
    object is an error here, so that no caller takes it for a path or commit that is not there."""
    proc = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,
                          env=dict(os.environ, LC_ALL="C", GIT_ALLOW_PROTOCOL="none"))
    if proc.returncode != 0 and (b"promisor remote" in proc.stderr or (
            b"transport '" in proc.stderr and b"not allowed" in proc.stderr)):
        raise GateError('the repository is a partial clone and an object is missing; run '
                        '"git fetch --refetch --no-filter" in it first')
    return proc


def _git(repo, *args):
    proc = _run_git(repo, *args)
    if proc.returncode != 0:
        raise GateError("git %s: %s" % (args[0], proc.stderr.decode("utf-8", "replace").strip()))
    return proc.stdout


def _commit(repo, ref):
    proc = _run_git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}")
    if proc.returncode != 0:
        raise GateError("not a commit: %s" % ref)
    return proc.stdout.decode().strip()


def changed(repo, base_commit, ref_commit):
    """(merge base, paths REF changes since it), paths sorted."""
    mb = _git(repo, "merge-base", base_commit, ref_commit).decode().strip()
    out = _git(repo, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", mb, ref_commit)
    return mb, sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0") if p)


def _blob(repo, commit, path):
    """The bytes of PATH at COMMIT, or None if it is not there."""
    proc = _run_git(repo, "show", "%s:%s" % (commit, path))
    return proc.stdout if proc.returncode == 0 else None


def _inside(repo, path):
    """PATH relative to the top of REPO's working tree, with forward slashes, or None if it is
    outside. Symbolic links below the top are not followed: a branch can change them."""
    proc = _run_git(repo, "rev-parse", "--show-toplevel")
    top = os.fsdecode(proc.stdout).rstrip("\r\n")
    if proc.returncode != 0 or not top:
        return None
    top, path = os.path.realpath(top), os.path.abspath(path)
    parts, head = [], path
    found = None
    while True:
        if os.path.realpath(head) == top and parts:
            found = "/".join(reversed(parts))   # keep going: the outermost match wins
        head, tail = os.path.split(head)
        if not tail:
            return found
        parts.append(tail)


def _fold(path):
    """PATH as a case- and normalization-insensitive file system (macOS, Windows) compares it."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", path).casefold())


def _ref_has(ctx, path):
    """True if REF has PATH, or a symbolic link or submodule above it, under a name the file
    system may open as PATH: a checkout of REF could have put the file there."""
    names = _git(ctx["repo"], "ls-tree", "-r", "-z", "--name-only", "--full-tree",
                 ctx["ref_commit"]).decode("utf-8", "surrogateescape").split("\0")
    want = _fold(path)
    return any(want == n or want.startswith(n + "/") for n in (_fold(n) for n in names if n))


def branch_rules(ctx, path, builtin="default"):
    """The rules to judge REF by: (rules, sha256, note).

    A rules file REF could have changed is never read from the working tree. One that BASE has is
    read at BASE; one that only REF has is replaced by the BUILTIN rules. A file outside the
    repository, or in neither commit, is the caller's own and is read as it is. NOTE is None, or
    says which file was not used as REF has it: {"path", "used", "message"}.
    """
    if not path or path in BUILTIN:
        return load_rules(path or builtin)[:2] + (None,)
    rel = _inside(ctx["repo"], path)
    if rel is None:
        return load_rules(path)[:2] + (None,)
    at_base = _blob(ctx["repo"], ctx["base_commit"], rel)
    if at_base is not None:
        rules, sha256 = parse_rules(at_base, "%s at %s" % (rel, ctx["base"]))
        note = None
        if rel in ctx["paths"]:
            note = {"path": rel, "used": "base", "message": "%s changes the gate's rules file %s; "
                    "the version at %s was used" % (ctx["ref"], rel, ctx["base"])}
        return rules, sha256, note
    # In REF under this name or one the file system opens as it, below a link or submodule REF
    # has, or reached through a symbolic link to a file REF has.
    real = _inside(ctx["repo"], os.path.realpath(path))
    if not any(r and _ref_has(ctx, r) for r in (rel, real)):
        return load_rules(path)[:2] + (None,)
    return load_rules(builtin)[:2] + ({
        "path": rel, "used": "built-in", "message": "the gate's rules file %s is not at %s; the "
        "built-in rules %s were used" % (rel, ctx["base"], builtin)},)


# --- checks -----------------------------------------------------------------------------------

def _entry(tool, reason, result=None, error=None, path=None):
    entry = {"tool": tool, "status": "error" if error else ("ran" if result else "skipped"),
             "reason": reason}
    if path is not None:
        entry["path"] = path
    if result is not None:
        entry["result"] = result
    if error is not None:
        entry["error"] = error
    return entry


def _run(runner, tool, reason, call, path=None):
    """One check that runs a tool: its result, or its error."""
    try:
        return _entry(tool, reason, result=call(), path=path)
    except ToolError as exc:
        return _entry(tool, reason, error=str(exc), path=path)


def _surface(runner, ctx, check):
    exe = lambda: runner.exe("git-surface", "git-surface")
    return [_run(runner, "git-surface", "always runs", lambda: runner.audit(
        "git-surface", [exe(), "--audit-json", "--", ctx["base"]],
        (ctx["ref"] + "\n").encode(), cwd=ctx["repo"]))]


def _trust(runner, ctx, check):
    patterns = [re.compile(p) for p in check.get("when_changed", [])]
    hits = [p for p in ctx["paths"] if any(r.search(p) for r in patterns)]
    if patterns and not hits:
        return [_entry("trust-path", "no changed path matches %s" % ", ".join(
            check["when_changed"]))]
    reason = "changed: %s" % ", ".join(hits) if patterns else "always runs"
    forge = ["--forge", ctx["forge"]] if ctx.get("forge", "github") != "github" else []

    def at(commit):
        return runner.audit("trust-path", [runner.exe("trust-path", "trust-path"), "--audit-json",
                                           "--ref", commit] + forge + ["--", ctx["repo"]])
    try:
        result = at(ctx["ref_commit"])
    except ToolError as exc:
        return [_entry("trust-path", reason, error=str(exc))]
    try:
        known = set(_key(f) for f in at(ctx["merge_base"])["findings"])
    except ToolError as exc:
        return [_entry("trust-path", reason + "; merge base not read (%s), so every path at REF "
                       "is reported" % exc, result=result)]
    return [_entry("trust-path", reason, result=new_paths(result, known))]


def _key(finding):
    """A trust-path finding's record, which names no commit, as a comparable value."""
    return json.dumps(finding.get("record"), sort_keys=True)


def new_paths(result, known):
    """RESULT without the findings whose record is in KNOWN (the merge base's), with its exit
    status following what is left: 0 when no finding is left, unless the tool errored."""
    findings = [f for f in result["findings"] if _key(f) not in known]
    if len(findings) == len(result["findings"]):
        return result
    exit_ = result["exit"] if result["exit"] == 2 else (1 if findings else 0)
    return dict(result, findings=findings, exit=exit_)


def _drift(runner, ctx, check):
    patterns = [re.compile(p) for p in check["for_each_changed"]]
    hits = [p for p in ctx["paths"] if any(r.search(p) for r in patterns)]
    unread = [p for p in ctx["paths"] if p not in hits
              and p.rsplit("/", 1)[-1] in UNREAD_LOCKFILES]
    out = [_entry("release-drift", "changed: %s; release-drift does not read this format"
                  % ", ".join(unread))] if unread else []
    if not hits and not unread:
        return [_entry("release-drift", "no changed lockfile")]
    for path in hits:
        old, new = _blob(ctx["repo"], ctx["merge_base"], path), _blob(ctx["repo"], ctx["ref_commit"], path)
        if old is None or new is None:
            out.append(_entry("release-drift", "%s %s; nothing to compare" % (
                path, "added" if old is None else "deleted"), path=path))
            continue
        out.append(_run(runner, "release-drift", "changed: %s" % path, lambda o=old, n=new, p=path:
                        _lockfile(runner, ctx, p, o, n), path=path))
    return out


def _lockfile(runner, ctx, path, old, new):
    """release-drift lockfile on the two versions of PATH, written to temporary files."""
    name = os.path.basename(path)
    with tempfile.TemporaryDirectory(prefix="suite-gate-") as tmp:
        files = []
        for side, data in (("base", old), ("ref", new)):
            os.makedirs(os.path.join(tmp, side))
            files.append(os.path.join(tmp, side, name))
            with open(files[-1], "wb") as handle:
                handle.write(data)
        argv = [runner.exe("release-drift", "release-drift"), "lockfile", "--audit-json"] + files
        if ctx.get("lockfile_cache"):
            argv += ["--cache", ctx["lockfile_cache"], "--no-provenance"]
        return runner.audit("release-drift", argv)


def _overlap(runner, ctx, check):
    # A branch whose tip REF already contains (its own pushed copy, for one) has nothing to collide.
    names = _git(ctx["repo"], "for-each-ref", "--format=%(refname:short)",
                 "--no-merged=" + ctx["ref_commit"], check["others"])
    skip = {ctx["ref"], ctx["base"]} | set(ctx.get("exclude", ()))
    others = [n for n in names.decode("utf-8", "surrogateescape").splitlines()
              if n and n not in skip and not n.endswith("/HEAD") and n != "origin"]
    if not others:
        return [_entry("git-overlap", "no other branch under %s" % check["others"])]
    reason = "against %d other branch(es) under %s" % (len(others), check["others"])

    def call():
        footprint = runner.exe("git-overlap", "git-footprint")
        code, out, err = runner.run([footprint, "--", ctx["base"]],
                                    ("\n".join([ctx["ref"]] + others) + "\n").encode(),
                                    cwd=ctx["repo"])
        if code != 0:
            raise ToolError("git footprint failed (exit %d): %s"
                            % (code, err.decode("utf-8", "replace").strip()))
        return runner.audit("git-overlap", [runner.exe("git-overlap", "git-overlap"),
                                            "--audit-json", "--with", ctx["ref"]], out,
                            cwd=ctx["repo"])
    return [_run(runner, "git-overlap", reason, call)]


HANDLERS = {"git-surface": _surface, "trust-path": _trust, "release-drift": _drift,
            "git-overlap": _overlap}


# --- verdict ----------------------------------------------------------------------------------

def finding_path(check, finding):
    """The repository path a finding is about: a lockfile check's lockfile (release-drift's own
    paths are inside the downloaded package), else the finding's evidence path, else None."""
    return check.get("path") or finding.get("evidence", {}).get("path")


def is_ignored(check, finding, rules):
    """True when the finding's path matches one of the rules' ignore_paths."""
    patterns = rules.get("ignore_paths")
    if not patterns:
        return False
    path = finding_path(check, finding)
    return path is not None and any(re.search(p, path) for p in patterns)


def counted(checks, rules):
    """(check, finding) for every finding that counts toward the verdict."""
    return [(c, f) for c in checks if "result" in c for f in c["result"]["findings"]
            if not is_ignored(c, f, rules)]


def level(finding, rules):
    """fail or warn for a finding by its severity, or None if its severity is in neither list.
    A finding whose rule is in the rules' warn_rules warns instead of failing."""
    if finding["severity"] in rules["verdict"]["fail"]:
        return "warn" if finding.get("rule") in rules.get("warn_rules", ()) else "fail"
    if finding["severity"] in rules["verdict"]["warn"]:
        return "warn"
    return None


def verdict(checks, rules, rules_note=None):
    """fail if a counted finding's level is fail; else error if a check or tool errored; else
    warn if a counted finding's level is warn or REF's rules file was not used; else pass. A
    finding whose path matches the rules' ignore_paths is not counted."""
    levels = [level(f, rules) for _, f in counted(checks, rules)]
    errored = any(c["status"] == "error" or c.get("result", {}).get("exit") == 2 for c in checks)
    if "fail" in levels:
        return "fail"
    if errored:
        return "error"
    if "warn" in levels or rules_note:
        return "warn"
    return "pass"


# Whose workflow rules trust-path applies; github needs no option, so older trust-path still runs.
FORGES = ("github", "gitea", "forgejo")


def gate(repo, base, ref, rules_path=None, runner=None, lockfile_cache=None, exclude=(),
         forge="github"):
    """Run the gate; return the gate result object. Raises GateError if it cannot start."""
    return run(repo, base, ref, rules_path, runner, lockfile_cache, exclude, forge)[0]


def run(repo, base, ref, rules_path=None, runner=None, lockfile_cache=None, exclude=(),
        forge="github", builtin="default"):
    """gate(), returning (the gate result object, the rules it used). BUILTIN names the rules to
    use when the rules file is only in REF."""
    if forge not in FORGES:
        raise GateError("unknown forge %s (one of %s)" % (forge, ", ".join(FORGES)))
    runner = runner or Runner()
    _text({"base": base}, "base")
    _text({"ref": ref}, "ref")
    if not os.path.isdir(repo):
        raise GateError("not a directory: %s" % repo)
    base_commit, ref_commit = _commit(repo, base), _commit(repo, ref)
    merge_base, paths = changed(repo, base_commit, ref_commit)
    ctx = {"repo": repo, "base": base, "ref": ref, "ref_commit": ref_commit,
           "merge_base": merge_base, "paths": paths, "lockfile_cache": lockfile_cache,
           "exclude": exclude, "forge": forge, "base_commit": base_commit}
    rules, sha256, note = branch_rules(ctx, rules_path, builtin)
    checks = []
    for check in rules["checks"]:
        checks.extend(HANDLERS[check["tool"]](runner, ctx, check))
    result = {
        "format": FORMAT,
        "rules": {"name": rules["name"], "version": rules["version"], "sha256": sha256},
        "base": {"name": base, "commit": base_commit},
        "ref": {"name": ref, "commit": ref_commit},
        "merge_base": merge_base,
        "changed": paths,
        "checks": checks,
        "ignored": [{"tool": c["tool"], "rule": f["rule"], "severity": f["severity"],
                     "path": finding_path(c, f)}
                    for c in checks if "result" in c for f in c["result"]["findings"]
                    if f["severity"] != "info" and is_ignored(c, f, rules)],
    }
    if note:
        result["rules_file"] = note
    result["verdict"] = verdict(checks, rules, note)
    result["exit"] = EXIT[result["verdict"]]
    return result, rules


def render(result):
    """The gate result as text: the verdict, one line per check, then each finding above info."""
    lines = ["%s: %s into %s (rules %s %d)" % (result["verdict"].upper(), result["ref"]["name"],
                                                result["base"]["name"], result["rules"]["name"],
                                                result["rules"]["version"])]
    findings = []
    # Findings whose path the rules ignore: kept in the result, left out of the counts here.
    ignored = {(i["tool"], i["rule"], i["path"]) for i in result.get("ignored", [])}
    for c in result["checks"]:
        what = c["tool"]
        if c["status"] == "ran":
            found = [f for f in c["result"]["findings"] if f["severity"] != "info"
                     and (c["tool"], f["rule"], finding_path(c, f)) not in ignored]
            counts = {}
            for f in found:
                counts[f["severity"]] = counts.get(f["severity"], 0) + 1
            summary = ", ".join("%d %s" % (counts[s], s) for s in SEVERITIES if s in counts)
            if c["result"]["errors"]:
                summary = "; ".join(e["message"] for e in c["result"]["errors"])
            lines.append("  %-14s ran      %s (%s)" % (what, summary or "nothing found", c["reason"]))
            findings.extend(found)
        elif c["status"] == "skipped":
            lines.append("  %-14s skipped  %s" % (what, c["reason"]))
        else:
            lines.append("  %-14s error    %s" % (what, c["error"]))
    if result.get("ignored"):
        lines.append("  %-14s %d finding(s) whose path matches the rules' ignore_paths"
                     % ("ignored", len(result["ignored"])))
    if result.get("rules_file"):
        lines.append("  %-14s warn     %s" % ("rules", result["rules_file"]["message"]))
    order = {s: i for i, s in enumerate(SEVERITIES)}
    for f in sorted(findings, key=lambda f: order[f["severity"]]):
        where = f["evidence"].get("path", "")
        if "line" in f["evidence"]:
            where += ":%d" % f["evidence"]["line"]
        lines.append("%-6s %s  %s%s" % (f["severity"], f["rule"], f["message"],
                                        "  [%s]" % where if where else ""))
    return "\n".join(printable(line) for line in lines) + "\n"
