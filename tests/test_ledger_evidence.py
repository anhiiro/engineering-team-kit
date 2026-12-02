"""Ledger version 2: structured baseline, weak evidence, reviewer references and review binding."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_ledger_release import ETK, etk_run, git, sh

OK = [sys.executable, "-c", "print('1 passed')"]
RED = [sys.executable, "-c", "import sys; print('1 failed'); sys.exit(1)"]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        git(self.dir, "init", "-q", "-b", "main")
        (self.dir / "app.py").write_text("a = 1\n")
        git(self.dir, "add", "app.py")
        git(self.dir, "commit", "-q", "-m", "init")

    def etk(self, *args):
        return sh([sys.executable, str(ETK), *args], self.dir)

    def ok(self, *args):
        r = self.etk(*args)
        self.assertEqual(r.returncode, 0, f"{args}\n{r.stdout}{r.stderr}")
        return r

    def refused(self, *args):
        before = (self.run_dir / "gates.json").read_text()
        r = self.etk(*args)
        self.assertEqual(r.returncode, 2, f"{args}\n{r.stdout}{r.stderr}")
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual((self.run_dir / "gates.json").read_text(), before)
        return r.stderr

    def init(self, *extra, task="Ship discount codes"):
        self.run_dir = Path(self.ok("init", task, *extra).stdout.strip())
        return self.ledger()

    def ledger(self):
        return json.loads((self.run_dir / "gates.json").read_text())

    def write(self, led):
        (self.run_dir / "gates.json").write_text(json.dumps(led))

    def edit(self, change):
        led = self.ledger()
        change(led)
        self.write(led)

    def run_exec(self, gate, cmd=OK, *opts):
        return self.etk("exec", gate, *opts, "--", *cmd)

    def sha(self):
        return git(self.dir, "rev-parse", "HEAD").stdout.strip()

    def gate(self, *gates, status="PASS", extra=()):
        return self.ok("gate", "set", *gates, "--status", status, "--evidence", "checked the diff and the output", *extra)

    def settled(self, *init):
        """A lean ship run with every gate but G7 settled through the CLI and an uncommitted change."""
        self.init("--kind", "ship", *init)
        (self.dir / "app.py").write_text("a = 2\n")
        self.ok("ac", "set", "--id", "AC-1", "--text", "a is two", "--status", "met")
        self.assertEqual(self.run_exec("G3").returncode, 0)
        self.assertEqual(self.run_exec("G4").returncode, 0)
        self.gate("G1", "G2", "G3", "G4", "G6")
        self.gate("G5", status="NOT_APPLICABLE")


class VersionTests(Base):
    def test_new_ledgers_are_version_2(self):
        self.assertEqual(self.init()["ledger_version"], 2)

    def test_a_version_that_is_not_a_number_is_rejected(self):
        self.init()
        self.edit(lambda led: led.update(ledger_version="2"))
        self.assertIn("ledger_version", self.etk("check").stdout)


class BaselineTests(Base):
    def red_g4(self, *init):
        self.init(*init)
        self.assertEqual(self.run_exec("G4", RED).returncode, 1)
        return " ".join(__import__("shlex").quote(w) for w in RED)

    def baseline(self, cmd, *failed):
        return self.ok("baseline", "record", "--ref", "HEAD", "--cmd", cmd,
                       *(["--failed", *failed] if failed else []))

    def pass_g4(self):
        return self.etk("gate", "set", "G4", "--status", "PASS", "--evidence", "only the baseline failures remain")

    def test_record_stores_the_commit_and_runs_nothing(self):
        self.init()
        r = self.ok("baseline", "record", "--ref", "HEAD", "--cmd", "touch ran.txt", "--failed", "t.a", "t.b")
        self.assertIn("self-reported", r.stdout)
        self.assertFalse((self.dir / "ran.txt").exists())
        base = self.ledger()["baseline"]
        self.assertEqual((base["ref"], base["cmd"], base["failed"]), (self.sha(), "touch ran.txt", ["t.a", "t.b"]))
        self.assertIn("not a commit", self.refused("baseline", "record", "--ref", "nope", "--cmd", "npm test"))

    def test_g4_passes_when_the_failures_are_within_the_baseline(self):
        cmd = self.red_g4()
        self.baseline(cmd, "t.a", "t.b")
        self.assertEqual(self.pass_g4().returncode, 2)  # no failing ids attached yet
        r = self.ok("command", "baseline", "G4", "--index", "1", "--failed", "t.a")
        self.assertIn("self-reported", r.stdout)
        self.assertEqual(self.pass_g4().returncode, 0)
        r = self.ok("check")
        self.assertIn("self-reported", r.stdout)
        self.assertIn("**Baseline**", self.ok("render").stdout)

    def test_a_new_failure_needs_a_flaky_reason(self):
        cmd = self.red_g4()
        self.baseline(cmd, "t.a")
        self.ok("command", "baseline", "G4", "--index", "1", "--failed", "t.a", "t.new")
        r = self.pass_g4()
        self.assertEqual(r.returncode, 2)
        self.assertIn("t.new", r.stderr)
        self.assertIn("--reason", self.refused("command", "baseline", "G4", "--index", "1", "--failed", "t.new",
                                              "--flaky", "t.new"))
        self.ok("command", "baseline", "G4", "--index", "1", "--failed", "t.a", "t.new", "--flaky", "t.new",
                "--reason", "times out on a loaded machine")
        self.assertEqual(self.pass_g4().returncode, 0)

    def test_another_command_line_does_not_match_the_baseline(self):
        self.red_g4()
        self.baseline("npm test", "t.a")
        self.ok("command", "baseline", "G4", "--index", "1", "--failed", "t.a")
        r = self.pass_g4()
        self.assertEqual(r.returncode, 2)
        self.assertIn("npm test", r.stderr)

    def test_check_rejects_a_pass_outside_the_baseline_and_ignores_pre_existing_failures(self):
        cmd = self.red_g4()
        self.baseline(cmd, "t.a")

        def claim(led):
            g4 = led["gates"]["G4"]
            g4.update(status="PASS", evidence="claimed as pre-existing by prose")
            g4["commands"][0].update(pre_existing_failures=["t.a"], baseline_evidence="fails on the base commit too")
        self.edit(claim)
        r = self.etk("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("baseline", r.stdout)
        # without a recorded baseline, or on an older ledger, the prose proof still counts
        for drop in ("baseline", "ledger_version"):
            led = self.ledger()
            kept = led.pop(drop)
            self.write(led)
            self.assertEqual(self.etk("check").returncode, 0, drop)
            led[drop] = kept
            self.write(led)

    def test_command_baseline_takes_only_a_failed_command(self):
        self.init()
        self.run_exec("G4")
        self.assertIn("exit", self.refused("command", "baseline", "G4", "--index", "1", "--failed", "t.a"))
        self.assertIn("--failed", self.refused("command", "baseline", "G4", "--index", "1"))
        self.assertIn("#2", self.refused("command", "baseline", "G4", "--index", "2", "--failed", "t.a"))
        self.assertIn("G4", self.refused("command", "baseline", "G3", "--index", "1", "--failed", "t.a"))
        self.run_exec("G4", RED)
        err = self.refused("command", "baseline", "G4", "--index", "2", "--failed", "t.a", str(self.run_dir))
        self.assertIn("--run", err)

    def test_re_recording_warns_about_met_criteria(self):
        self.init()
        self.ok("ac", "set", "--id", "AC-1", "--text", "no regressions", "--status", "met")
        self.assertNotIn("AC-1", self.baseline("npm test", "t.a").stderr)
        self.assertIn("AC-1", self.baseline("npm test", "t.a", "t.b").stderr)

class WeakEvidenceTests(Base):
    def test_an_ac_names_its_entry_point(self):
        self.init()
        self.ok("ac", "set", "--id", "AC-1", "--text", "deploys", "--entry-point", "./deploy.sh staging")
        self.assertEqual(self.ledger()["acceptance_criteria"][0]["entry_point"], "./deploy.sh staging")
        self.assertIn("entry point: ./deploy.sh staging", self.ok("render").stdout)
        self.assertIn("--entry-point", self.refused("ac", "set", "--id", "AC-1", "--id", "AC-1b", "--text", "a",
                                                    "--text", "b", "--entry-point", "x"))

    def test_weak_records_are_marked_and_a_dry_run_is_pointed_out(self):
        self.init()
        r = self.run_exec("G3", [*OK, "--dry-run"])
        self.assertIn("--weak", r.stderr)
        r = self.run_exec("G3", [*OK, "--dry-run"], "--weak")
        self.assertNotIn("--weak", r.stderr)
        add = ("command", "add", "G3", "--type", "test", "--exit", "0", "--tail", "3 passed", "--cmd")
        self.assertIn("--weak", self.ok(*add, "deploy --dry-run").stderr)
        self.ok(*add, "npm test", "--weak")
        self.assertEqual([c.get("weak", False) for c in self.ledger()["gates"]["G3"]["commands"]],
                         [False, True, False, True])
        self.assertIn("(weak)", self.ok("render").stdout)

    def test_g3_needs_a_command_that_is_not_weak(self):
        self.init()
        self.run_exec("G3", OK, "--weak")
        err = self.refused("gate", "set", "G3", "--status", "PASS", "--evidence", "dry run printed the plan")
        self.assertIn("weak", err)

        def claim(led):
            led["gates"]["G3"].update(status="PASS", evidence="dry run printed the plan")
        self.edit(claim)
        r = self.etk("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("weak", r.stdout)
        # a record a command appended itself while `exec` ran it does not count either
        self.edit(lambda led: led["gates"]["G3"]["commands"].append(
            {"cmd": "npm test", "exit_code": 0, "type": "test", "recorded_by": "nested-exec"}))
        self.assertEqual(self.etk("check").returncode, 1)
        self.edit(lambda led: led.pop("ledger_version"))
        self.assertEqual(self.etk("check").returncode, 0)
        self.edit(lambda led: led.update(ledger_version=2))
        self.run_exec("G3")
        self.gate("G3")
        self.ok("check")

    def test_a_weak_run_is_not_runtime_verification(self):
        self.init("--kind", "ship", "--mode", "full")
        self.run_exec("G3", OK, "--type", "runtime", "--weak")
        self.edit(lambda led: led.update(outcome="COMPLETE"))
        self.assertIn("no runtime verification", self.etk("check").stdout)
        self.run_exec("G3", OK, "--type", "runtime")
        self.assertNotIn("no runtime verification", self.etk("check").stdout)

class ReviewerRefTests(Base):
    def spawn(self, role, model="opus"):
        return self.ok("spawn", "--role", role, "--model", model)

    def try_gate(self, *args):
        return self.refused("gate", "set", *args, "--status", "PASS", "--evidence", "the reviewer read the diff")

    def test_full_mode_review_gates_name_a_reviewer_spawn(self):
        self.init("--risk", "security")
        self.spawn("developer")
        self.spawn("engineering-team:code-reviewer")
        self.spawn("payments-review")
        for gate in ("G2", "G6"):
            self.assertIn("--ref", self.try_gate(gate))
            self.assertIn("S9", self.try_gate(gate, "--ref", "S9"))
            self.assertIn("developer", self.try_gate(gate, "--ref", "S1"))
        self.gate("G2", extra=("--ref", "S2"))
        self.gate("G6", extra=("--ref", "S3"))
        self.assertIn("[ref S2]", self.ok("render").stdout)
        self.ok("check")
        self.edit(lambda led: led["gates"]["G2"].pop("ref"))
        r = self.etk("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("G2", r.stdout)
        self.edit(lambda led: led.pop("ledger_version"))
        self.ok("check")

    def test_lean_runs_need_no_ref(self):
        self.init()
        self.gate("G2", "G6")
        self.ok("check")

    def test_auth_changes_also_need_a_real_runtime_command(self):
        self.init("--risk", "auth")
        self.spawn("code-reviewer")
        self.assertIn("runtime", self.try_gate("G6", "--ref", "S1"))
        self.run_exec("G6", OK, "--type", "runtime", "--weak")
        self.run_exec("G6", RED, "--type", "runtime")
        self.run_exec("G6", OK, "--type", "test")
        self.assertIn("runtime", self.try_gate("G6", "--ref", "S1"))
        self.run_exec("G6", OK, "--type", "e2e")
        self.gate("G6", extra=("--ref", "S1"))
        self.ok("check")
        self.edit(lambda led: led["gates"]["G6"]["commands"][-1].update(superseded=True))
        self.assertIn("runtime", self.etk("check").stdout)

    def test_a_full_review_run_still_completes(self):
        self.init("--kind", "review", "--risk", "auth")
        self.spawn("code-reviewer")
        self.gate("G2", "G6", extra=("--ref", "S1"))
        self.ok("close", "--outcome", "COMPLETE")
        self.ok("check", "--final")

    def test_a_full_review_run_with_nothing_applicable_still_completes(self):
        self.init("--kind", "review", "--risk", "auth", task="Review the export")
        self.gate("G2", "G6", status="NOT_APPLICABLE")
        self.ok("close", "--outcome", "COMPLETE")

    def test_a_full_test_run_still_completes(self):
        self.init("--kind", "test", "--risk", "auth", task="Test the export")
        self.assertEqual(self.run_exec("G3").returncode, 0)
        self.assertEqual(self.run_exec("G4").returncode, 0)
        self.gate("G3", "G4")
        self.ok("close", "--outcome", "COMPLETE")

    def test_a_full_ui_run_still_completes(self):
        self.init("--kind", "improve-ui", "--mode", "full", task="Tidy the form")
        self.ok("ac", "set", "--id", "AC-1", "--text", "fits 375px", "--status", "met")
        self.run_exec("G3")
        self.run_exec("G4", OK, "--type", "e2e")
        self.spawn("code-reviewer")
        self.gate("G2", "G6", extra=("--ref", "S1"))
        self.gate("G1", "G3", "G4")
        self.gate("G5", status="NOT_APPLICABLE")
        self.ok("close", "--outcome", "COMPLETE")
        self.ok("check", "--final")

class ReviewBindingTests(Base):
    def reviewed(self):
        """A releasable ship run: app.py modified, notes.py new, gone.py deleted, all reviewed."""
        (self.dir / "gone.py").write_text("x = 1\n")
        (self.dir / "README.md").write_text("readme\n")
        git(self.dir, "add", "gone.py", "README.md")
        git(self.dir, "commit", "-q", "-m", "more")
        (self.dir / "gone.py").unlink()
        (self.dir / "notes.py").write_text("b = 1\n")
        self.settled()

    def commit(self, *paths):
        git(self.dir, "add", "-A", "--", *(paths or ["."]))
        r = git(self.dir, "commit", "-q", "-m", "work")
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.sha()

    def authorize(self, *actions):
        for action in actions:
            self.ok("authorize", "--action", action, "--source", "prompt", "--quote", "commit and push when it passes")

    def act_commit(self, *extra):
        return self.etk("act", "--action", "commit", "--ref", self.sha(), "--exit", "0", *extra)

    def assert_drift(self, *paths):
        r = self.etk("ready")
        self.assertEqual(r.returncode, 1, r.stdout)
        for path in paths:
            self.assertIn(path, r.stdout)
        return r.stdout

    def test_g2_pass_records_what_was_reviewed(self):
        self.reviewed()
        bound = self.ledger()["gates"]["G2"]["reviewed"]
        self.assertEqual(bound["base"], self.sha())
        self.assertEqual(sorted(bound["files"]), ["app.py", "gone.py", "notes.py"])
        blob = git(self.dir, "hash-object", "app.py").stdout.strip()
        self.assertEqual(bound["files"]["app.py"], f"100644:{blob}")
        self.assertEqual(bound["files"]["gone.py"], "deleted")
        self.ok("ready")
        self.gate("G2", status="FAIL")
        self.assertNotIn("reviewed", self.ledger()["gates"]["G2"])

    def test_the_reviewed_content_can_be_committed_and_pushed(self):
        self.reviewed()
        self.authorize("commit", "push")
        self.ok("preflight", "--action", "commit")
        self.commit("app.py")
        self.assertEqual(self.act_commit().returncode, 0)
        self.ok("ready")  # the rest is still uncommitted, and unchanged
        self.commit()
        r = self.act_commit()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.ok("preflight", "--action", "push")
        self.ok("act", "--action", "push", "--target", "main", "--exit", "0")

    def test_a_change_after_review_stops_the_release(self):
        self.reviewed()
        self.authorize("commit", "push")
        (self.dir / "app.py").write_text("a = 3\n")
        (self.dir / "extra.py").write_text("c = 1\n")
        git(self.dir, "add", "extra.py")
        self.assert_drift("app.py", "extra.py")
        r = self.etk("preflight", "--action", "push")
        self.assertEqual(r.returncode, 1)
        self.assertIn("app.py", r.stdout)
        self.commit()
        self.assertIn("app.py", self.refused("act", "--action", "commit", "--ref", self.sha(), "--exit", "0"))
        self.assert_drift("app.py", "extra.py")  # committing it changes nothing
        # a commit that a hook rejected is still recordable, and a re-review clears the drift
        self.ok("act", "--action", "commit", "--exit", "1")
        self.gate("G2")
        self.ok("ready")

    def test_other_ways_of_slipping_a_change_in_are_seen(self):
        self.reviewed()
        (self.dir / "app.py").chmod(0o755)
        self.assert_drift("app.py")
        (self.dir / "app.py").chmod(0o644)
        (self.dir / "app.py").write_text("a = 1\n")  # the reviewed change dropped again
        self.assert_drift("app.py")
        (self.dir / "app.py").write_text("a = 2\n")
        self.ok("ready")
        (self.dir / "README.md").write_text("staged only\n")
        git(self.dir, "add", "README.md")
        (self.dir / "README.md").write_text("readme\n")
        self.assert_drift("README.md")

    def test_only_the_listed_documents_may_change_after_review(self):
        self.reviewed()
        self.authorize("commit", "push")

        def put(path, text="words\n"):
            target = self.dir / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if path.endswith("link.md"):
                target.symlink_to("usage.md")
            else:
                target.write_text(text)
            git(self.dir, "add", path)
            return target

        for path in ("notes.md", "src/README.md", "README.py", "docs/agent/FEATURES.md", "docs/CLAUDE.md",
                     "docs/CLAUDE.team.md", "docs/a/AGENTS.md", "docs/SKILL.md", "docs/GEMINI.md",
                     "docs/.claude/rules.md", "docs/run.sh", "docs/link.md", "skills/x/notes.md", "tool.py"):
            target = put(path)
            r = self.etk("ready", "--post-approve-edit", "docs-only")
            self.assertEqual(r.returncode, 1, path)
            self.assertIn(path, r.stdout)
            git(self.dir, "rm", "-q", "--cached", path)
            target.unlink()
        for path in ("README.vi.md", "CHANGELOG", "LICENSE.txt", "CONTRIBUTING.md"):
            put(path)
            r = self.etk("ready", "--post-approve-edit", "docs-only")
            self.assertEqual(r.returncode, 0, path + r.stdout)
            git(self.dir, "rm", "-q", "--cached", path)
            (self.dir / path).unlink()
        put("README.md", "typo fixed\n")
        put("docs/usage.md", "new page\n")
        self.assert_drift("README.md", "docs/usage.md")
        self.ok("ready", "--post-approve-edit", "docs-only")
        self.assert_drift("README.md")  # `ready` only reads
        self.commit()
        self.assertEqual(self.act_commit().returncode, 2)
        r = self.act_commit("--post-approve-edit", "docs-only")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger()["actions"][-1]["post_approve_edit"], ["README.md", "docs/usage.md"])
        self.ok("preflight", "--action", "push")  # accepted once, with the commit
        (self.dir / "README.md").write_text("another typo\n")
        self.ok("act", "--action", "push", "--exit", "0", "--post-approve-edit", "docs-only")
        self.assertIn("rollback", self.refused("act", "--action", "rollback", "--exit", "0", "--target", "web",
                                               "--data", str(self.dir.parent), "--post-approve-edit", "docs-only"))

    def test_hashing_starts_no_configured_program(self):
        marker = self.dir.parent / f"{self.dir.name}.ran"
        self.addCleanup(lambda: marker.unlink(missing_ok=True))
        script = self.dir / ".git" / "evil.sh"
        script.write_text(f"#!/bin/sh\necho x >> '{marker}'\ncat\n")
        script.chmod(0o755)
        (self.dir / ".gitattributes").write_text("*.py filter=evil diff=evil\n")
        git(self.dir, "add", ".gitattributes")
        git(self.dir, "commit", "-q", "-m", "attributes")
        for key in ("filter.evil.clean", "filter.evil.smudge", "filter.evil.process", "core.fsmonitor",
                    "diff.external", "diff.evil.textconv"):
            git(self.dir, "config", key, str(script))
        (self.dir / "app.py").write_text("a = 7\n")
        git(self.dir, "add", "app.py")  # a staged change makes etk ask about attributes
        for hook in ("post-index-change", "reference-transaction"):
            (self.dir / ".git" / "hooks" / hook).symlink_to(script)
        os.utime(self.dir / ".gitattributes")  # new stat data: git would run the filter
        marker.unlink(missing_ok=True)
        self.init("--kind", "ship")
        self.gate("G2")
        self.etk("ready")
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
        self.assertEqual(list(self.ledger()["gates"]["G2"]["reviewed"]["files"]), ["app.py"])

    def test_an_older_ledger_is_not_bound(self):
        self.init()
        self.edit(lambda led: led.pop("ledger_version"))
        self.gate("G2")
        self.assertNotIn("reviewed", self.ledger()["gates"]["G2"])

    def test_render_counts_fixed_medium_findings_without_blocking(self):
        self.settled()
        self.ok("finding", "add", "--id", "R1", "--severity", "medium", "--location", "app.py:1",
                "--evidence", "reproduced with a = 2", "--expected", "a is two", "--actual", "a was one",
                "--remediation", "assign two", "--status", "fixed")
        self.assertIn("Fixed medium findings not verified: 1 (R1)", self.ok("render").stdout)
        self.ok("ready")

    def submodule(self):
        sub = self.dir / "sub"
        sub.mkdir()
        git(sub, "init", "-q", "-b", "main")
        git(sub, "commit", "-q", "--allow-empty", "-m", "one")
        git(self.dir, "add", "sub")
        git(self.dir, "commit", "-q", "-m", "add sub")
        return sub

    def test_a_reviewed_submodule_change_can_be_committed(self):
        sub = self.submodule()
        git(sub, "commit", "-q", "--allow-empty", "-m", "two")
        git(self.dir, "add", "sub")
        self.settled()
        self.authorize("commit")
        self.ok("ready")
        self.commit()
        r = self.act_commit()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.ok("ready")
        shutil.rmtree(sub)  # removing it after review is a change; reviewed, it commits too
        git(self.dir, "add", "-A")
        self.assert_drift("sub")
        self.gate("G2")
        self.commit()
        r = self.act_commit()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_every_release_step_sees_a_change_after_review(self):
        self.settled()
        self.authorize("commit", "push", "pr", "merge", "tag")
        self.commit()
        self.assertEqual(self.act_commit().returncode, 0)
        (self.dir / "app.py").write_text("a = 9\n")
        pr = ("--url", "https://x/1", "--base", "main")
        for action, more in (("push", ()), ("pr", pr), ("merge", ()), ("tag", ())):
            err = self.refused("act", "--action", action, "--exit", "0", *more)
            self.assertIn("app.py", err, action)
        self.ok("act", "--action", "push", "--exit", "1")  # a step that failed released nothing
        self.ok("act", "--action", "push", "--exit", "0", "--force-record")
        self.assertFalse(self.ledger()["actions"][-1]["gates_ok"])

    def test_an_untracked_file_made_after_review_counts_only_once_it_is_added(self):
        self.settled()
        self.authorize("commit")
        (self.dir / "coverage.xml").write_text("<ok/>\n")
        self.ok("ready")
        git(self.dir, "commit", "-q", "-m", "work", "app.py")
        r = self.act_commit()
        self.assertEqual(r.returncode, 0, r.stderr)
        git(self.dir, "add", "coverage.xml")
        self.assert_drift("coverage.xml")
        git(self.dir, "commit", "-q", "-m", "sneaked")
        self.assertIn("coverage.xml", self.refused("act", "--action", "commit", "--ref", self.sha(), "--exit", "0"))

    def old_files(self, *names):
        """Tracked files whose mtime is well before the index's, so they are neither dirty nor racy."""
        for name in names:
            (self.dir / name).write_text(name + "\n")
            os.utime(self.dir / name, (1_700_000_000, 1_700_000_000))
        git(self.dir, "add", *names)
        git(self.dir, "commit", "-q", "-m", "files")

    def test_only_files_whose_stat_differs_from_the_index_are_read(self):
        self.old_files("one.py", "two.py", "three.py")
        (self.dir / "two.py").write_text("edited\n")
        read = []
        real = etk_run.file_state
        here = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, here)
        with mock.patch.object(etk_run, "file_state", lambda p, a: (read.append(p.name), real(p, a))[1]):
            snapshot = etk_run.review_snapshot()
        self.assertEqual(list(snapshot["files"]), ["two.py"])
        self.assertNotIn("one.py", read)
        self.assertNotIn("three.py", read)

    def test_a_line_ending_conversion_does_not_look_like_a_change(self):
        (self.dir / ".gitattributes").write_text("* text eol=crlf\n")
        git(self.dir, "add", ".gitattributes")
        self.old_files("one.py", "two.py")
        for name in ("app.py", "one.py", "two.py"):
            (self.dir / name).unlink()
        git(self.dir, "checkout", "-q", "--", ".")
        self.assertIn(b"\r\n", (self.dir / "one.py").read_bytes())
        os.utime(self.dir / "one.py")  # touched, not edited
        self.init("--kind", "ship")
        (self.dir / "two.py").write_bytes(b"edited\r\n")
        self.gate("G2")
        self.assertEqual(list(self.ledger()["gates"]["G2"]["reviewed"]["files"]), ["two.py"])
        git(self.dir, "add", "two.py")
        self.gate("G2")  # reviewed while staged: the stored content is still the file on disk
        self.assertNotIn("G2: changed", self.etk("ready").stdout)
        self.commit("two.py")
        os.utime(self.dir / "one.py")
        self.assertNotIn("G2: changed", self.etk("ready").stdout)

    def test_steering_directories_under_docs_stay_refused(self):
        self.settled()
        paths = [f"docs/{d}/x.md" for d in ("skills", "agents", "agent", "workflows", "commands", "prompts",
                                              "quality", "conventions", "templates", ".claude", ".github",
                                              ".cursor", ".windsurf")] + ["docs/x/agents/y.md", "docs/a/b/Prompts/y.md"]
        for path in paths + ["docs/guide.md", "docs/x/skills.md"]:
            target = self.dir / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("words\n")
            git(self.dir, "add", "-f", path)
            r = self.etk("ready", "--post-approve-edit", "docs-only")
            self.assertEqual(r.returncode, 1 if path in paths else 0, path + r.stdout)
            git(self.dir, "rm", "-q", "-f", "--cached", path)
            target.unlink()
    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_an_unreadable_file_does_not_stop_a_review(self):
        self.settled()
        secret = self.dir / "secret.bin"
        secret.write_text("x\n")
        secret.chmod(0)
        self.addCleanup(secret.chmod, 0o600)
        self.gate("G2")
        self.assertTrue(self.ledger()["gates"]["G2"]["reviewed"]["files"]["secret.bin"].startswith("unreadable:2:"))
        self.ok("ready")  # untracked: it can't be released
        os.utime(secret, (1, 1))
        self.ok("ready")
        secret.chmod(0o600)
        git(self.dir, "add", "secret.bin")
        secret.chmod(0)
        self.assert_drift("secret.bin")  # staged, and what was reviewed of it is unknown

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_tracked_file_that_cannot_be_read_stops_the_release(self):
        self.settled()
        app = self.dir / "app.py"
        self.addCleanup(app.chmod, 0o644)
        before = app.stat()

        def swap(text):
            """Other content of the same size and mtime, then unreadable."""
            app.chmod(0o644)
            app.write_text(text)
            os.utime(app, ns=(before.st_atime_ns, before.st_mtime_ns))
            app.chmod(0)

        swap("a = 3\n")
        self.assert_drift("app.py")
        self.gate("G2")  # still recordable
        self.assert_drift("app.py")
        swap("a = 4\n")
        self.assert_drift("app.py")
        app.chmod(0o644)
        self.assert_drift("app.py")  # readable again, but never reviewed
        self.gate("G2")
        self.ok("ready")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_tracked_file_that_cannot_be_looked_at_stops_the_release(self):
        (self.dir / "pkg").mkdir()
        (self.dir / "pkg" / "m.py").write_text("x = 1\n")
        git(self.dir, "add", "pkg")
        git(self.dir, "commit", "-q", "-m", "pkg")
        self.settled()
        self.addCleanup((self.dir / "pkg").chmod, 0o755)
        (self.dir / "pkg").chmod(0)
        self.assert_drift("pkg/m.py")
        self.gate("G2")
        self.assert_drift("pkg/m.py")

    def test_a_staged_version_that_was_not_reviewed_is_seen(self):
        self.settled()  # app.py is "a = 2" on disk
        self.authorize("commit")
        (self.dir / "app.py").write_text("a = 'stale'\n")
        git(self.dir, "add", "app.py")
        (self.dir / "app.py").write_text("a = 2\n")
        self.assert_drift("app.py")
        git(self.dir, "commit", "-q", "-m", "work")
        self.assertIn("app.py", self.refused("act", "--action", "commit", "--ref", self.sha(), "--exit", "0"))
        self.commit("app.py")  # the reviewed content on top of it
        r = self.act_commit()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_intent_to_add_stages_no_content_to_compare(self):
        self.settled()
        (self.dir / "new.py").write_text("b = 1\n")
        self.gate("G2")
        git(self.dir, "add", "-N", "new.py")
        self.ok("ready")

    def test_autocrlf_leaves_blob_comparison_out(self):
        git(self.dir, "config", "core.autocrlf", "true")
        self.settled()
        (self.dir / "app.py").write_bytes(b"a = 2\r\n")
        self.gate("G2")
        self.authorize("commit")
        self.commit("app.py")
        r = self.act_commit()
        self.assertEqual(r.returncode, 0, r.stderr)


    def stage(self, text, mode="100644", path="app.py"):
        """Put a blob in the index without touching the work tree."""
        blob = sh(["git", "hash-object", "-w", "--stdin"], self.dir, stdin=text).stdout.strip()
        git(self.dir, "update-index", "--cacheinfo", f"{mode},{blob},{path}")

    def test_without_filemode_only_the_disk_mode_is_forgiven(self):
        git(self.dir, "config", "core.filemode", "false")
        self.settled()
        (self.dir / "app.py").chmod(0o755)  # what such a file system may show
        self.ok("ready")
        self.gate("G2")
        self.assertEqual(self.ledger()["gates"]["G2"]["reviewed"]["files"]["app.py"][:7], "100644:")
        self.stage("a = 2\n")
        self.ok("ready")
        for mode in ("100755", "120000"):
            self.stage("a = 2\n", mode)
            self.assert_drift("app.py")
        self.stage("a = 2\n")
        self.ok("ready")

    def attributes(self, text):
        (self.dir / ".git" / "info").mkdir(exist_ok=True)
        (self.dir / ".git" / "info" / "attributes").write_text(text)

    def test_attributes_added_after_review_are_drift(self):
        self.settled()
        for line in ("*.py eol=lf\n", "*.py filter=x\n"):
            self.attributes(line)
            self.assert_drift("app.py")
            self.stage("a = 'other'\n")
            self.assert_drift("app.py")
            self.stage("a = 2\n")
        self.attributes("")
        self.ok("ready")
        git(self.dir, "config", "core.autocrlf", "input")
        self.assert_drift("core.autocrlf")

    def test_a_converted_path_takes_only_the_reviewed_bytes_or_their_lf_form(self):
        self.attributes("*.py text eol=crlf\n")
        self.settled()
        (self.dir / "app.py").write_bytes(b"a = 2\r\n")
        self.gate("G2")
        for good in ("a = 2\n", "a = 2\r\n"):
            self.stage(good)
            self.ok("ready")
        self.stage("a = 'other'\n")
        self.assert_drift("app.py")
        self.stage("a = 2\n", "100755")
        self.assert_drift("app.py")

    def test_a_filtered_path_is_reported_as_not_content_verified(self):
        self.attributes("*.py filter=lfs\n")
        self.settled()
        r = self.gate("G2")
        self.assertIn("not content-verified", r.stderr)
        self.assertIn("app.py", r.stderr)
        self.authorize("commit")
        self.stage("pointer\n")
        git(self.dir, "commit", "-q", "-m", "work")
        r = self.act_commit()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not content-verified", r.stderr)

class FullRunTests(Base):
    def finish(self, run_extra=()):
        self.ok("ready")
        self.ok("authorize", "--action", "commit", "--source", "prompt", "--quote", "commit and push it")
        self.ok("authorize", "--action", "push", "--source", "prompt", "--quote", "commit and push it")
        git(self.dir, "commit", "-q", "-am", "work")
        self.ok("act", "--action", "commit", "--ref", "HEAD", "--exit", "0")
        self.ok("preflight", "--action", "push")
        self.ok("act", "--action", "push", "--target", "main", "--exit", "0")
        self.gate("G7")
        self.ok("close", "--outcome", "COMPLETE")
        self.ok("check", "--final")
        self.ok("ready")

    def test_a_full_ship_run_with_auth_risk_completes_through_the_cli(self):
        self.init("--kind", "ship", "--risk", "auth")
        (self.dir / "app.py").write_text("a = 2\n")
        self.ok("ac", "set", "--id", "AC-1", "--text", "a is two", "--entry-point", "python app.py")
        self.assertEqual(self.run_exec("G3").returncode, 0)
        self.assertEqual(self.run_exec("G4", RED).returncode, 1)
        self.ok("baseline", "record", "--ref", "HEAD", "--cmd", self.ledger()["gates"]["G4"]["commands"][0]["cmd"],
                "--failed", "t.old")
        self.ok("command", "baseline", "G4", "--index", "1", "--failed", "t.old")
        self.assertEqual(self.run_exec("G6", [sys.executable, "app.py"], "--type", "runtime").returncode, 0)
        self.ok("spawn", "--role", "code-reviewer", "--model", "opus")
        self.ok("ac", "set", "--id", "AC-1", "--status", "met", "--evidence", "python app.py exited 0")
        self.gate("G1", "G3", "G4")
        self.gate("G2", "G6", extra=("--ref", "S1"))
        self.gate("G5", status="NOT_APPLICABLE")
        self.finish()

    def test_a_tiny_run_completes_through_the_cli(self):
        self.settled("--complexity", "tiny")
        self.finish()


if __name__ == "__main__":
    unittest.main()
