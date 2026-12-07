"""Ledger version 2: structured baseline, weak evidence, reviewer references."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ledger_release import ETK, git, sh, store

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
        before = (self.run_dir / "gates.json").read_text(encoding="utf-8")
        r = self.etk(*args)
        self.assertEqual(r.returncode, 2, f"{args}\n{r.stdout}{r.stderr}")
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual((self.run_dir / "gates.json").read_text(encoding="utf-8"), before)
        return r.stderr

    def init(self, *extra, task="Ship discount codes"):
        self.run_dir = Path(self.ok("init", task, *extra).stdout.strip())
        return self.ledger()

    def ledger(self):
        return json.loads((self.run_dir / "gates.json").read_text(encoding="utf-8"))

    def write(self, led):
        store(self.run_dir / "gates.json", led)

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
        self.ok("ac", "set", "--id", "AC-1", "--text", "a is two", "--status", "met",
                "--evidence", "app.py sets a = 2; the suite passes")
        self.assertEqual(self.run_exec("G3").returncode, 0)
        self.assertEqual(self.run_exec("G4").returncode, 0)
        self.gate("G1", "G2", "G3", "G4", "G6")
        self.gate("G5", status="NOT_APPLICABLE")


class VersionTests(Base):
    def test_new_ledgers_are_version_3(self):
        self.assertEqual(self.init()["ledger_version"], 3)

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
        [base] = self.ledger()["baselines"]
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
        for drop in ("baselines", "ledger_version"):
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
        self.ok("ac", "set", "--id", "AC-1", "--text", "fits 375px", "--status", "met", "--evidence",
                "e2e run at 375px shows no horizontal scroll")
        self.run_exec("G3")
        self.run_exec("G4", OK, "--type", "e2e")
        self.spawn("code-reviewer")
        self.gate("G2", "G6", extra=("--ref", "S1"))
        self.gate("G1", "G3", "G4")
        self.gate("G5", status="NOT_APPLICABLE")
        self.ok("close", "--outcome", "COMPLETE")
        self.ok("check", "--final")


if __name__ == "__main__":
    unittest.main()
