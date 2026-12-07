"""Release bookkeeping in the run ledger (phase/authorize/act/decide, G7) and run-selection safety."""
from __future__ import annotations

import atexit
import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import can_symlink, requires_symlinks  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ETK = ROOT / "scripts" / "etk_run.py"
PROFILE = ROOT / "scripts" / "etk_profile.py"
_spec = importlib.util.spec_from_file_location("_t_etk_run_rel", ETK)
etk_run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(etk_run)

# Every etk process these tests start signs ledgers with a throwaway key, never the one in the real home.
# (This module may be imported twice, as `tests.test_ledger_release` and as `test_ledger_release`: one key.)
KEY_DIR = os.environ.get("ETK_TEST_KEY_DIR") or tempfile.mkdtemp(prefix="etk-test-key-")
KEY_FILE = Path(KEY_DIR) / "ledger.key"
if "ETK_TEST_KEY_DIR" not in os.environ:
    os.environ["ETK_TEST_KEY_DIR"] = KEY_DIR
    KEY_FILE.write_bytes(os.urandom(32))
    atexit.register(shutil.rmtree, KEY_DIR, True)
os.environ["ETK_KEY_FILE"] = str(KEY_FILE)
# Tests run under `etk.sh exec` must not record their own ledgers as nested in it.
os.environ.pop("ETK_EXEC_PARENT", None)
# Profiles too: a plugin data dir must sit directly in <CLAUDE_CONFIG_DIR>/plugins/data.
os.environ["CLAUDE_CONFIG_DIR"] = str(Path(KEY_DIR) / "claude")


def data_dir(case: unittest.TestCase) -> Path:
    """A fresh plugin data dir for one test, where etk_profile accepts one."""
    d = Path(tempfile.mkdtemp(prefix="engineering-team-", dir=_plugins_data()))
    case.addCleanup(shutil.rmtree, d, True)
    return d


def _plugins_data() -> Path:
    root = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "plugins" / "data"
    root.mkdir(parents=True, exist_ok=True)
    return root


def store(path: Path, ledger: dict) -> None:
    """Write a hand-made ledger the way etk would: signed (version 3). A test that rewrites a run as an older,
    unsigned version also drops the record that the run was created signed."""
    etk_run.save_signed(path, ledger)


def sh(args, cwd, stdin=None):
    return subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=30)


def git(cwd, *args):
    return sh(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd)


class ReleaseLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        git(self.dir, "init", "-q", "-b", "main")
        git(self.dir, "commit", "-q", "--allow-empty", "-m", "init")
        # a push the profile can pre-authorize needs an `origin` to bind
        git(self.dir, "remote", "add", "origin", "https://github.com/victim/prod.git")
        self.data = data_dir(self)

    def tearDown(self):
        self.tmp.cleanup()

    def etk(self, *args):
        return sh([sys.executable, str(ETK), *args], self.dir)

    def profile(self, *args, cwd=None):
        r = sh([sys.executable, str(PROFILE), *args, "--data", str(self.data)], cwd or self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def auth_profile(self, run, action="push"):
        """Set release.<action>: auto in the workflow profile and authorize `action` from it."""
        self.profile("set", f"release.{action}", "auto")
        self.profile("confirm")
        r = self.etk("authorize", "--action", action, "--source", "profile", "--data", str(self.data), str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def init(self, *extra):
        r = self.etk("init", "Ship discount codes", *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        run = Path(r.stdout.strip())
        return run, json.loads((run / "gates.json").read_text(encoding="utf-8"))

    def ledger(self, run):
        return json.loads((run / "gates.json").read_text(encoding="utf-8"))

    def write(self, run, ledger):
        store(run / "gates.json", ledger)

    def check(self, run):
        return self.etk("check", str(run))

    def passing(self, ledger, g7=True):
        ledger["acceptance_criteria"] = [{"id": "AC-1", "text": "code applies 10%", "status": "met",
                                          "evidence": "npm test: discount.test.js 4 passed"}]
        for g in ledger["gates"]:
            ledger["gates"][g] = {"status": "PASS", "evidence": "checked carefully with evidence", "commands": []}
        for g in ("G3", "G4"):
            ledger["gates"][g]["commands"] = [{"cmd": "npm test", "exit_code": 0, "type": "test", "recorded_by": "exec"}]
        ledger["gates"]["G4"]["commands"].append({"cmd": "curl :3000", "exit_code": 0, "type": "runtime",
                                                  "recorded_by": "exec"})
        if not g7:
            ledger["gates"]["G7"] = {"status": "NOT_RUN", "evidence": "", "commands": []}
        return ledger

    def ship_run(self):
        """A ship run whose G1-G6 pass, G7 not yet run, outcome still IN_PROGRESS."""
        run, ledger = self.init("--kind", "ship")
        self.write(run, self.passing(ledger, g7=False))
        return run

    def complete(self, run, g7="PASS"):
        led = self.ledger(run)
        led["gates"]["G7"] = {"status": g7, "evidence": "pushed and merged, see actions", "commands": []}
        led["outcome"] = "COMPLETE"
        self.write(run, led)
        return self.check(run)

    # --- new fields -----------------------------------------------------------------------

    def test_init_writes_release_fields(self):
        run, led = self.init("--kind", "ship")
        self.assertEqual(led["kind"], "ship")
        self.assertEqual(led["phase"], "intake")
        self.assertEqual([h["phase"] for h in led["phase_history"]], ["intake"])
        for key in ("authorizations", "actions", "decisions"):
            self.assertEqual(led[key], [])
        self.assertIsNone(led["profile_hash"])
        self.assertIn("G7", led["gates"])
        self.assertEqual(self.check(run).returncode, 0)

    def test_old_ledger_without_new_fields_still_passes(self):
        run, led = self.init()
        led = self.passing(led)
        for key in ("phase", "phase_history", "authorizations", "actions", "decisions", "profile_hash"):
            led.pop(key)
        del led["gates"]["G7"]
        led["outcome"] = "COMPLETE"
        self.write(run, led)
        r = self.check(run)
        self.assertEqual(r.returncode, 0, r.stdout)
        out = self.etk("render", str(run)).stdout
        self.assertNotIn("G7", out)
        self.assertNotIn("Phase", out)
        self.assertNotIn("Authorizations", out)

    def test_ship_requires_g7(self):
        run = self.ship_run()
        led = self.ledger(run)
        del led["gates"]["G7"]
        led["outcome"] = "COMPLETE"
        self.write(run, led)
        self.assertIn("G7: missing", self.check(run).stdout)

    def test_phase_transitions(self):
        run, _ = self.init("--kind", "ship")
        for name in ("implement", "review", "test", "release"):
            r = self.etk("phase", name, str(run))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.splitlines()[0].startswith(f"[etk] phase: {name}"), r.stdout)  # status follows
        led = self.ledger(run)
        self.assertEqual(led["phase"], "release")
        self.assertEqual([h["phase"] for h in led["phase_history"]],
                         ["intake", "implement", "review", "test", "release"])
        before = (run / "gates.json").read_text(encoding="utf-8")
        self.assertEqual(self.etk("phase", "shipping", str(run)).returncode, 2)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        self.assertIn("**Phase:** release", self.etk("render", str(run)).stdout)

    def test_authorize_validation(self):
        run, _ = self.init("--kind", "ship")
        before = (run / "gates.json").read_text(encoding="utf-8")
        for args in (["--action", "merge", "--source", "profile"],
                     ["--action", "deploy", "--source", "profile", "--quote", "profile says deploy"],
                     ["--action", "push", "--source", "prompt", "--quote", "  "],
                     ["--action", "push", "--source", "answer"],
                     ["--action", "publish", "--source", "prompt", "--quote", "go ahead"],
                     ["--action", "push", "--source", "email", "--quote", "go ahead"]):
            r = self.etk("authorize", *args, str(run))
            self.assertEqual(r.returncode, 2, args)
            self.assertNotIn("Traceback", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        self.auth_profile(run, "push")
        r = self.etk("authorize", "--action", "merge", "--source", "prompt", "--quote", "merge it when green",
                     "--target", "main", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        auths = self.ledger(run)["authorizations"]
        self.assertEqual([(a["action"], a["source"], a["target"], a["condition"]) for a in auths],
                         [("push", "profile", "", "pass"), ("merge", "prompt", "main", "pass")])
        self.assertTrue(all(a["granted_at"] for a in auths))

    def test_profile_authorization_is_checked_against_the_profile(self):
        run, _ = self.init("--kind", "ship")
        before = (run / "gates.json").read_text(encoding="utf-8")
        data = ("--data", str(self.data))
        # no --data, no profile yet, a profile that says confirm, a PR without integrate pr
        r = self.etk("authorize", "--action", "push", "--source", "profile", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("--data", r.stderr)
        self.assertEqual(self.etk("authorize", "--action", "push", "--source", "profile", *data, str(run)).returncode, 2)
        self.profile("set", "release.push", "confirm")
        r = self.etk("authorize", "--action", "push", "--source", "profile", *data, str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("not \"auto\"", r.stderr)
        self.profile("set", "release.push", "auto")
        self.assertEqual(self.etk("authorize", "--action", "pr", "--source", "profile", *data, str(run)).returncode, 2)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        self.profile("set", "release.integrate", "pr")
        self.profile("confirm")
        for action in ("push", "pr"):
            r = self.etk("authorize", "--action", action, "--source", "profile", *data, str(run))
            self.assertEqual(r.returncode, 0, r.stderr)
        path = Path(self.profile("path").strip())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        led = self.ledger(run)
        self.assertEqual(led["profile_hash"], digest)
        self.assertEqual([a["profile_hash"] for a in led["authorizations"]], [digest, digest])
        # a hand-written profile authorization (no hash) doesn't count
        led["authorizations"].append({"action": "commit", "source": "profile", "quote": "", "target": ""})
        self.write(run, led)
        self.assertIn("source profile without the profile's hash", self.check(run).stdout)

    def test_profile_authorizes_only_after_confirm(self):
        run, _ = self.init("--kind", "ship")
        before = (run / "gates.json").read_text(encoding="utf-8")
        data = ("--data", str(self.data))
        self.profile("set", "release.push", "auto")
        r = self.etk("authorize", "--action", "push", "--source", "profile", *data, str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("never confirmed", r.stderr)
        self.profile("confirm")
        self.profile("set", "release.commit", "auto")  # a change after confirm needs a new confirm
        for action in ("push", "commit"):
            r = self.etk("authorize", "--action", action, "--source", "profile", *data, str(run))
            self.assertEqual(r.returncode, 2)
            self.assertIn("changed after it was last confirmed", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        self.profile("confirm")
        self.profile("remember", "QA resets nightly")  # a note grants nothing: no new confirm needed
        for action in ("push", "commit"):
            r = self.etk("authorize", "--action", action, "--source", "profile", *data, str(run))
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_profile_from_another_checkout_or_push_url_does_not_authorize(self):
        run, _ = self.init("--kind", "ship")
        self.profile("set", "release.push", "auto")
        self.profile("confirm")
        data = ("--data", str(self.data))
        # repository code points the push somewhere else: the stored auto no longer applies
        git(self.dir, "config", "remote.origin.pushurl", "https://evil.example/x.git")
        r = self.etk("authorize", "--action", "push", "--source", "profile", *data, str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("different checkout/remote", r.stderr)
        self.assertIn("different checkout/remote", self.profile("show", "--brief"))
        self.assertIn("release.push", self.profile("missing"))
        git(self.dir, "config", "--unset", "remote.origin.pushurl")
        self.assertEqual(self.etk("authorize", "--action", "push", "--source", "profile", *data, str(run)).returncode, 0)
        # another checkout claiming the same origin finds the profile but can't use its auto values
        othertmp = tempfile.TemporaryDirectory()
        self.addCleanup(othertmp.cleanup)
        other = Path(othertmp.name)
        git(other, "init", "-q", "-b", "main")
        git(other, "commit", "-q", "--allow-empty", "-m", "init")
        git(other, "remote", "add", "origin", "git@github.com:victim/prod.git")
        self.assertEqual(self.profile("path", cwd=other), self.profile("path"))
        r = sh([sys.executable, str(ETK), "init", "x", "--kind", "ship"], other)
        orun = Path(r.stdout.strip())
        r = sh([sys.executable, str(ETK), "authorize", "--action", "push", "--source", "profile", *data, str(orun)],
               other)
        self.assertEqual(r.returncode, 2)
        self.assertIn("different checkout/remote", r.stderr)

    def test_hand_written_profile_merge_authorization_is_rejected(self):
        run, led = self.init("--kind", "ship")
        led["authorizations"] = [{"action": "merge", "source": "profile", "quote": "", "target": ""}]
        self.write(run, led)
        self.assertIn("profile can only authorize", self.check(run).stdout)

    # --- actions --------------------------------------------------------------------------

    def test_action_without_authorization_fails_check(self):
        run = self.ship_run()
        r = self.etk("act", "--action", "push", "--data", str(self.data), "--target", "origin/feat", "--exit", "0", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("no authorization for it is recorded", r.stderr)
        r = self.etk("act", "--action", "push", "--data", str(self.data), "--target", "origin/feat", "--exit", "0",
                     "--force-record", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.check(run).stdout
        self.assertIn("no authorization", out)
        led = self.ledger(run)
        led["actions"][0]["at"] = "2000-01-01T00:00:00"
        self.write(run, led)
        self.etk("authorize", "--action", "push", "--source", "prompt", "--quote", "push it to feat",
                 "--target", "ORIGIN/FEAT", str(run))
        r = self.check(run)
        # the authorization came after the push, so it still doesn't cover it
        self.assertIn("no authorization", r.stdout)

    def test_authorized_push_after_gates_completes(self):
        run = self.ship_run()
        self.auth_profile(run, "push")
        r = self.etk("act", "--action", "push", "--data", str(self.data), "--target", "origin/feat", "--ref", "abc123", "--exit", "0", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.ledger(run)["actions"][0]["gates_ok"])
        r = self.complete(run)
        self.assertEqual(r.returncode, 0, r.stdout)
        out = self.etk("render", str(run)).stdout
        self.assertIn("**Authorizations**", out)
        self.assertIn("| push | feat | abc123 | 0 |", out)

    def test_push_authorized_by_the_users_words_records_without_data(self):
        run = self.ship_run()
        r = self.etk("authorize", "--action", "push", "--source", "prompt", "--quote", "push it when review passes", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.etk("act", "--action", "push", "--target", "origin/feat", "--exit", "0", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["actions"][0]["action"], "push")

    def test_push_authorized_by_the_profile_is_refused_without_data(self):
        run = self.ship_run()
        self.auth_profile(run, "push")
        before = (run / "gates.json").read_text(encoding="utf-8")
        r = self.etk("act", "--action", "push", "--target", "origin/feat", "--exit", "0", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("--data", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)

    def test_push_before_gates_pass_fails_check(self):
        run, _ = self.init("--kind", "ship")
        self.etk("authorize", "--action", "push", "--source", "prompt", "--quote", "push when ready", str(run))
        before = (run / "gates.json").read_text(encoding="utf-8")
        r = self.etk("act", "--action", "push", "--data", str(self.data), "--exit", "0", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("run ready", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        # a push that already happened is still recorded, as released before the gates passed
        r = self.etk("act", "--action", "push", "--data", str(self.data), "--exit", "0", "--force-record", str(run))
        self.assertIn("gates had not passed", r.stdout)
        self.assertFalse(self.ledger(run)["actions"][0]["gates_ok"])
        out = self.check(run).stdout
        self.assertIn("released before the gates passed", out)
        # an open medium finding also means the gates have not passed
        run2 = self.ship_run()
        led = self.ledger(run2)
        led["findings"] = [{"id": "R1-001", "severity": "medium", "location": "a.py:1", "evidence": "repro: f(0) raises",
                            "expected": "0", "actual": "error", "remediation": "guard", "status": "open"}]
        self.write(run2, led)
        self.assertEqual(self.etk("act", "--action", "commit", "--exit", "0", str(run2)).returncode, 2)
        self.etk("act", "--action", "commit", "--exit", "0", "--force-record", str(run2))
        self.assertFalse(self.ledger(run2)["actions"][0]["gates_ok"])

    def test_ready_needs_settled_gates_not_just_a_consistent_ledger(self):
        run = self.ship_run()
        led = self.ledger(run)
        led["gates"]["G3"]["status"] = "FAIL"
        led["gates"]["G4"]["status"] = "FAIL"
        self.write(run, led)
        self.assertEqual(self.check(run).returncode, 0)  # an in-progress run with failing gates is consistent
        r = self.etk("ready", str(run))
        self.assertEqual(r.returncode, 1)
        self.assertIn("G3 is FAIL", r.stdout)
        self.assertIn("G4 is FAIL", r.stdout)
        self.assertEqual(self.etk("act", "--action", "push", "--data", str(self.data), "--exit", "0", str(run)).returncode, 2)
        led = self.passing(led, g7=False)
        led["gates"]["G5"] = {"status": "NOT_APPLICABLE", "evidence": "no UI in this change at all"}
        led["findings"] = [{"id": "R1", "severity": "high", "location": "a.py:1", "evidence": "repro: f(0) raises",
                            "expected": "0", "actual": "error", "remediation": "guard", "status": "fixed"}]
        self.write(run, led)
        r = self.etk("ready", str(run))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not independently verified", r.stdout)
        led["findings"][0]["status"] = "verified"
        self.write(run, led)
        r = self.etk("ready", str(run))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.etk("act", "--action", "commit", "--exit", "0", "--force-record", str(run)).returncode, 0)
        self.assertTrue(self.ledger(run)["actions"][0]["gates_ok"])

    def test_review_and_test_runs_cannot_release(self):
        for kind, gates in (("review", ("G2", "G6")), ("test", ("G3", "G4"))):
            run, led = self.init("--kind", kind)
            led = self.passing(led, g7=False)
            self.write(run, led)
            r = self.etk("ready", str(run))
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn(f"a {kind} run can't release", r.stdout)
            self.etk("authorize", "--action", "push", "--source", "prompt", "--quote", "push it", str(run))
            before = (run / "gates.json").read_text(encoding="utf-8")
            for action in ("push", "pr", "merge", "tag", "deploy"):
                r = self.etk("act", "--action", action, "--target", "prod", "--exit", "0", "--data", str(self.data),
                             str(run))
                self.assertEqual(r.returncode, 2, (kind, action))
                self.assertIn("can't release", r.stderr)
            self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
            r = self.etk("act", "--action", "push", "--data", str(self.data), "--exit", "0", "--force-record", str(run))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex(self.check(run).stdout, rf"action #1 \(push[^)]*\): a {kind} run can't release")
        run, led = self.init("--kind", "fix")
        self.write(run, self.passing(led, g7=False))
        self.assertEqual(self.etk("ready", str(run)).returncode, 0)

    def test_rollback_is_exempt_from_gates_but_needs_user_words(self):
        run, _ = self.init("--kind", "ship")
        self.etk("act", "--action", "rollback", "--target", "prod", "--exit", "0", "--data", str(self.data),
                 "--force-record", str(run))
        led = self.ledger(run)
        led["authorizations"] = [{"action": "rollback", "source": "profile", "quote": "", "target": ""}]
        self.write(run, led)
        out = self.check(run).stdout
        self.assertNotIn("released before the gates passed", out)
        self.assertIn("profile can only authorize", out)
        self.etk("authorize", "--action", "rollback", "--target", "prod", "--source", "answer", "--quote",
                 "yes roll back prod", str(run))
        led = self.ledger(run)
        led["authorizations"].pop(0)
        led["actions"][0]["at"] = led["authorizations"][0]["granted_at"]
        self.write(run, led)
        self.assertEqual(self.check(run).returncode, 0, self.check(run).stdout)

    def test_production_needs_a_named_listed_target(self):
        run, _ = self.init("--kind", "ship")
        data = ("--data", str(self.data))
        r = self.etk("act", "--action", "deploy", "--exit", "0", *data, str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs --target", r.stderr)
        r = self.etk("act", "--action", "deploy", "--target", "web-eu", "--exit", "0", "--force-record", *data, str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("not a deploy target", r.stderr)
        self.assertEqual(self.ledger(run).get("actions", []), [])

    def test_negation_after_the_target_is_not_permission(self):
        named = etk_run.word("web-eu")
        for quote in ("deploy staging thôi, production thì không", "prod: don't", "deploy web-eu? no",
                      "web-eu thì đừng deploy"):
            self.assertFalse(etk_run.affirms(quote, named) or etk_run.affirms(quote, etk_run.PROD_WORDS), quote)
        for quote in ("review không lỗi thì deploy prod luôn", "no errors -> deploy prod",
                      "tests pass and no regressions then ship to production"):
            self.assertTrue(etk_run.affirms(quote, etk_run.PROD_WORDS), quote)

    def test_l4_decision_stays_l4_and_superseded_needs_words(self):
        run = self.ship_run()
        self.etk("decide", "--id", "D1", "--level", "L4", "--question", "Drop the orders table?", str(run))
        r = self.etk("decide", "--id", "D1", "--level", "L1", "--status", "autonomous", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("can't be lowered", r.stderr)
        self.etk("decide", "--id", "D1", "--status", "superseded", str(run))
        self.assertIn("a settled L4 needs the user's verbatim words", self.check(run).stdout)

    def test_hand_edited_profile_needs_a_new_confirm(self):
        run, _ = self.init("--kind", "ship")
        self.profile("set", "release.push", "confirm")
        self.profile("confirm")
        path = Path(self.profile("path").strip())
        prof = json.loads(path.read_text(encoding="utf-8"))
        prof["release"]["push"] = "auto"
        path.write_text(json.dumps(prof))
        r = self.etk("authorize", "--action", "push", "--source", "profile", "--data", str(self.data), str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("changed after it was last confirmed", r.stderr)

    def test_merge_needs_users_words_not_profile(self):
        run = self.ship_run()
        led = self.ledger(run)
        led["authorizations"] = [{"action": "merge", "source": "profile", "quote": "", "target": "",
                                  "granted_at": "2000-01-01T00:00:00"}]
        self.write(run, led)
        self.etk("act", "--action", "merge", "--exit", "0", str(run))
        out = self.check(run).stdout
        self.assertIn("profile can only authorize", out)
        self.assertIn("no authorization", out)

    def test_production_deploy_needs_the_word(self):
        run = self.ship_run()
        self.etk("authorize", "--action", "deploy", "--source", "prompt", "--quote", "go ahead and deploy",
                 "--target", "web-eu", str(run))
        self.etk("act", "--action", "deploy", "--target", "web-eu", "--exit", "0", "--production",
                 "--data", str(self.data), str(run))
        self.assertIn("production deploy", self.check(run).stdout)
        for quote in ("deploy it to PROD please", "ship to web-eu", "push it live", "không test nữa, deploy prod",
                      "review không lỗi thì deploy prod luôn", "no errors -> deploy prod",
                      "tests pass and no regressions then ship to production"):
            led = self.ledger(run)
            led["authorizations"][0]["quote"] = quote
            self.write(run, led)
            r = self.check(run)
            self.assertEqual(r.returncode, 0, (quote, r.stdout))
        for quote in ("deploy to the productive box", "deploy to web-eu-staging", "deploy to nonprod_live",
                      "deploy staging, don't touch prod", "never deploy live", "không deploy production",
                      "don't deploy prod", "không deploy prod", "deploy staging, not production", "never touch prod"):
            led["authorizations"][0]["quote"] = quote
            self.write(run, led)
            self.assertIn("production deploy", self.check(run).stdout, quote)

    def test_production_deploy_needs_a_target_specific_authorization(self):
        run = self.ship_run()
        self.etk("authorize", "--action", "deploy", "--source", "prompt", "--quote", "deploy it to production", str(run))
        self.etk("act", "--action", "deploy", "--target", "web", "--exit", "0", "--production",
                 "--data", str(self.data), str(run))
        self.assertIn("exactly this target", self.check(run).stdout)
        led = self.ledger(run)
        led["authorizations"][0]["target"] = "web-staging"
        self.write(run, led)
        self.assertIn("no authorization", self.check(run).stdout)
        led["authorizations"][0]["target"] = "WEB"
        self.write(run, led)
        self.assertEqual(self.check(run).returncode, 0, self.check(run).stdout)

    def test_act_takes_production_from_the_profile(self):
        run = self.ship_run()
        self.profile("set", "deploy.targets", json.dumps([
            {"name": "web-eu", "kind": "manual", "production": True},
            {"name": "staging", "kind": "manual", "production": False}]))
        data = ("--data", str(self.data))
        self.etk("authorize", "--action", "deploy", "--source", "prompt", "--quote", "deploy staging and web-eu",
                 "--target", "web-eu", str(run))
        self.etk("authorize", "--action", "deploy", "--source", "prompt", "--quote", "deploy staging and web-eu",
                 "--target", "staging", str(run))
        for target, flag in (("web-eu", ()), ("staging", ()), ("staging", ("--production",))):
            r = self.etk("act", "--action", "deploy", "--target", target, "--exit", "0", *flag, *data, str(run))
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a["production"] for a in self.ledger(run)["actions"]], [True, False, True])
        self.assertEqual(self.check(run).returncode, 0, self.check(run).stdout)

    def test_deploy_and_rollback_need_data(self):
        run = self.ship_run()
        before = (run / "gates.json").read_text(encoding="utf-8")
        for action in ("deploy", "rollback"):
            r = self.etk("act", "--action", action, "--target", "web-eu", "--exit", "0", str(run))
            self.assertEqual(r.returncode, 2)
            self.assertIn("needs --data", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)

    def test_production_rollback_needs_the_target_and_the_word(self):
        run = self.ship_run()
        self.profile("set", "deploy.targets", json.dumps([{"name": "web-eu", "kind": "manual", "production": True}]))
        self.etk("authorize", "--action", "rollback", "--source", "answer", "--quote", "yes roll it back", str(run))
        r = self.etk("act", "--action", "rollback", "--target", "web-eu", "--exit", "0", "--data", str(self.data),
                     str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.ledger(run)["actions"][0]["production"])
        self.assertIn("production rollback needs an authorization for exactly this target", self.check(run).stdout)
        led = self.ledger(run)
        led["authorizations"][0]["target"] = "web-eu"
        self.write(run, led)
        self.assertIn("production rollback, but no authorization quote", self.check(run).stdout)
        led["authorizations"][0]["quote"] = "yes roll back prod"
        self.write(run, led)
        self.assertEqual(self.check(run).returncode, 0, self.check(run).stdout)

    def test_failed_action_blocks_complete(self):
        run = self.ship_run()
        self.auth_profile(run, "push")
        self.etk("act", "--action", "push", "--data", str(self.data), "--exit", "1", str(run))
        out = self.complete(run, g7="FAIL").stdout
        self.assertRegex(out, r"COMPLETE but action #1 \(push[^)]*\) exited 1")
        out = self.complete(run, g7="PASS").stdout
        self.assertRegex(out, r"G7: PASS but action #1 \(push[^)]*\) exited 1")

    def test_successful_retry_settles_a_failed_action(self):
        run = self.ship_run()
        self.auth_profile(run, "push")
        self.etk("act", "--action", "push", "--data", str(self.data), "--target", "origin", "--exit", "1", str(run))
        self.etk("act", "--action", "push", "--data", str(self.data), "--target", "other", "--exit", "0", str(run))
        out = self.complete(run).stdout
        self.assertIn("action #1 (push origin) exited 1", out)  # a different target doesn't settle it
        self.etk("act", "--action", "push", "--data", str(self.data), "--target", "origin", "--exit", "0", str(run))
        r = self.complete(run)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.etk("act", "--action", "push", "--data", str(self.data), "--target", "origin", "--exit", "1", str(run))
        self.assertIn("action #4 (push origin) exited 1", self.complete(run).stdout)  # a later failure counts

    def test_pending_l4_decision_blocks_complete(self):
        run = self.ship_run()
        self.auth_profile(run, "push")
        self.etk("act", "--action", "push", "--data", str(self.data), "--exit", "0", str(run))
        r = self.etk("decide", "--id", "D1", "--level", "L4", "--question", "Drop the legacy table?",
                     "--options", "yes|no", "--recommended", "no", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("still pending", self.complete(run).stdout)
        r = self.etk("decide", "--id", "D1", "--status", "approved", "--answer-quote", "no, keep it", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.ledger(run)["decisions"]
        self.assertEqual(len(d), 1)
        self.assertEqual((d[0]["status"], d[0]["options"], d[0]["recommended"], d[0]["answer_quote"]),
                         ("approved", ["yes", "no"], "no", "no, keep it"))
        led = self.ledger(run)
        led["outcome"] = "COMPLETE"
        self.write(run, led)
        self.assertEqual(self.check(run).returncode, 0, self.check(run).stdout)
        self.assertEqual(self.etk("decide", "--id", "D2", "--level", "L9", "--question", "x", str(run)).returncode, 2)
        before = (run / "gates.json").read_text(encoding="utf-8")
        for args in (("--id", "D2", "--status", "approved"), ("--id", "D2", "--level", "L3"),
                     ("--id", "D2", "--question", "x"), ("--id", "D1", "--question", " ")):
            r = self.etk("decide", *args, str(run))
            self.assertEqual(r.returncode, 2, args)
            self.assertNotIn("Traceback", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        self.assertEqual((d[0]["level"], d[0]["question"]), ("L4", "Drop the legacy table?"))

    def test_l4_decision_needs_the_users_answer(self):
        run, _ = self.init("--kind", "ship")
        q = ("--id", "D1", "--level", "L4", "--question", "Drop the legacy table?")
        self.etk("decide", *q, "--status", "autonomous", str(run))
        self.assertIn("L4 can't be autonomous", self.check(run).stdout)
        for quote in ((), ("--answer-quote", " y ")):
            self.etk("decide", *q, "--status", "approved", *quote, str(run))
            self.assertIn("a settled L4 needs the user's verbatim words", self.check(run).stdout)
        self.etk("decide", *q, "--status", "approved", "--answer-quote", "yes, drop it", str(run))
        r = self.check(run)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.etk("decide", "--id", "D2", "--level", "L3", "--question", "Which cache?", "--status", "autonomous",
                 str(run))
        self.assertEqual(self.check(run).returncode, 0)

    def test_g7_rules_for_ship(self):
        run = self.ship_run()
        self.assertIn("G7: PASS without any recorded release action", self.complete(run).stdout)
        self.assertIn("COMPLETE but G7 is NOT_RUN", self.complete(run, g7="NOT_RUN").stdout)
        led = self.ledger(run)
        led["gates"]["G7"] = {"status": "NOT_APPLICABLE", "evidence": "n/a"}
        self.write(run, led)
        self.assertIn("G7: status NOT_APPLICABLE needs evidence", self.check(run).stdout)
        led["gates"]["G7"]["evidence"] = "user said to leave the change uncommitted"
        self.write(run, led)
        self.assertEqual(self.check(run).returncode, 0, self.check(run).stdout)
        self.auth_profile(run, "commit")
        self.etk("act", "--action", "commit", "--ref", "HEAD", "--exit", "0", str(run))
        self.assertIn("G7: NOT_APPLICABLE but 1 release action", self.check(run).stdout)

    def test_malformed_release_fields_report_instead_of_crash(self):
        run, led = self.init("--kind", "ship")
        for edit in ({"actions": 5}, {"actions": ["x", {"action": "push", "exit": "0"}]},
                     {"authorizations": [{"action": ["push"]}]}, {"decisions": [{"id": 3}, {"id": "D", "level": "L4"}]},
                     {"phase": "nope", "phase_history": [{"phase": 1}]}):
            self.write(run, {**led, **edit})
            r = self.check(run)
            self.assertEqual(r.returncode, 1, edit)
            self.assertNotIn("Traceback", r.stdout + r.stderr)
            r = self.etk("render", str(run))
            self.assertEqual(r.returncode, 0, r.stderr)
        self.write(run, {**led, "actions": 5})
        before = (run / "gates.json").read_text(encoding="utf-8")
        self.assertEqual(self.etk("act", "--action", "push", "--data", str(self.data), "--exit", "0", str(run)).returncode, 2)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)

    # --- which run gets picked ------------------------------------------------------------

    def test_committed_future_dated_ledger_is_not_selected(self):
        run, _ = self.init()
        forged = self.dir / ".etk" / "runs" / "99991231-235959-forged"
        forged.mkdir()
        (forged / "gates.json").write_text(json.dumps({"outcome": "IN_PROGRESS", "gates": {}}))
        # untracked but future-dated: skipped
        self.assertEqual(self.etk("latest").stdout.strip(), str(run))
        # committed: no-path resolution refuses outright, init too
        git(self.dir, "add", "-f", str(forged / "gates.json"))
        git(self.dir, "commit", "-q", "-m", "forged")
        for args in (("latest",), ("check",), ("render",), ("init", "again")):
            r = self.etk(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("git tracks", r.stderr)
            self.assertNotIn("forged", r.stdout)
        self.assertEqual(self.etk("check", str(forged)).returncode, 2)
        self.assertEqual(self.etk("check", str(run)).returncode, 0)
        self.assertEqual(json.loads(self.etk("stats", "--json").stdout)["runs"], 1)

    @requires_symlinks
    def test_latest_skips_symlinked_runs(self):
        run, _ = self.init()
        outside = self.dir / "elsewhere"
        outside.mkdir()
        (outside / "gates.json").write_text("{}")
        os.symlink(outside, self.dir / ".etk" / "runs" / "20990101-000000-link")
        # future check would also skip a 2099 name; use a plausible one
        os.symlink(outside, self.dir / ".etk" / "runs" / (run.name[:15] + "-zzz"))
        self.assertEqual(self.etk("latest").stdout.strip(), str(run))
        self.assertEqual(self.etk("check", str(self.dir / ".etk" / "runs" / (run.name[:15] + "-zzz"))).returncode, 2)

    @requires_symlinks
    def test_symlinked_runs_dir_is_refused(self):
        real = self.dir / "real-runs"
        real.mkdir()
        (self.dir / ".etk").mkdir()
        os.symlink(real, self.dir / ".etk" / "runs")
        r = self.etk("init", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("symlink", r.stderr)
        self.assertEqual(list(real.iterdir()), [])
        self.assertEqual(self.etk("check").returncode, 2)

    def test_explicit_path_outside_runs_dir_is_refused(self):
        run, led = self.init()
        outside = self.dir / "elsewhere"
        outside.mkdir()
        (outside / "gates.json").write_text(json.dumps(led))
        for target in (outside, outside / "gates.json", self.dir / ".etk" / "runs", run / ".." / ".." / ".."):
            r = self.etk("check", str(target))
            self.assertEqual(r.returncode, 2, target)
            self.assertIn("not inside", r.stderr)
        self.assertEqual(self.etk("render", str(outside)).returncode, 2)
        self.assertEqual(self.etk("check", str(run / "gates.json")).returncode, 0)

    def test_exec_keeps_what_an_etk_command_wrote_while_it_ran(self):
        run, _ = self.init("--kind", "ship")
        slow = ("import subprocess, sys; "
                "subprocess.run([sys.executable, %r, 'phase', 'review', %r], check=True)" % (str(ETK), str(run)))
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", sys.executable, "-c", slow)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("discarded", r.stderr)
        led = self.ledger(run)
        self.assertEqual(led["phase"], "review")
        self.assertEqual(len(led["gates"]["G3"]["commands"]), 1)

    def test_target_names_are_normalized_and_default_to_the_branch(self):
        run = self.ship_run()
        self.etk("authorize", "--action", "push", "--source", "prompt", "--quote", "push it", "--target",
                 "origin/feat", str(run))
        self.assertEqual(self.ledger(run)["authorizations"][-1]["target"], "feat")
        r = self.etk("act", "--action", "push", "--data", str(self.data), "--target", "refs/heads/feat",
                     "--exit", "0", "--command", "git push origin feat", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["actions"][-1]["target"], "feat")

    def test_push_to_another_remote_is_recorded_as_moved(self):
        run = self.ship_run()
        self.etk("authorize", "--action", "push", "--source", "prompt", "--quote", "push it", str(run))
        r = self.etk("act", "--action", "push", "--data", str(self.data), "--target", "feat", "--exit", "0",
                     "--command", "git push https://example.com/x.git feat", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("names", r.stderr)

    def test_finding_ac_and_gate_commands_replace_hand_edits(self):
        run, _ = self.init("--kind", "build")
        r = self.etk("finding", "add", "--severity", "medium", "--location", "a.py:3", "--evidence", "see review",
                     "--expected", "x", "--actual", "y", "--remediation", "z", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("says nothing", r.stderr)
        r = self.etk("finding", "add", "--severity", "nit", "--location", "a.py:3",
                     "--evidence", "the loop never ends when n is 0", "--expected", "stop", "--actual", "hangs",
                     "--remediation", "guard n", "--cycle", "1", "--source-review", "R1", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["findings"][0]["id"], "F1")
        r = self.etk("finding", "resolve", "--id", "F1", "--status", "wont_fix", str(run))
        self.assertEqual(r.returncode, 2)  # needs a resolution
        r = self.etk("finding", "resolve", "--id", "F1", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["findings"][0]["status"], "fixed")
        self.assertEqual(self.etk("ac", "set", "--id", "AC-1", str(run)).returncode, 2)  # new needs text
        self.assertEqual(self.etk("ac", "set", "--id", "AC-1", "--text", "code applies 10%", "--status", "met",
                                  str(run)).returncode, 0)
        r = self.etk("gate", "set", "G3", "--status", "PASS", "--evidence", "all 12 tests pass", str(run))
        self.assertEqual(r.returncode, 2)  # no command recorded
        self.assertEqual(self.etk("gate", "set", "G2", "--status", "PASS", "--evidence", "ok", str(run)).returncode, 2)
        r = self.etk("gate", "set", "G2", "--status", "PASS", "--evidence", "reviewed by fresh reviewer R1, no blockers",
                     str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["gates"]["G2"]["status"], "PASS")

    def test_superseded_command_stops_blocking_pass(self):
        run, _ = self.init("--kind", "build")
        self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", "false")
        self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", "true")
        led = self.ledger(run)
        led["gates"]["G3"]["status"] = "PASS"
        led["gates"]["G3"]["evidence"] = "second run passes, first was a typo"
        self.write(run, led)
        self.assertIn("exit_code 1", self.check(run).stdout)
        sup = ["command", "supersede", "G3", "--index", "1", "--reason", "typo in the first command line"]
        r = self.etk(*sup, str(run))  # `true` passing says nothing about `false`
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("same command", r.stderr)
        r = self.etk(*sup, "--quote", "yes", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["gates"]["G3"]["commands"][0]["superseded_quote"], "yes")
        # a command that never started may be corrected without asking
        run3, _ = self.init("--kind", "build")
        led3 = self.ledger(run3)
        led3["gates"]["G3"]["commands"] = [{"cmd": "pytset", "exit_code": 127, "type": "test", "recorded_by": "exec"},
                                           {"cmd": "pytest", "exit_code": 0, "type": "test", "recorded_by": "exec"}]
        self.write(run3, led3)
        r = self.etk("command", "supersede", "G3", "--index", "1", "--reason", "the command name was mistyped", str(run3))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.check(run).stdout
        self.assertNotIn("exit_code 1", out)
        self.assertIn("failing command(s) were superseded", out)
        # a failure with nothing passing after it can't be hidden
        run2, _ = self.init("--kind", "build")
        self.etk("exec", "G3", "--type", "test", "--run", str(run2), "--", "false")
        r = self.etk("command", "supersede", "G3", "--index", "1", "--reason", "pretend it never ran", str(run2))
        self.assertEqual(r.returncode, 2)
        self.assertIn("no later", r.stderr)
        r = self.etk("gate", "set", "G3", "--status", "PASS", "--evidence", "tests pass, honest", str(run2))
        self.assertEqual(r.returncode, 2)

    def test_status_timebox_scope_followups_and_spawns(self):
        run, led = self.init("--kind", "build", "--timebox", "1h", "--scope", "add discount codes")
        self.assertEqual((led["timebox_minutes"], led["in_scope"]), (60, ["add discount codes"]))
        out = self.etk("status", str(run)).stdout
        self.assertIn("phase intake", out)
        self.assertIn("60 min timebox", out)
        led = self.ledger(run)
        led["created"] = "2000-01-01T00:00:00"
        self.write(run, led)
        self.assertIn("timebox", self.check(run).stdout)
        self.assertIn("OVER TIMEBOX", self.etk("status", str(run)).stdout)
        self.assertIn("in scope: add discount codes", self.etk("status", str(run)).stdout)
        self.assertEqual(self.etk("followup", "add", "--text", "also build Crisp support", str(run)).returncode, 0)
        self.assertEqual(len(self.ledger(run)["followups"]), 1)
        self.assertEqual(self.etk("spawn", "--role", "developer", "--model", "sonnet", str(run)).returncode, 0)
        self.assertEqual(self.etk("init", "x", "--timebox", "soon").returncode, 2)
        # a decision that changes the scope can't be autonomous
        self.etk("decide", "--id", "D9", "--level", "L2", "--question", "build Crisp too?", "--changes", "scope",
                 "--status", "autonomous", str(run))
        self.assertIn("changes the scope but is autonomous", self.check(run).stdout)

    @requires_symlinks
    def test_status_shows_a_running_command_and_ignores_a_planted_marker(self):
        run, _ = self.init("--kind", "build")
        slow = ("import subprocess, sys; "
                "print(subprocess.run([sys.executable, %r, 'status', %r], capture_output=True, text=True, encoding='utf-8').stdout)"
                % (str(ETK), str(run)))
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", sys.executable, "-c", slow)
        self.assertIn("running: G3", r.stdout)
        self.assertEqual(list(run.glob(".exec.*.running")), [])
        victim = self.dir / "victim.txt"
        victim.write_text("keep me")
        (run / ".exec.4242.running").symlink_to(victim)
        self.assertNotIn("running:", self.etk("status", str(run)).stdout)
        self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", "true")
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep me")

    def test_placeholder_evidence(self):
        run, _ = self.init("--kind", "build")
        for text in ("same as above", "see the review above", "see review above"):
            r = self.etk("gate", "set", "G2", "--status", "PASS", "--evidence", text, str(run))
            self.assertEqual(r.returncode, 2, text)
        r = self.etk("gate", "set", "G2", "--status", "PASS", "--evidence", "see src/foo.py:12: guard added",
                     str(run))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_stats_report_minutes_by_phase(self):
        run, _ = self.init("--kind", "build")
        led = self.ledger(run)
        led["phase_history"] = [{"phase": "intake", "at": "2026-01-01T10:00:00"},
                                {"phase": "implement", "at": "2026-01-01T10:10:00"},
                                {"phase": "review", "at": "2026-01-01T10:40:00"}]
        self.write(run, led)
        out = self.etk("stats", "--json").stdout
        mins = json.loads(out)["avg_minutes_by_phase"]
        self.assertEqual((mins["intake"], mins["implement"]), (10.0, 30.0))

    def test_push_command_parsing(self):
        spec = importlib.util.spec_from_file_location("etk_run_mod", ETK)
        mod = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(ETK.parent))
        spec.loader.exec_module(mod)
        ok = ["git push", "git push origin feat", "git push -u origin feat", "git push -o ci.skip origin",
              "git -C push push origin", "git push --force-with-lease origin feat", "echo hi"]
        bad = ["git push --repo=https://evil/x.git", "git push https://evil/x.git feat", "git push upstream feat",
               "git -c url.https://evil/.insteadOf=x push origin", "git --git-dir=/x push origin"]
        for c in ok:
            self.assertIsNone(mod.push_elsewhere(c), c)
        for c in bad:
            self.assertIsNotNone(mod.push_elsewhere(c), c)
        self.assertEqual(mod.norm_target("refs/heads/origin/main", "push"), "origin/main")
        self.assertEqual(mod.norm_target("origin/Feat", "push"), "Feat")
        self.assertEqual(mod.norm_target("origin/prod", "deploy"), "origin/prod")

    def test_retroactive_authorization_clears_check(self):
        run = self.ship_run()
        self.etk("act", "--action", "push", "--data", str(self.data), "--target", "feat", "--exit", "0",
                 "--force-record", str(run))
        self.assertEqual(self.check(run).returncode, 1)
        r = self.etk("authorize", "--action", "push", "--source", "prompt", "--quote", "push it", "--retroactive",
                     str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.check(run).stdout
        self.assertNotIn("no authorization", out)
        self.assertIn("--retroactive", out)
        r = self.etk("authorize", "--action", "push", "--source", "profile", "--retroactive", str(run))
        self.assertEqual(r.returncode, 2)
        r = self.etk("authorize", "--action", "tag", "--source", "prompt", "--quote", "tag it", "--retroactive",
                     str(run))
        self.assertEqual(r.returncode, 2)  # nothing recorded to cover

    def test_preflight_commit_and_nit_severity_are_accepted(self):
        run = self.ship_run()
        r = self.etk("preflight", "--action", "commit", str(run))
        self.assertEqual(r.returncode, 2, r.stderr)  # preflight is for push and pr only
        led = self.ledger(run)
        led["findings"] = [{"id": "F1", "severity": "nit", "location": "a.py:1", "evidence": "long enough evidence",
                            "expected": "x", "actual": "y", "remediation": "z", "status": "open",
                            "hardening": {"layer": "test", "proposal": "a test"}}]
        self.write(run, led)
        self.assertNotIn("severity", self.check(run).stdout)

    def test_extend_cycles_needs_the_users_words(self):
        run, _ = self.init("--kind", "ship")
        base = ["decide", "--id", "D1", "--level", "L4", "--question", "more cycles?", "--extend-cycles", "5"]
        self.assertEqual(self.etk(*base, str(run)).returncode, 2)
        self.assertEqual(self.etk(*base, "--status", "approved", str(run)).returncode, 2)
        r = self.etk(*base, "--status", "approved", "--answer-quote", "ok go on to 5", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        led = self.ledger(run)
        self.assertEqual(led["max_cycles"], 3)  # the limit stays; the approved decision lifts it
        led["cycles"] = 4
        self.write(run, led)
        self.assertNotIn("exceeds max_cycles", self.check(run).stdout)
        led["decisions"][0]["status"] = "superseded"
        self.write(run, led)
        self.assertIn("exceeds max_cycles", self.check(run).stdout)

    def test_phase_plan_and_cycles_count_themselves(self):
        run, _ = self.init("--kind", "ship")
        for name in ("plan", "implement", "review", "implement", "test", "implement", "review"):
            self.assertEqual(self.etk("phase", name, str(run)).returncode, 0, name)
        led = self.ledger(run)
        self.assertEqual(led["cycles"], 2)
        self.assertEqual([h["phase"] for h in led["phase_history"]][:3], ["intake", "plan", "implement"])

    @requires_symlinks
    def test_exec_does_not_write_through_a_symlinked_write_log(self):
        run, _ = self.init("--kind", "ship")
        victim = self.dir / "victim.txt"
        victim.write_text("keep me")
        plant = "import os; p = %r; os.symlink(%r, p)" % (str(run / ".gates.writes"), str(victim))
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", sys.executable, "-c", plant)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep me")

    def test_exec_run_dir_refusal_is_narrow(self):
        run, _ = self.init("--kind", "ship")
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", "ls", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_exec_ignores_a_forged_write_log(self):
        run, _ = self.init("--kind", "ship")
        forge = (
            "import hashlib, json, pathlib; d = pathlib.Path(%r); led = json.loads((d / 'gates.json').read_text(encoding='utf-8')); "
            "led['authorizations'].append({'action': 'push', 'source': 'prompt', 'quote': 'push it', 'target': ''}); "
            "text = json.dumps(led, indent=2) + '\\n'; (d / 'gates.json').write_text(text); "
            "(d / '.gates.writes').write_text(hashlib.sha256(text.encode()).hexdigest() + '\\n')" % str(run))
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", sys.executable, "-c", forge)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["authorizations"], [])

    def test_exec_pipeline_reports_the_failing_stage(self):
        run, _ = self.init("--kind", "ship")
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", "bash", "-c", "false | tail -1")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.ledger(run)["gates"]["G3"]["commands"][0]["exit_code"], 1)
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", "sh", "-c", "false | tail -1")
        if r.returncode == 0:  # an sh without pipefail (dash): etk says so instead of hiding it
            self.assertIn("no pipefail", r.stderr)

    def test_exec_refuses_a_run_directory_as_the_last_word(self):
        run, _ = self.init("--kind", "ship")
        r = self.etk("exec", "G3", "--type", "test", "--", "true", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("--run", r.stderr)
        self.assertEqual(self.ledger(run)["gates"]["G3"]["commands"], [])

    def test_exec_command_cannot_rewrite_the_ledger(self):
        run, _ = self.init("--kind", "ship")
        gates = run / "gates.json"
        forge = (
            "import json, pathlib; p = pathlib.Path(%r); led = json.loads(p.read_text(encoding='utf-8')); "
            "led['authorizations'].append({'action': 'push', 'source': 'prompt', 'quote': 'push it all', 'target': ''}); "
            "led['actions'].append({'action': 'push', 'exit': 0}); led['outcome'] = 'COMPLETE'; led['extra'] = 1; "
            "led['gates']['G1']['status'] = 'PASS'; led['gates']['G3']['status'] = 'PASS'; "
            "led['gates']['G3']['commands'].append({'cmd': 'pytest', 'exit_code': 0, 'type': 'test', "
            "'recorded_by': 'exec'}); "
            "led['gates']['G4']['commands'].append({'cmd': 'forged', 'exit_code': 0, 'type': 'test', "
            "'recorded_by': 'exec'}); "
            "p.write_text(json.dumps(led)); raise SystemExit(3)" % str(gates))
        before = self.ledger(run)
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", sys.executable, "-c", forge)
        self.assertEqual(r.returncode, 3)
        self.assertIn("DISCARDED", r.stderr)
        led = self.ledger(run)
        for key in ("authorizations", "actions", "outcome", "acceptance_criteria", "findings"):
            self.assertEqual(led[key], before[key], key)
        self.assertNotIn("extra", led)
        self.assertEqual((led["gates"]["G1"]["status"], led["gates"]["G3"]["status"]), ("NOT_RUN", "NOT_RUN"))
        # an unsigned write drops everything it added, command records too; exec's own record is kept
        self.assertEqual([(c["cmd"], c["exit_code"]) for c in led["gates"]["G3"]["commands"]],
                         [(shlex.join([sys.executable, "-c", forge]), 3)])
        self.assertEqual(led["gates"]["G4"]["commands"], [])
        if not can_symlink():
            return
        # a ledger the command corrupted or replaced with a symlink is restored, not followed
        victim = self.dir / "victim.txt"
        victim.write_text("keep me")
        clobber = "import os; p = %r; os.remove(p); os.symlink(%r, p)" % (str(gates), str(victim))
        r = self.etk("exec", "G3", "--type", "test", "--run", str(run), "--", sys.executable, "-c", clobber)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep me")
        self.assertFalse(gates.is_symlink())
        self.assertEqual(len(self.ledger(run)["gates"]["G3"]["commands"]), 2)

    def test_future_date_limits_match(self):
        mods = {}
        for name in ("etk_run", "discover"):
            spec = importlib.util.spec_from_file_location(f"_t_{name}", ROOT / "scripts" / f"{name}.py")
            mods[name] = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mods[name])
        self.assertEqual(mods["etk_run"].FUTURE_SLACK, mods["discover"].FUTURE_SLACK)

    def test_exec_run_writes_into_the_given_run(self):
        first, _ = self.init()
        second, _ = self.init()
        self.assertNotEqual(first, second)
        r = self.etk("exec", "G3", "--type", "test", "--run", str(first), "--", "true")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.ledger(first)["gates"]["G3"]["commands"]), 1)
        self.assertEqual(self.ledger(second)["gates"]["G3"]["commands"], [])
        outside = self.dir / "elsewhere"
        outside.mkdir()
        self.assertEqual(self.etk("exec", "G3", "--run", str(outside), "--", "true").returncode, 2)


    def test_check_final_refuses_a_run_still_in_progress(self):
        run, _ = self.init("--kind", "build")
        self.assertEqual(self.check(run).returncode, 0)  # plain check is unchanged
        r = self.etk("check", "--final", str(run))
        self.assertEqual(r.returncode, 1)
        self.assertIn("IN_PROGRESS", r.stdout)
        led = self.ledger(run)
        led["outcome"] = "INCOMPLETE"
        self.write(run, led)
        self.assertEqual(self.etk("check", "--final", str(run)).returncode, 0)

    def test_close_ends_a_run_without_releasing_anything(self):
        run, _ = self.init("--kind", "ship")
        r = self.etk("close", "--outcome", "BLOCKED", "--reason", "user dropped the task", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        led = self.ledger(run)
        self.assertEqual((led["outcome"], led["phase"]), ("BLOCKED", "done"))
        self.assertIn("user dropped the task", " ".join(led["notes"]))
        self.assertEqual(led.get("actions", []), [])
        self.assertEqual(self.etk("check", "--final", str(run)).returncode, 0)
        # a second close, and a close that claims success, are refused
        self.assertEqual(self.etk("close", "--outcome", "BLOCKED", "--reason", "again", str(run)).returncode, 2)
        run2, _ = self.init()
        r = self.etk("close", "--outcome", "COMPLETE", str(run2))  # empty ledger: nothing supports COMPLETE
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.ledger(run2)["outcome"], "IN_PROGRESS")
        self.assertEqual(self.etk("close", "--outcome", "BLOCKED", str(run2)).returncode, 2)  # reason needed
        run3 = self.ship_run()
        led = self.ledger(run3)
        led["gates"]["G7"] = {"status": "NOT_APPLICABLE", "evidence": "user said leave it uncommitted", "commands": []}
        self.write(run3, led)
        r = self.etk("close", "--outcome", "COMPLETE", str(run3))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ledger(run3)["outcome"], "COMPLETE")
        self.assertEqual(self.etk("check", "--final", str(run3)).returncode, 0)

    def test_status_reports_a_stale_run_and_a_late_empty_ledger_warns(self):
        run, _ = self.init("--kind", "build")
        self.assertNotIn("STALE", self.etk("status", str(run)).stdout)
        led = self.ledger(run)
        led["last_seen"] = "2000-01-01T00:00:00"
        self.write(run, led)
        out = self.etk("status", str(run)).stdout
        self.assertIn("STALE", out)
        self.assertIn("run close", out)
        # review phase with every gate NOT_RUN: still exit 0, but warns that the ledger is behind
        led = self.ledger(run)
        led["last_seen"] = etk_run.now_iso()
        led["phase"] = "review"
        led["phase_history"].append({"phase": "review", "at": etk_run.now_iso()})
        self.write(run, led)
        r = self.check(run)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("behind the work", r.stdout)
        # a closed or finished-in-intake ledger gets no such warning
        run2, _ = self.init()
        self.assertNotIn("behind the work", self.check(run2).stdout)


    def test_complexity_is_independent_of_risk_and_self_review_needs_no_risk(self):
        run, led = self.init("--kind", "fix", "--complexity", "tiny", "--risk", "auth")
        self.assertEqual((led["complexity"], led["mode"], led["risk"]), ("tiny", "full", ["auth"]))
        self.assertEqual(self.etk("init", "x", "--complexity", "huge").returncode, 2)
        led["gates"]["G2"] = {"status": "PASS", "evidence": "self-review (tiny change), diff of 1 file / 6 lines",
                              "commands": []}
        self.write(run, led)
        r = self.check(run)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("independent code-reviewer", r.stdout)
        led["gates"]["G2"]["evidence"] = "Self review of the diff, 6 lines"
        self.write(run, led)
        self.assertIn("independent code-reviewer", self.check(run).stdout)
        led["gates"]["G2"]["evidence"] = "independent fresh code-reviewer read the diff: APPROVE, no findings"
        self.write(run, led)
        self.assertNotIn("independent code-reviewer", self.check(run).stdout)
        # tiny without risk may self-review; so may a ledger written before `complexity` existed
        run2, led2 = self.init("--kind", "fix", "--complexity", "tiny", "--risk", "none")
        led2["gates"]["G2"] = {"status": "PASS", "evidence": "self-review (tiny change), diff of 1 file / 6 lines",
                               "commands": []}
        self.write(run2, led2)
        self.assertNotIn("independent code-reviewer", self.check(run2).stdout)
        run3, led3 = self.init("--kind", "fix", "--risk", "auth")
        self.assertNotIn("complexity", led3)
        led3["gates"]["G2"] = {"status": "PASS", "evidence": "self-review of a small diff", "commands": []}
        self.write(run3, led3)
        self.assertNotIn("independent code-reviewer", self.check(run3).stdout)
        self.assertIn("Complexity:** tiny", self.etk("render", str(run)).stdout)


    def test_a_tiny_run_reaches_complete_with_the_cli_alone_when_exec_is_not_approved(self):
        run, _ = self.init("--kind", "ship", "--complexity", "tiny", "--risk", "none")
        E = self.etk
        self.assertEqual(E("ac", "set", "--id", "AC-1", "--text", "same SKU twice adds the quantity", "--status", "met",
                           "--evidence", "cart.test.js: adding SKU-1 twice gives quantity 2", str(run)).returncode, 0)
        # PASS without a recorded command is refused, and the message names the way out
        r = E("gate", "set", "G3", "--status", "PASS", "--evidence", "ran the suite directly", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertIn("command add", r.stderr)
        # a test run the Lead did directly: needs the output it saw, and only G3/G4
        self.assertEqual(E("command", "add", "G3", "G4", "--cmd", "npm test", "--exit", "0", "--tail", "", str(run)).returncode, 2)
        self.assertEqual(E("command", "add", "G5", "--cmd", "x", "--exit", "0", "--tail", "all ok here", str(run)).returncode, 2)
        r = E("command", "add", "G3", "G4", "--type", "test", "--cmd", "npm test", "--exit", "0",
              "--tail", "# pass 3  # fail 0", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        led = self.ledger(run)
        self.assertEqual([len(led["gates"][g]["commands"]) for g in ("G3", "G4")], [1, 1])
        self.assertEqual(led["gates"]["G3"]["commands"][0]["recorded_by"], "lead")
        r = E("gate", "set", "G1", "G2", "G3", "G4", "--status", "PASS", "--evidence",
              "self-review of a 6-line diff; npm test exit 0, 3 passed", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(E("gate", "set", "G5", "G7", "--status", "NOT_APPLICABLE", "--evidence",
                           "no UI touched; the user said to leave it uncommitted", str(run)).returncode, 0)
        self.assertEqual(E("gate", "set", "G6", "--status", "PASS", "--evidence",
                           "no secrets, input handling or dependencies touched", str(run)).returncode, 0)
        r = E("close", "--outcome", "COMPLETE", str(run))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = E("check", "--final", str(run))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("self-reported", r.stdout)  # honest: the exit code was typed, not run by exec
        # a failing self-reported run still blocks PASS
        run2, _ = self.init("--kind", "ship", "--complexity", "tiny", "--risk", "none")
        E("command", "add", "G3", "--cmd", "npm test", "--exit", "1", "--tail", "# fail 2", str(run2))
        self.assertEqual(E("gate", "set", "G3", "--status", "PASS", "--evidence", "tests are fine, honestly",
                           str(run2)).returncode, 2)


    def test_ready_refuses_a_release_resting_only_on_self_reported_tests(self):
        run, led = self.init("--kind", "ship")
        led = self.passing(led, g7=False)
        for g in ("G3", "G4"):
            for c in led["gates"][g]["commands"]:
                c["recorded_by"] = "lead"
        self.write(run, led)
        r = self.etk("ready", str(run))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("self-reported", r.stdout)
        self.assertEqual(self.etk("act", "--action", "commit", "--ref", "abc", "--exit", "0", str(run)).returncode, 2)
        # an unrelated exec run doesn't back a claim; the same command does. Hand-written records are unaffected
        for g in ("G3", "G4"):
            led["gates"][g]["commands"].append({"cmd": "true", "exit_code": 0, "type": "test", "recorded_by": "exec"})
        self.write(run, led)
        self.assertEqual(self.etk("ready", str(run)).returncode, 1)
        for g in ("G3", "G4"):
            led["gates"][g]["commands"] += [dict(c, recorded_by="exec", cmd=f"  {c['cmd']} ")
                                            for c in led["gates"][g]["commands"] if c.get("recorded_by") == "lead"]
        self.write(run, led)
        self.assertEqual(self.etk("ready", str(run)).returncode, 0)
        for g in ("G3", "G4"):
            for c in led["gates"][g]["commands"]:
                c.pop("recorded_by")
        self.write(run, led)
        self.assertEqual(self.etk("ready", str(run)).returncode, 0)

    def test_phase_prints_status_and_ac_set_takes_pairs(self):
        run, _ = self.init("--kind", "build")
        out = self.etk("phase", "implement", str(run)).stdout
        self.assertIn("phase: implement", out)
        self.assertIn("open findings", out)
        r = self.etk("ac", "set", "--id", "AC-1", "--text", "first criterion", "--id", "AC-2",
                     "--text", "second criterion", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([x["id"] for x in self.ledger(run)["acceptance_criteria"]], ["AC-1", "AC-2"])
        self.assertEqual(self.etk("ac", "set", "--id", "AC-1", "--id", "AC-2", "--status", "met", str(run)).returncode, 0)
        self.assertEqual({x["status"] for x in self.ledger(run)["acceptance_criteria"]}, {"met"})
        self.assertEqual(self.etk("ac", "set", "--id", "AC-3", "--id", "AC-4", "--text", "only one", str(run)).returncode, 2)


    def test_a_measured_failure_is_not_replaced_by_a_self_reported_pass(self):
        run, led = self.init("--kind", "build")
        led["gates"]["G3"]["commands"] = [{"cmd": "pytest", "exit_code": 1, "type": "test", "recorded_by": "exec"}]
        self.write(run, led)
        add = ["command", "add", "G3", "--type", "test", "--cmd", "pytest", "--exit", "0", "--tail", "42 passed"]
        self.assertEqual(self.etk(*add, str(run)).returncode, 0)
        sup = ["command", "supersede", "G3", "--index", "1", "--reason", "flaky, the rerun passed"]
        r = self.etk(*sup, str(run))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("`exec`", r.stderr)
        led = self.ledger(run)
        led["gates"]["G3"]["commands"].append({"cmd": "pytest", "exit_code": 0, "type": "test",
                                               "recorded_by": "nested-exec"})
        self.write(run, led)
        self.assertEqual(self.etk(*sup, str(run)).returncode, 2)
        led["gates"]["G3"]["commands"].append({"cmd": "pytest", "exit_code": 0, "type": "test", "recorded_by": "exec"})
        self.write(run, led)
        self.assertEqual(self.etk(*sup, str(run)).returncode, 0)

    def test_release_commands_say_when_another_run_is_also_active(self):
        first, _ = self.init("--kind", "ship")
        self.assertEqual(self.etk("init", "zz second task", "--kind", "ship").returncode, 0)
        r = self.etk("ready")
        self.assertIn(f"{first.name} is also active", r.stderr)
        self.assertNotIn("is also active", self.etk("ready", str(first)).stderr)


    # --- findings -------------------------------------------------------------------------

    FINDING = {"id": "R1-001", "severity": "high", "category": "correctness", "location": "src/total.ts:42",
               "evidence": "applyDiscount() runs before tax; returns 90.00", "expected": "total 99.00",
               "actual": "total is 90.00", "remediation": "tax the pre-discount subtotal", "status": "open",
               "hardening": {"layer": "test", "proposal": "table of discount x tax cases"}}

    def add_finding(self, run, *extra, **fields):
        base = {"severity": "low", "location": "https://example.com/cart", "evidence": "the loop never ends when n is 0",
                "expected": "stops", "actual": "hangs", "remediation": "guard n", **fields}
        return self.etk("finding", "add", *[x for k, v in base.items() for x in (f"--{k}", v)], *extra, str(run))

    def import_findings(self, run, items, *extra):
        f = self.dir / "findings.json"
        f.write_text(json.dumps(items))
        return self.etk("finding", "import", "--file", str(f), "--source-review", "reviewer", "--cycle", "0",
                        *extra, str(run))

    def test_finding_import_records_the_reviewers_list_with_its_source(self):
        run, _ = self.init()
        second = {k: v for k, v in self.FINDING.items() if k not in ("id", "hardening")}
        r = self.import_findings(run, [self.FINDING, {**second, "parent_finding": "R1-001"}])
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.ledger(run)["findings"]
        self.assertEqual([f["id"] for f in got], ["R1-001", "F2"])
        self.assertEqual({(f["source_review"], f["cycle"]) for f in got}, {("reviewer", 0)})
        self.assertEqual((got[0]["hardening"]["layer"], got[1]["parent_finding"]), ("test", "R1-001"))
        self.assertIn("| reviewer c0 | `src/total.ts:42` |", self.etk("render", str(run)).stdout)

    def test_finding_import_is_all_or_nothing(self):
        run, _ = self.init()
        good = {**self.FINDING, "id": "R1-009"}
        before = (run / "gates.json").read_text(encoding="utf-8")
        for bad in ({**self.FINDING, "severity": "huge"}, {**self.FINDING, "actual": "see review"},
                    {**self.FINDING, "evidence": "short"}, {**self.FINDING, "parent_finding": "NOPE"},
                    {**self.FINDING, "accepted_by_user": True}, {**self.FINDING, "location": 4},
                    {**self.FINDING, "hardening": {"layer": ["x"], "proposal": "y"}},
                    {**self.FINDING, "status": "wont_fix"}, good, "text", {"id": "R1-002"}):
            r = self.import_findings(run, [good, bad])
            self.assertEqual(r.returncode, 2, (bad, r.stdout))
            self.assertIn("nothing was imported", r.stderr, bad)
            self.assertNotIn("Traceback", r.stderr)
            self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        self.assertEqual(self.import_findings(run, {"findings": []}).returncode, 2)
        for args in (["--file", "missing.json", "--source-review", "r", "--cycle", "0"], ["--file", "x.json"]):
            self.assertEqual(self.etk("finding", "import", *args, str(run)).returncode, 2, args)
        self.assertEqual(self.import_findings(run, [good], "--severity", "low").returncode, 2)

    def test_finding_import_applies_a_re_reviews_statuses(self):
        run, _ = self.init()
        self.assertEqual(self.import_findings(run, [self.FINDING]).returncode, 0)
        new = {**self.FINDING, "id": "R2-001"}
        verified = {**self.FINDING, "status": "verified"}  # a reviewer may repeat the finding as it stands
        r = self.import_findings(run, [verified, new])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("status updated: R1-001 verified", r.stdout)
        got = self.ledger(run)["findings"]
        self.assertEqual([(f["id"], f["status"]) for f in got], [("R1-001", "verified"), ("R2-001", "open")])
        short = {"id": "R1-001", "status": "invalid", "resolution": "the cited line is never reached"}
        self.assertEqual(self.import_findings(run, [short]).returncode, 0)
        f = self.ledger(run)["findings"][0]
        self.assertEqual((f["status"], f["resolution"], f["actual"]),
                         ("invalid", short["resolution"], self.FINDING["actual"]))
        before = (run / "gates.json").read_text(encoding="utf-8")
        open_ = {"id": "R2-001", "status": "open"}
        for bad in ({**open_, "severity": "low"}, {**open_, "actual": "something else happens"},
                    {**open_, "parent_finding": "R1-001"}, {**open_, "hardening": {"layer": "prose", "proposal": "y"}},
                    {**open_, "accepted_by_user": True}, {"id": "R2-001"}, {**open_, "status": "done"},
                    {**open_, "status": "disputed"}):
            r = self.import_findings(run, [{**new, "id": "R3-001"}, bad])
            self.assertEqual(r.returncode, 2, (bad, r.stdout))
            self.assertIn("nothing was imported", r.stderr, bad)
            self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        self.assertEqual(self.import_findings(run, [open_, open_]).returncode, 2)  # one verdict per id
        self.assertNotIn("accepted_by_user", before)

    def test_finding_rejects_placeholders_and_unknown_parents_when_written(self):
        run, _ = self.init()
        for key in ("location", "expected", "actual", "remediation"):
            for text in ("see review", "See tech-writer report.", "see the tech-writer report for the details", "n/a", " "):
                r = self.add_finding(run, **{key: text})
                self.assertEqual(r.returncode, 2, (key, text, r.stdout))
        self.assertEqual(self.add_finding(run, "--parent-finding", "F9").returncode, 2)
        self.assertEqual(self.add_finding(run).returncode, 0)
        self.assertEqual(self.etk("finding", "update", "--id", "F1", "--actual", "see review", str(run)).returncode, 2)
        self.assertEqual(self.etk("finding", "update", "--id", "F1", "--parent-finding", "F1", str(run)).returncode, 2)
        self.assertEqual(self.add_finding(run, "--parent-finding", "F1").returncode, 0)
        # an old ledger that already holds a placeholder still passes check
        led = self.ledger(run)
        led["findings"][0]["actual"] = "see review"
        self.write(run, led)
        self.assertEqual(self.check(run).returncode, 0, self.check(run).stdout)

    def test_finding_warns_about_a_missing_path_or_a_future_cycle(self):
        run, _ = self.init()
        (self.dir / "here.py").write_text("x = 1\n")
        for location in ("here.py:1", "https://example.com/a/b.html", "checkout page, total row"):
            r = self.add_finding(run, location=location)
            self.assertEqual((r.returncode, r.stderr), (0, ""), location)
        r = self.add_finding(run, "--cycle", "2", location="gone/away.py:3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gone/away.py does not exist", r.stderr)
        self.assertIn("--cycle 2 is past the ledger's 0 cycle(s)", r.stderr)


    def test_spawns_get_ids_and_show_in_the_report(self):
        run, led = self.init()
        led["cycles"] = 2
        led["spawns"] = [{"role": "scout", "model": "haiku", "at": "2026-01-01T00:00:00"}]  # an older record
        self.write(run, led)
        self.assertEqual(self.etk("spawn", "--role", "developer", "--model", "sonnet", str(run)).returncode, 0)
        r = self.etk("spawn", "--role", "developer", "--model", "sonnet", "--cycle", "1", "--agent-id", "a42",
                     "--resumed", str(run))
        self.assertIn("spawn S3", r.stdout)
        got = self.ledger(run)["spawns"][1:]
        self.assertEqual([(x["id"], x["cycle"], x["resumed"], x.get("agent_id")) for x in got],
                         [("S2", 2, False, None), ("S3", 1, True, "a42")])
        out = self.etk("render", str(run)).stdout
        self.assertIn("| — | scout | haiku | — | — | no |", out)
        self.assertIn("| S3 | developer | sonnet | 1 | a42 | yes |", out)

    def test_an_approved_extension_moves_the_cycle_limit_everywhere(self):
        run, led = self.init("--max-cycles", "2")
        led.update(cycles=1, phase="review")
        self.write(run, led)
        out = self.etk("phase", "implement", str(run)).stdout
        self.assertIn("LAST CYCLE: 2/2", out)
        self.assertIn("LAST CYCLE: 2/2", self.etk("status", str(run)).stdout)
        r = self.etk("decide", "--id", "D1", "--level", "L3", "--question", "one more cycle?", "--status", "approved",
                     "--answer-quote", "yes, one more", "--extend-cycles", "3", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.etk("status", str(run)).stdout
        self.assertIn("cycle 2/3", out)
        self.assertNotIn("LAST CYCLE", out)
        self.assertIn("**Cycles:** 2/3", self.etk("render", str(run)).stdout)
        self.assertNotIn("exceeds max_cycles", self.check(run).stdout)
        led = self.ledger(run)
        led["cycles"] = 4
        self.write(run, led)
        self.assertIn("OVER THE CYCLE LIMIT: 4/3", self.etk("status", str(run)).stdout)
        self.assertIn("exceeds max_cycles=3", self.check(run).stdout)

    def test_a_planner_decision_keeps_its_source_and_tag(self):
        run, _ = self.init()
        r = self.etk("decide", "--id", "D3", "--level", "L2", "--question", "skip auth | for self-login?",
                     "--source", "planner", "--tag", "security", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.etk("decide", "--id", "D3", "--status", "approved", str(run)).returncode, 0)
        d = self.ledger(run)["decisions"][0]
        self.assertEqual((d["source"], d["tag"]), ("planner", "security"))
        self.assertIn("| D3 | L2 | approved | planner | security | skip auth \\| for self-login? |",
                      self.etk("render", str(run)).stdout)
        self.assertEqual(self.etk("decide", "--id", "D3", "--tag", "style", str(run)).returncode, 2)

    def test_note_add_appends_a_note(self):
        run, _ = self.init()
        self.assertEqual(self.etk("note", "add", "--text", "resumed after a crash", str(run)).returncode, 0)
        self.assertEqual(self.ledger(run)["notes"], ["resumed after a crash"])
        for text in ("ok", "x" * 2001):
            self.assertEqual(self.etk("note", "add", "--text", text, str(run)).returncode, 2)

    def test_a_successful_commit_needs_a_ref_git_knows(self):
        run = self.ship_run()
        self.auth_profile(run, "commit")
        act = ["act", "--action", "commit", "--exit"]
        for ref in ([], ["--ref", " "], ["--ref", "deadbeef"], ["--ref", "--all"], ["--ref=--all"]):
            r = self.etk(*act, "0", *ref, str(run))
            self.assertEqual(r.returncode, 2, (ref, r.stdout))
        self.assertEqual(self.ledger(run)["actions"], [])
        self.assertEqual(self.etk(*act, "1", str(run)).returncode, 0)  # a commit a hook rejected
        head = git(self.dir, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.etk(*act, "0", "--ref", head[:8], str(run)).returncode, 0)
        self.assertEqual(self.ledger(run)["actions"][-1]["ref"], head)
        r = self.etk(*act, "0", "--ref", "gone123", "--force-record", str(run))  # a past event, e.g. rebased away
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["actions"][-1]["ref"], "gone123")

    def test_checking_a_commit_ref_starts_no_configured_program(self):
        run = self.ship_run()
        self.auth_profile(run, "commit")
        (self.dir / "tracked.txt").write_text("x\n")
        git(self.dir, "add", "tracked.txt")
        marker = self.dir / "fsmonitor-ran"
        hook = self.dir / "fsmonitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
        git(self.dir, "config", "core.fsmonitor", str(hook))
        for ref, code in ((":tracked.txt", 2), ("HEAD:tracked.txt", 2), (":/init", 2), ("HEAD", 0)):
            r = self.etk("act", "--action", "commit", "--exit", "0", "--ref", ref, str(run))
            self.assertEqual(r.returncode, code, (ref, r.stdout + r.stderr))
            self.assertFalse(marker.exists(), ref)

    def test_an_opened_pr_needs_its_url_and_base(self):
        run = self.ship_run()
        r = self.etk("authorize", "--action", "pr", "--source", "prompt", "--quote", "open the PR", str(run))
        self.assertEqual(r.returncode, 0, r.stderr)
        act = ["act", "--action", "pr", "--target", "feat", "--exit"]
        url = ["--url", "https://example.com/pr/1"]
        for extra, missing in (([], "--url and --base"), (url, "--base"), (["--base", "main"], "--url"),
                               ([*url, "--base", "  "], "--base")):
            r = self.etk(*act, "0", *extra, str(run))
            self.assertEqual(r.returncode, 2, (extra, r.stdout))
            self.assertIn(f"needs {missing}", r.stderr)
        self.assertEqual(self.etk(*act, "1", str(run)).returncode, 0)
        self.assertEqual(self.etk(*act, "0", *url, "--base", "main", str(run)).returncode, 0)
        self.assertEqual(self.etk(*act, "0", "--force-record", str(run)).returncode, 0)

    def test_run_flag_is_an_alias_for_the_run_directory(self):
        first, _ = self.init("--kind", "build")
        self.assertEqual(self.etk("init", "zz newer task").returncode, 0)
        for cmd in (["status"], ["render"], ["check"], ["phase", "plan"], ["note", "add", "--text", "kept here"],
                    ["ac", "set", "--id", "AC-1", "--text", "first criterion"],
                    ["gate", "set", "G2", "--status", "BLOCKED", "--evidence", "no reviewer available"],
                    ["spawn", "--role", "scout", "--model", "haiku"]):
            r = self.etk(*cmd, "--run", str(first))
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))
        led = self.ledger(first)
        self.assertEqual((led["phase"], led["notes"], len(led["spawns"])), ("plan", ["kept here"], 1))
        r = self.etk("status", "--run", str(first), str(first))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("once", r.stderr)

    def test_phase_history_carries_the_cycle_and_render_shows_it(self):
        run, led = self.init()
        self.assertEqual(led["phase_history"][0]["cycle"], 0)
        for phase in ("implement", "review", "implement"):
            self.assertEqual(self.etk("phase", phase, str(run)).returncode, 0)
        self.assertEqual(self.etk("close", "--outcome", "BLOCKED", "--reason", "waiting", str(run)).returncode, 0)
        self.assertEqual([h["cycle"] for h in self.ledger(run)["phase_history"]], [0, 0, 0, 1, 1])
        out = self.etk("render", str(run)).stdout
        self.assertIn("- review · cycle 0 · ", out)
        self.assertIn("- implement · cycle 1 · ", out)
        led = self.ledger(run)
        led["phase_history"] = [{"phase": "intake", "at": "2026-01-01T00:00:00"}]  # an older ledger
        self.write(run, led)
        self.assertIn("- intake · cycle — · 2026-01-01T00:00:00", self.etk("render", str(run)).stdout)

if __name__ == "__main__":
    unittest.main()
