"""Ledger version 3: signed writes, evidence bound to the code, exec beside other writes, run selection,
robustness, and the calls that save the Lead a step."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ledger_evidence import OK, RED, Base
from test_ledger_release import ETK, KEY_FILE, etk_run, git, sh, store
from support import WINDOWS

PY = sys.executable


def py(code: str) -> list[str]:
    return [PY, "-c", code]


class Signed(Base):
    def tamper(self, change):
        """Edit the ledger the way a script would: no signature."""
        led = self.ledger()
        change(led)
        (self.run_dir / "gates.json").write_text(json.dumps(led), encoding="utf-8")


class TrailingRunTests(Base):
    """The run directory may come last, after options, whatever argparse's patch level does with it."""

    def test_every_subcommand_takes_the_run_last(self):
        self.init("--kind", "ship")
        run = str(self.run_dir)
        for args in (("note", "add", "--text", "resumed after a crash", run),
                     ("followup", "add", "--text", "also add Crisp support", run),
                     ("ac", "set", "--id", "AC-1", "--text", "a is two", run),
                     ("gate", "set", "G2", "G6", "--status", "PASS", "--evidence", "checked the diff and the output", run),
                     ("finding", "add", "--severity", "low", "--location", "app.py:1", "--evidence",
                      "the value is hard-coded here", "--expected", "a setting", "--actual", "a constant",
                      "--remediation", "read it from config", run),
                     ("command", "add", "G3", "--type", "test", "--cmd", "npm test", "--exit", "0", "--tail",
                      "3 passed", run),
                     ("baseline", "record", "--ref", "HEAD", "--cmd", "npm test", run, "--failed", "t1"),
                     ("spawn", "--role", "code-reviewer", "--model", "opus", run),
                     ("decide", "--id", "D1", "--level", "L1", "--question", "which cache?", run),
                     ("phase", "plan", run), ("status", run), ("check", run), ("render", run)):
            self.ok(*args)
        led = self.ledger()
        self.assertEqual(len(led["notes"]), 1)
        self.assertEqual(led["acceptance_criteria"][0]["text"], "a is two")
        self.assertEqual(led["gates"]["G6"]["status"], "PASS")

    def test_the_run_may_also_come_before_the_options_or_as_run(self):
        self.init()
        self.ok("note", "add", str(self.run_dir), "--text", "first note here")
        self.ok("note", "add", "--run", str(self.run_dir), "--text", "second note here")
        r = self.etk("note", "add", "--text", "third note here", "--run", str(self.run_dir), str(self.run_dir))
        self.assertEqual(r.returncode, 2)
        self.assertEqual(len(self.ledger()["notes"]), 2)

    def test_pull_run_path_leaves_option_values_alone(self):
        import argparse
        ap = argparse.ArgumentParser()
        sub = ap.add_subparsers()
        g = sub.add_parser("gate")
        g.add_argument("op")
        g.add_argument("gate", nargs="+")
        g.add_argument("--status")
        g.add_argument("--evidence")
        g.add_argument("path", nargs="?")
        self.assertEqual(etk_run.pull_run_path(g, ["set", "G2", "G6", "--status", "PASS", "--evidence", "x y", "R"]),
                         (["set", "G2", "G6", "--status", "PASS", "--evidence", "x y"], "R"))
        self.assertEqual(etk_run.pull_run_path(g, ["set", "G2", "--evidence", "R"]), (["set", "G2", "--evidence", "R"], None))


class SignatureTests(Signed):
    def test_init_signs_a_version_3_ledger(self):
        led = self.init()
        self.assertEqual(led["ledger_version"], 3)
        self.assertEqual(led["mac"], etk_run.compute_mac(led, KEY_FILE.read_bytes()))
        self.ok("check")

    def test_a_script_that_passes_the_gates_is_caught(self):
        self.init("--kind", "ship")

        def forge(led):
            for g in led["gates"].values():
                g.update(status="PASS", evidence="all checks passed, honestly")
            led["authorizations"].append({"action": "push", "source": "prompt", "quote": "push it", "target": ""})
        self.tamper(forge)
        for args in (("ready",), ("preflight", "--action", "push"), ("note", "add", "--text", "carry on please"),
                     ("phase", "test"), ("close", "--outcome", "BLOCKED", "--reason", "stuck on it"),
                     ("act", "--action", "push", "--exit", "0"), ("exec", "G3", "--", *OK)):
            r = self.etk(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("ledger was changed outside etk", r.stderr, args)
            self.assertIn("etk.sh run init", r.stderr, args)
            self.assertNotIn("Traceback", r.stderr)
        for args in (("check",), ("render",), ("status",)):
            r = self.etk(*args)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn("TAMPERED", r.stdout, args)

    def test_a_missing_key_is_refused_and_a_key_inside_the_repo_too(self):
        self.init()
        with tempfile.TemporaryDirectory() as other:
            env = {**os.environ, "ETK_KEY_FILE": str(Path(other) / "k")}
            r = subprocess.run([PY, str(ETK), "note", "add", "--text", "a note to keep"], cwd=self.dir, env=env,
                               capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(r.returncode, 2)
            self.assertIn("missing", r.stderr)
            self.assertFalse((Path(other) / "k").exists())  # only init makes a key
        env = {**os.environ, "ETK_KEY_FILE": str(self.dir / "keys" / "ledger.key")}
        r = subprocess.run([PY, str(ETK), "init", "x"], cwd=self.dir, env=env, capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("inside the repository", r.stderr)
        self.assertFalse((self.dir / "keys" / "ledger.key").exists())

    def test_init_creates_the_key_once(self):
        with tempfile.TemporaryDirectory() as other:
            key = Path(other) / "sub" / "ledger.key"
            env = {**os.environ, "ETK_KEY_FILE": str(key)}
            for _ in range(2):
                r = subprocess.run([PY, str(ETK), "init", "x"], cwd=self.dir, env=env, capture_output=True, text=True,
                                   encoding="utf-8", timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr)
                if _ == 0:
                    first = key.read_bytes()
            self.assertEqual(len(first), 32)
            self.assertEqual(key.read_bytes(), first)
            if not WINDOWS:
                self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    def test_older_ledgers_work_with_a_warning_and_a_downgrade_is_caught(self):
        self.init()
        self.tamper(lambda led: (led.pop("ledger_version"), led.pop("mac")))
        r = self.etk("check")
        self.assertIn("TAMPERED", r.stdout)  # created signed: rewriting it as version 1 doesn't help
        self.assertIn("older, unsigned version", r.stdout)
        self.edit(lambda led: led.update(ledger_version=2))  # store() forgets the run was created signed
        r = self.ok("note", "add", "--text", "an old run, still fine")
        self.assertIn("unsigned ledger (older version)", r.stderr)
        self.assertNotIn("mac", self.ledger())
        self.assertEqual(self.ok("check").returncode, 0)

    def test_a_background_process_editing_after_exec_is_caught(self):
        self.init()
        writer = ("import json, sys, time; time.sleep(1.5); p = sys.argv[1]; l = json.load(open(p, encoding='utf-8')); "
                  "l['outcome'] = 'COMPLETE'; open(p, 'w', encoding='utf-8').write(json.dumps(l))")
        late = (f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {writer!r}, "
                f"{str(self.run_dir / 'gates.json')!r}], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, "
                "stdin=subprocess.DEVNULL)")
        self.assertEqual(self.run_exec("G3", py(late)).returncode, 0)
        self.ok("note", "add", "--text", "right after the exec")
        for _ in range(100):  # until the background process has written
            if self.ledger().get("outcome") == "COMPLETE":
                break
            time.sleep(0.1)
        r = self.etk("note", "add", "--text", "a while after the exec")
        self.assertEqual(r.returncode, 2)
        self.assertIn("changed outside etk", r.stderr)


class ReviewFindingTests(Signed):
    """Security reviews S1-3, S2-3 (unsigned ledgers) and S1-4 (nested exec)."""

    def forged(self, ledger_from: dict) -> dict:
        """A version 2 ledger written by hand (no key) with every gate passing."""
        led = json.loads(json.dumps(ledger_from))
        for g in led["gates"].values():
            g.update(status="PASS", evidence="all checks passed, honestly", commands=[])
        for g in ("G3", "G4"):
            led["gates"][g]["commands"] = [{"cmd": "npm test", "exit_code": 0, "type": "test", "recorded_by": "exec"}]
        led["gates"]["G7"] = {"status": "NOT_RUN", "evidence": "", "commands": []}
        led["acceptance_criteria"] = [{"id": "AC-1", "text": "x", "status": "met"}]
        led["authorizations"] = [{"action": "push", "source": "prompt", "quote": "push it", "target": "",
                                  "granted_at": "2000-01-01T00:00:00"}]
        led["ledger_version"] = 2
        led.pop("mac", None)
        return led

    def planted(self, name: str) -> Path:
        """The forged ledger in a fresh run dir, after a real run made sure the key exists."""
        led = self.forged(self.init("--kind", "ship"))
        run = self.dir / ".etk" / "runs" / name
        run.mkdir()
        (run / "gates.json").write_text(json.dumps(led), encoding="utf-8")
        return run

    def refused_release(self, run: Path, env=None, why="unsigned ledger that wasn't in this repository"):
        for args in (("ready", str(run)), ("preflight", "--action", "push", str(run)),
                     ("act", "--action", "push", "--exit", "0", str(run)),
                     ("close", "--outcome", "BLOCKED", "--reason", "nothing to do here", str(run))):
            r = subprocess.run([PY, str(ETK), *args], cwd=self.dir, capture_output=True, text=True, encoding="utf-8",
                               timeout=30, env=env)
            self.assertEqual(r.returncode, 2, (args, r.stdout, r.stderr))
            self.assertIn(why, r.stderr, args)

    def test_a_hand_written_unsigned_ledger_in_a_new_run_cannot_release(self):
        import datetime as dt
        run = self.planted(dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-x")
        self.refused_release(run)
        self.ok("note", "add", "--text", "notes still work on it", str(run))  # only release steps refuse
        self.assertIn("unsigned ledger (older version)", self.ok("check", str(run)).stderr)

    def test_an_old_name_on_a_fresh_dir_proves_nothing(self):
        self.refused_release(self.planted("20200101-000000-dated-back"))

    def test_a_dir_made_before_the_key_and_renamed_in_is_refused(self):
        with tempfile.TemporaryDirectory() as keys:
            env = {**os.environ, "ETK_KEY_FILE": str(Path(keys) / "ledger.key")}
            early = self.dir / "made-early"  # exists before the key, outside .etk/runs
            early.mkdir()
            r = subprocess.run([PY, str(ETK), "init", "real run"], cwd=self.dir, env=env, capture_output=True,
                               text=True, encoding="utf-8", timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.run_dir = Path(r.stdout.strip())
            (early / "gates.json").write_text(json.dumps(self.forged(self.ledger())), encoding="utf-8")
            renamed = self.dir / ".etk" / "runs" / "20200101-000001-b"
            early.rename(renamed)
            self.refused_release(renamed, env)

    def test_a_run_that_existed_when_the_key_was_made_still_works_until_it_changes(self):
        with tempfile.TemporaryDirectory() as keys:
            env = {**os.environ, "ETK_KEY_FILE": str(Path(keys) / "ledger.key")}
            old = self.dir / ".etk" / "runs" / "20200101-000000-old"
            old.mkdir(parents=True)
            led = self.forged({"gates": {g: {} for g in etk_run.GATES}, "kind": "ship", "task": "old",
                               "outcome": "IN_PROGRESS", "mode": "lean", "risk": []})
            (old / "gates.json").write_text(json.dumps(led), encoding="utf-8")
            run = lambda *args: subprocess.run([PY, str(ETK), *args], cwd=self.dir, env=env, capture_output=True,
                                               text=True, encoding="utf-8", timeout=30)
            r = run("init", "the first signed run")  # makes the key and lists the old run
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((Path(keys) / "ledger.key.legacy").is_file())
            r = run("ready", str(old))
            self.assertNotIn("wasn't in this repository", r.stderr)
            self.assertIn("unsigned ledger", r.stderr)
            self.assertNotEqual(r.returncode, 2, r.stdout + r.stderr)
            led["acceptance_criteria"][0]["text"] = "changed since"
            (old / "gates.json").write_text(json.dumps(led), encoding="utf-8")
            self.refused_release(old, env)
            # a list whose signature fails lists nothing
            (old / "gates.json").write_text(json.dumps(self.forged(led)), encoding="utf-8")
            legacy = Path(keys) / "ledger.key.legacy"
            body = json.loads(legacy.read_text(encoding="utf-8"))
            body["runs"].append({"path": "x", "sha256": "y"})
            legacy.write_text(json.dumps(body), encoding="utf-8")
            self.refused_release(old, env)

    def test_a_listed_ledger_swapped_in_after_the_read_does_not_vouch_for_the_one_read(self):
        """S3-11: `ready` parses a forged ledger, then the listed one is put back before the legacy check; the
        digest must be of the bytes parsed, not a second read. Deterministic: the swap runs right after load()."""
        with tempfile.TemporaryDirectory() as keys:
            env = {**os.environ, "ETK_KEY_FILE": str(Path(keys) / "ledger.key")}
            old = self.dir / ".etk" / "runs" / "20200101-000000-old"
            old.mkdir(parents=True)
            listed = json.dumps({"gates": {g: {"status": "NOT_RUN", "evidence": "", "commands": []}
                                           for g in etk_run.GATES}, "kind": "ship", "task": "old",
                                 "outcome": "IN_PROGRESS", "mode": "lean", "risk": []}).encode()
            (old / "gates.json").write_bytes(listed)
            r = subprocess.run([PY, str(ETK), "init", "the first signed run"], cwd=self.dir, env=env,
                               capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)  # makes the key and lists the old run, as it is
            forged = self.forged(json.loads(listed))
            (old / "gates.json").write_text(json.dumps(forged), encoding="utf-8")
            driver = (
                "import sys\n"
                f"sys.path.insert(0, {str(ETK.parent)!r})\n"
                "import etk_run\n"
                "from pathlib import Path\n"
                "real, back = etk_run.load, bytes.fromhex(sys.argv[2])\n"
                "def load(p):\n"
                "    led = real(p)\n"
                "    Path(p).write_bytes(back)  # the listed ledger is back\n"
                "    return led\n"
                "etk_run.load = load\n"
                "sys.argv = ['etk_run.py', 'ready', sys.argv[1]]\n"
                "sys.exit(etk_run.main())\n")
            for action in (None, "push"):
                (old / "gates.json").write_text(json.dumps(forged), encoding="utf-8")
                args = ["-c", driver, str(old), listed.hex()]
                if action:
                    args[-3:] = [driver.replace("'ready', sys.argv[1]", "'preflight', '--action', 'push', "
                                                "sys.argv[1]"), str(old), listed.hex()]
                r = subprocess.run([PY, *args], cwd=self.dir, env=env, capture_output=True, text=True,
                                   encoding="utf-8", timeout=30)
                self.assertEqual(r.returncode, 2, (action, r.stdout, r.stderr))
                self.assertNotIn("READY", r.stdout.replace("NOT READY", ""))
                self.assertIn("wasn't in this repository", r.stderr)

    def test_an_exec_started_by_the_command_under_test_is_nested(self):
        self.init()
        inner = (f"import subprocess, sys; sys.exit(subprocess.run([sys.executable, {str(ETK)!r}, 'exec', 'G3', '--', "
                 f"sys.executable, '-c', 'print(1)']).returncode)")
        r = self.run_exec("G4", py(inner))
        self.assertEqual(r.returncode, 0, r.stderr)
        led = self.ledger()
        g3 = led["gates"]["G3"]["commands"]
        self.assertEqual([c["recorded_by"] for c in g3], ["nested-exec"])
        self.assertTrue(g3[0]["nested_in"].endswith(":G4"))
        self.assertEqual(led["gates"]["G4"]["commands"][0]["recorded_by"], "exec")
        self.assertIn("not weak", self.refused("gate", "set", "G3", "--status", "PASS", "--evidence",
                                               "the nested run passed fine"))


class EvidenceTests(Base):
    def test_exec_records_when_how_long_and_against_what(self):
        self.init()
        self.assertEqual(self.run_exec("G3").returncode, 0)
        c = self.ledger()["gates"]["G3"]["commands"][0]
        self.assertTrue(c["at"].endswith("+00:00"), c["at"])
        self.assertIsInstance(c["duration_s"], float)
        self.assertEqual(c["head"], self.sha())
        self.assertRegex(c["tree"], r"^[0-9a-f]{40,64}$")
        self.assertNotIn("tree_after", c)
        self.ok("command", "add", "G4", "--type", "test", "--cmd", "npm test", "--exit", "0", "--tail", "3 passed")
        self.assertIn("at", self.ledger()["gates"]["G4"]["commands"][0])

    def test_ready_refuses_when_the_code_changed_after_the_tests(self):
        self.settled()
        self.ok("ready")
        tree = self.ledger()["gates"]["G4"]["commands"][-1]["tree"]
        git(self.dir, "add", "app.py")
        git(self.dir, "commit", "-q", "-m", "a is two")  # same content committed: still the tested code
        self.ok("ready")
        self.assertEqual(etk_run.work_tree_id.__name__, "work_tree_id")
        (self.dir / "app.py").write_text("a = 3\n")
        r = self.etk("ready")
        self.assertEqual(r.returncode, 1)
        self.assertIn("code changed since the tests ran", r.stdout)
        self.ok("authorize", "--action", "push", "--source", "prompt", "--quote", "push it")
        r = self.etk("preflight", "--action", "push")
        self.assertIn("code changed since the tests ran", r.stdout)
        (self.dir / "app.py").write_text("a = 2\n")
        self.ok("ready")
        self.assertEqual(self.run_exec("G4").returncode, 0)
        self.assertEqual(self.ledger()["gates"]["G4"]["commands"][-1]["tree"], tree)

    def test_an_untracked_file_counts_and_etk_files_do_not(self):
        self.settled()
        (self.dir / ".etk" / "scratch.txt").write_text("etk's own")
        self.ok("ready")
        (self.dir / "new_module.py").write_text("b = 1\n")
        self.assertEqual(self.etk("ready").returncode, 1)


class ConcurrentExecTests(Base):
    def test_a_finding_added_during_exec_survives(self):
        self.init()
        add = (f"import subprocess, sys; r = subprocess.run([sys.executable, {str(ETK)!r}, 'finding', 'add', "
               "'--severity', 'low', '--location', 'app.py:1', '--evidence', 'the value is hard-coded', "
               "'--expected', 'a setting', '--actual', 'a constant', '--remediation', 'read config']); "
               "sys.exit(r.returncode)")
        r = self.run_exec("G3", py(add))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("DISCARDED", r.stderr)
        led = self.ledger()
        self.assertEqual([f["id"] for f in led["findings"]], ["F1"])
        self.assertEqual(led["gates"]["G3"]["commands"][0]["recorded_by"], "exec")

    def test_two_parallel_execs_both_stay_exec(self):
        self.init()
        slow = py("import time; time.sleep(2); print('1 passed')")
        procs = [subprocess.Popen([PY, str(ETK), "exec", g, "--", *slow], cwd=self.dir, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8") for g in ("G3", "G3", "G4")]
        time.sleep(1)
        running = self.ok("status").stdout
        self.assertEqual(running.count("running: "), 3, running)
        for p in procs:
            out, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
        led = self.ledger()
        self.assertEqual([c["recorded_by"] for c in led["gates"]["G3"]["commands"]], ["exec", "exec"])
        self.assertEqual([c["recorded_by"] for c in led["gates"]["G4"]["commands"]], ["exec"])
        self.assertEqual(list(self.run_dir.glob(".exec.*.running")), [])

    def test_an_unsigned_edit_during_exec_is_discarded_loudly(self):
        self.init()
        forge = (f"import json; p = {str(self.run_dir / 'gates.json')!r}; l = json.load(open(p, encoding='utf-8')); "
                 "l['outcome'] = 'COMPLETE'; l['gates']['G3']['commands'].append({'cmd': 'pytest', 'exit_code': 0, "
                 "'type': 'test', 'recorded_by': 'exec'}); open(p, 'w', encoding='utf-8').write(json.dumps(l))")
        r = self.run_exec("G3", py(forge))
        self.assertEqual(r.returncode, 0)
        self.assertIn("DISCARDED", r.stderr)
        led = self.ledger()
        self.assertEqual(led["outcome"], "IN_PROGRESS")
        self.assertEqual(len(led["gates"]["G3"]["commands"]), 1)
        self.ok("check")


class ExecIoTests(Base):
    def test_output_streams_before_the_command_ends(self):
        self.init()
        p = subprocess.Popen([PY, str(ETK), "exec", "G3", "--", *py("import time; print('first'); time.sleep(4); "
                                                                       "print('second')")],
                             cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             encoding="utf-8")
        start = time.monotonic()
        first = p.stdout.readline()
        self.assertEqual(first.strip(), "first")
        self.assertLess(time.monotonic() - start, 3.5)
        p.communicate(timeout=60)

    def test_stdin_is_closed_and_via_is_kept(self):
        self.init()
        r = self.etk("exec", "G3", "--via", "profile:test", "--", *py("import sys; print(repr(sys.stdin.read()))"))
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.ledger()["gates"]["G3"]["commands"][0]
        self.assertEqual((c["last_line"], c["via"], c["recorded_by"]), ("''", "profile:test", "exec"))

    def test_one_run_records_in_several_gates(self):
        self.init()
        r = self.etk("exec", "G3", "G4", "--type", "test", "--via", "profile:test", "--", *OK)
        self.assertEqual(r.returncode, 0, r.stderr)
        led = self.ledger()
        g3, g4 = led["gates"]["G3"]["commands"], led["gates"]["G4"]["commands"]
        self.assertEqual((len(g3), len(g4)), (1, 1))
        self.assertEqual(g3[0], g4[0])
        self.assertEqual(self.etk("exec", "G3", "G9", "--", *OK).returncode, 2)

    def test_a_timeout_kills_the_tree_and_records_124(self):
        self.init()
        tree = ("import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                "print('waiting'); time.sleep(60)")
        start = time.monotonic()
        r = self.etk("exec", "G3", "--timeout", "3s", "--", *py(tree))
        self.assertLess(time.monotonic() - start, 25)
        self.assertEqual(r.returncode, 124)
        c = self.ledger()["gates"]["G3"]["commands"][0]
        self.assertEqual((c["exit_code"], c["timed_out"]), (124, True))
        self.assertEqual(self.etk("exec", "G3", "--timeout", "soon", "--", *OK).returncode, 2)

    def test_an_exit_code_out_of_range_returns_1_and_records_the_real_one(self):
        self.init()
        r = self.run_exec("G3", RED)
        self.assertEqual(r.returncode, 1)
        if WINDOWS:  # POSIX truncates the code to 8 bits itself
            r = self.run_exec("G3", py("import os; os._exit(300)"))
            self.assertEqual(r.returncode, 1)
            self.assertEqual(self.ledger()["gates"]["G3"]["commands"][-1]["exit_code"], 300)


class RunSelectionTests(Base):
    def test_commands_use_the_current_run(self):
        self.init(task="first task")
        first = self.run_dir
        self.init(task="second task")
        self.assertEqual((self.dir / ".etk" / "current").read_text(encoding="utf-8").strip(), self.run_dir.name)
        (self.dir / ".etk" / "current").write_text(first.name + "\n")
        self.assertEqual(Path(self.ok("latest").stdout.strip()), first)
        self.ok("note", "add", "--text", "for the first run")
        self.assertEqual(len(json.loads((first / "gates.json").read_text(encoding="utf-8"))["notes"]), 1)
        (self.dir / ".etk" / "current").write_text("../../elsewhere\n")
        self.assertEqual(Path(self.ok("latest").stdout.strip()), self.run_dir)  # back to the newest

    def test_a_run_dated_more_than_ten_minutes_ahead_is_skipped(self):
        self.init()
        import datetime as dt
        ahead = (dt.datetime.now() + dt.timedelta(hours=1)).strftime("%Y%m%d-%H%M%S")
        planted = self.dir / ".etk" / "runs" / f"{ahead}-planted"
        planted.mkdir()
        store(planted / "gates.json", self.ledger())
        (self.dir / ".etk" / "current").unlink()
        self.assertEqual(Path(self.ok("latest").stdout.strip()), self.run_dir)

    def test_a_ledger_path_must_be_exactly_a_runs_gates_json(self):
        self.init()
        deeper = self.run_dir / "sub"
        deeper.mkdir()
        store(deeper / "gates.json", self.ledger())
        self.assertIn("not inside", self.etk("check", str(deeper)).stderr)
        self.ok("check", str(self.run_dir / "gates.json"))

    @unittest.skipUnless(WINDOWS, "junctions are a Windows thing")
    def test_a_junction_is_treated_like_a_symlink(self):
        self.init()
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        store(outside / "gates.json", self.ledger())
        link = self.dir / ".etk" / "runs" / (self.run_dir.name[:15] + "-zzz")
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
        if r.returncode != 0:
            self.skipTest("mklink /J failed")
        (self.dir / ".etk" / "current").write_text(link.name)
        self.assertEqual(Path(self.ok("latest").stdout.strip()), self.run_dir)
        self.assertEqual(self.etk("check", str(link)).returncode, 2)

    def test_latest_without_a_run_says_so(self):
        r = self.etk("latest")
        self.assertEqual(r.returncode, 1)
        self.assertIn("etk.sh run init", r.stderr)
        r = self.etk("note", "add", "--text", "nothing to add to")
        self.assertEqual(r.returncode, 1)
        self.assertIn("etk.sh run init", r.stderr)


class RobustnessTests(Base):
    def test_config_and_import_files_may_carry_a_bom(self):
        cfg = self.dir / ".claude"
        cfg.mkdir()
        (cfg / "engineering-team.json").write_text('{"max_cycles": 5}', encoding="utf-8-sig")
        self.assertEqual(self.init()["max_cycles"], 5)
        f = self.dir / "findings.json"
        f.write_text(json.dumps([{"severity": "low", "location": "app.py:1", "evidence": "hard-coded value here",
                                  "expected": "a setting", "actual": "a constant", "remediation": "read config"}]),
                     encoding="utf-8-sig")
        self.ok("finding", "import", "--file", str(f), "--source-review", "R1", "--cycle", "0")
        self.assertEqual(len(self.ledger()["findings"]), 1)

    def test_a_bad_max_cycles_is_ignored_with_a_warning(self):
        cfg = self.dir / ".claude"
        cfg.mkdir()
        for bad in ('"5"', "0", "11", "true", "2.5"):
            (cfg / "engineering-team.json").write_text('{"max_cycles": %s}' % bad, encoding="utf-8")
            r = self.ok("init", "x")
            self.assertIn("max_cycles", r.stderr, bad)
            self.assertEqual(json.loads((Path(r.stdout.strip()) / "gates.json").read_text(encoding="utf-8"))["max_cycles"], 3)

    def test_git_location_variables_are_ignored(self):
        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other, True)
        git(other, "init", "-q")
        env = {**os.environ, "GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
               "GIT_INDEX_FILE": str(other / ".git" / "index")}
        r = subprocess.run([PY, str(ETK), "init", "x"], cwd=self.dir, env=env, capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(Path(r.stdout.strip()).is_relative_to(self.dir.resolve()) or str(self.dir) in r.stdout)
        self.run_dir = Path(r.stdout.strip())
        r = subprocess.run([PY, str(ETK), "exec", "G3", "--", *OK], cwd=self.dir, env=env, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger()["gates"]["G3"]["commands"][0]["head"], self.sha())

    def test_messages_name_the_launcher_and_outside_git_init_warns(self):
        r = self.etk("note", "add")
        self.assertIn("etk.sh run", r.stderr)
        self.assertNotIn("etk_run", r.stderr)
        plain = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, plain, True)
        r = sh([PY, str(ETK), "init", "x"], plain)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not inside a git work tree", r.stderr)

    @unittest.skipUnless(WINDOWS, "only Windows refuses to replace a file another program has open")
    def test_a_locked_ledger_is_a_clean_refusal(self):
        self.init()
        held = subprocess.Popen([PY, "-c", "import ctypes, sys, time; k = ctypes.windll.kernel32; "
                                 "h = k.CreateFileW(sys.argv[1], 0x80000000, 1, None, 3, 0, None); "
                                 "print(h, flush=True); time.sleep(8)", str(self.run_dir / "gates.json")],
                                stdout=subprocess.PIPE, text=True)
        held.stdout.readline()
        start = time.monotonic()
        r = self.etk("note", "add", "--text", "while the ledger is locked")
        held.kill()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertGreater(time.monotonic() - start, 4)


class SaveSignedTests(Base):
    def test_save_signed_writes_what_etk_accepts(self):
        self.init()
        led = self.ledger()
        led["notes"] = ["written by a tool"]
        etk_run.save_signed(self.run_dir / "gates.json", led)
        self.ok("check")
        raw = json.loads((self.run_dir / "gates.json").read_text(encoding="utf-8"))
        raw["notes"].append("by hand")
        (self.run_dir / "gates.json").write_text(json.dumps(raw), encoding="utf-8")
        self.assertIn("TAMPERED", self.etk("check").stdout)
        etk_run.sign_ledger(self.run_dir / "gates.json")
        self.ok("check")


class CommandComparisonTests(unittest.TestCase):
    def test_a_typed_windows_path_matches_execs_quoting(self):
        if WINDOWS:
            typed, ran = r"C:\Tools\Python\python.exe -m unittest", shlex.join([r"c:\tools\python\PYTHON.EXE", "-m", "unittest"])
            self.assertEqual(etk_run.same_command(typed), etk_run.same_command(ran))
            self.assertEqual(etk_run.same_command(r'"C:\Program Files\py.exe" -m x'),
                             etk_run.same_command(shlex.join([r"C:\Program Files\py.exe", "-m", "x"])))
            self.assertNotEqual(etk_run.same_command("npm test -- A"), etk_run.same_command("npm test -- a"))
        else:
            self.assertEqual(etk_run.same_command("python -m 'x y'"), etk_run.same_command(shlex.join(["python", "-m", "x y"])))


class CheckerTests(Base):
    def test_g1_pass_needs_criteria_met_with_evidence(self):
        self.init()
        self.assertIn("at least one acceptance criterion", self.refused("gate", "set", "G1", "--status", "PASS",
                                                                         "--evidence", "criteria all checked"))
        r = self.ok("ac", "set", "--id", "AC-1", "--text", "a is two", "--status", "met")
        self.assertIn("without --evidence", r.stderr)
        self.assertIn("without evidence", self.refused("gate", "set", "G1", "--status", "PASS", "--evidence",
                                                        "criteria all checked"))
        self.ok("ac", "set", "--id", "AC-1", "--evidence", "app.py now sets a = 2, test passes")
        self.ok("gate", "set", "G1", "--status", "PASS", "--evidence", "criteria all checked")
        self.edit(lambda led: led["acceptance_criteria"][0].update(status="partial"))
        self.assertIn("G1: PASS but AC-1 is partial", self.etk("check").stdout)

    def test_g7_pass_needs_an_action_on_every_kind(self):
        self.init("--kind", "build")
        self.ok("gate", "set", "G7", "--status", "PASS", "--evidence", "nothing to release, so pass")
        self.assertIn("G7: PASS without any recorded release action", self.etk("check").stdout)

    def test_runtime_evidence_must_have_passed(self):
        self.init("--kind", "fix", "--mode", "full")
        self.run_exec("G4", RED, "--type", "runtime")
        self.edit(lambda led: led.update(outcome="COMPLETE"))
        self.assertIn("no runtime verification recorded", self.etk("check").stdout)
        self.assertFalse(etk_run.needs_runtime({"kind": "fix", "mode": "medium"}))
        self.assertTrue(etk_run.needs_runtime({"kind": "fix", "mode": "large"}))

    def test_preflight_takes_only_push_or_pr(self):
        self.init("--kind", "ship")
        self.assertEqual(self.etk("preflight", "--action", "commit").returncode, 2)

    def test_status_names_the_newest_command_by_time(self):
        self.init()
        self.run_exec("G4")
        self.run_exec("G3", RED)
        self.assertIn("last command: G3", self.ok("status").stdout)


class FewerCallsTests(Base):
    def test_init_takes_criteria_and_prints_a_card(self):
        r = self.ok("init", "Ship discount codes", "--kind", "ship", "--complexity", "tiny", "--risk", "none",
                    "--ac", "codes apply 10%", "--ac", "expired codes are refused")
        self.run_dir = Path(r.stdout.strip())  # stdout is the run directory alone
        acs = self.ledger()["acceptance_criteria"]
        self.assertEqual([(x["id"], x["status"]) for x in acs], [("AC-1", "open"), ("AC-2", "open")])
        card = r.stderr[r.stderr.index("Next:"):].splitlines()
        self.assertLessEqual(len(card), 6)
        self.assertIn("etk.sh run phase implement", r.stderr)  # tiny: no plan phase
        out = self.ok("phase", "implement").stdout
        self.assertIn("Next:", out)
        self.assertIn("etk.sh verify G3 G4 --name test --data DATA", out)
        self.assertIn("self-review", out)
        out = self.ok("phase", "review").stdout
        self.assertIn("self-review the diff", out)
        self.assertNotIn("spawn", out)

    def test_cards_stay_short_for_every_shape(self):
        for kind in ("build", "fix", "improve-ui", "review", "test", "ship"):
            for cx in ("tiny", "standard", "large"):
                for risk, mode in (([], "lean"), (["auth"], "full")):
                    for phase in etk_run.PHASES:
                        led = {"kind": kind, "complexity": cx, "risk": risk, "mode": mode, "phase": phase}
                        self.assertLessEqual(len(etk_run.card_lines(led)), 5, led)
        self.assertTrue(etk_run.card_lines({"kind": "ship", "complexity": "large", "risk": ["auth"], "mode": "full",
                                            "phase": "review"}))

    def test_authorize_takes_several_actions(self):
        self.init("--kind", "ship")
        self.ok("authorize", "--action", "push", "--action", "pr", "--source", "prompt", "--quote", "push and open a PR")
        self.assertEqual([a["action"] for a in self.ledger()["authorizations"]], ["push", "pr"])
        self.refused("authorize", "--action", "push", "--action", "merge", "--source", "prompt", "--quote", "push it")
        self.assertEqual(len(self.ledger()["authorizations"]), 2)

    def test_spawn_prints_its_id_last(self):
        self.init()
        self.assertEqual(self.ok("spawn", "--role", "code-reviewer", "--model", "opus").stdout.splitlines()[-1], "S1")
        self.assertEqual(self.ok("spawn", "--role", "qa", "--model", "sonnet").stdout.splitlines()[-1], "S2")

    def test_spawn_escalates_the_developer_to_opus_after_two_failed_rounds(self):
        self.init()
        out = self.ok("spawn", "--role", "developer", "--model", "sonnet").stdout
        self.assertNotIn("ESCALATE", out)
        for cycle in (1, 2):
            self.ok("phase", "review")
            self.ok("phase", "implement")  # back from review: the round didn't pass
            self.assertEqual(self.ledger()["cycles"], cycle)
            out = self.ok("spawn", "--role", "developer", "--model", "sonnet").stdout
            self.assertEqual("ESCALATE" in out, cycle == 2, out)
        self.assertIn("ESCALATE: 2 developer rounds didn't pass", out)
        self.assertEqual(out.splitlines()[-1], "S3")
        out = self.ok("spawn", "--role", "developer", "--model", "claude-opus-4", "--resumed").stdout
        self.assertNotIn("ESCALATE", out)
        out = self.ok("spawn", "--role", "developer", "--model", "opus").stdout
        self.assertNotIn("ESCALATE", out)
        self.assertNotIn("NOTE", out)
        self.assertEqual(out.splitlines()[-1], "S5")

    def test_implement_card_names_opus_before_the_third_developer_is_spawned(self):
        self.init()
        self.ok("spawn", "--role", "developer", "--model", "sonnet")
        self.ok("phase", "review")
        out = self.ok("phase", "implement").stdout
        self.assertNotIn("next developer: opus", out)
        self.ok("spawn", "--role", "developer", "--model", "sonnet")
        self.ok("phase", "review")
        self.assertIn("next developer: opus", self.ok("phase", "implement").stdout)

    def test_spawn_notes_an_early_opus_developer(self):
        self.init()
        out = self.ok("spawn", "--role", "developer", "--model", "opus").stdout
        self.assertIn("NOTE: developer on opus before 2 failed rounds", out)
        self.assertEqual(out.splitlines()[-1], "S1")
        out = self.ok("spawn", "--role", "code-reviewer", "--model", "opus").stdout
        self.assertNotIn("NOTE", out)
        self.ok("spawn", "--role", "developer", "--model", "sonnet")
        self.ok("spawn", "--role", "developer", "--model", "sonnet")  # the same round twice is one failure at most
        self.ok("phase", "review")
        self.ok("phase", "implement")
        out = self.ok("spawn", "--role", "developer", "--model", "sonnet").stdout
        self.assertNotIn("ESCALATE", out)

    def test_card_sends_non_tiny_work_to_a_developer(self):
        led = {"kind": "build", "complexity": "standard", "risk": [], "mode": "lean", "phase": "implement"}
        card = "\n".join(etk_run.card_lines(led))
        self.assertIn("run spawn --role developer", card)
        self.assertNotIn("make the change", card)
        card = "\n".join(etk_run.card_lines(dict(led, complexity="tiny")))
        self.assertIn("make the change", card)
        self.assertNotIn("--role developer", card)

    def test_close_checks_renders_and_keeps_lessons(self):
        self.settled()
        self.ok("gate", "set", "G7", "--status", "NOT_APPLICABLE", "--evidence", "user said to leave it uncommitted")
        r = self.ok("close", "--outcome", "COMPLETE", "--lesson", "run the suite before asking for review",
                    "--lesson", "keep ACs short")
        self.assertIn("| Gate | Status | Evidence |", r.stdout)
        self.assertIn("keep ACs short", r.stdout)
        self.assertEqual(len(self.ledger()["lessons"]), 2)
        self.ok("check", "--final")
        stats = json.loads(self.ok("stats", "--json").stdout)
        self.assertEqual(stats["latest_lessons"][0]["text"], "keep ACs short")
        self.assertIsNotNone(stats["median_exec_seconds"])
        self.assertIn("ship", stats["median_minutes_by_kind"])
        self.assertIn("Latest lessons", self.ok("stats").stdout)

    def test_close_refuses_an_inconsistent_ledger(self):
        self.init()
        self.edit(lambda led: led["gates"]["G3"].update(status="PASS", evidence="tests ran fine"))
        r = self.refused("close", "--outcome", "BLOCKED", "--reason", "waiting for the API key")
        self.assertIn("PASS without any recorded command", r)

    def test_status_and_render_show_minutes_per_phase(self):
        self.init()
        self.edit(lambda led: led.update(phase="implement", phase_history=[
            {"phase": "intake", "at": "2026-01-01T10:00:00"}, {"phase": "implement", "at": "2026-01-01T10:12:00"}]))
        self.assertIn("minutes per phase: intake 12", self.ok("status").stdout)
        self.assertIn("intake · cycle — · 2026-01-01T10:00:00 · 12 min", self.ok("render").stdout)
        self.assertEqual(json.loads(self.ok("stats", "--json").stdout)["median_minutes_by_phase"]["intake"], 12.0)


if __name__ == "__main__":
    unittest.main()
