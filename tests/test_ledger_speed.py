"""The Lead calls the ledger many times per task: keep the cheap commands cheap (child processes started)."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ledger_evidence import Base  # noqa: E402
from test_ledger_release import ETK  # noqa: E402

# Runs one etk command in-process and prints how many child processes it started.
PROBE = r"""
import importlib.util, json, subprocess, sys
spec = importlib.util.spec_from_file_location("etk_run_probe", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(__import__("pathlib").Path(sys.argv[1]).parent))
spec.loader.exec_module(mod)
calls = []
real = subprocess.Popen.__init__
def counting(self, args, *a, **k):
    calls.append(args if isinstance(args, str) else " ".join(map(str, args)))
    return real(self, args, *a, **k)
subprocess.Popen.__init__ = counting
sys.argv = ["etk_run.py", *sys.argv[2:]]
try:
    rc = mod.main()
except SystemExit as e:
    rc = e.code
print("\n@@" + json.dumps({"rc": rc, "spawns": calls}))
"""


class SpawnBudgetTests(Base):
    def spawns(self, *args):
        r = subprocess.run([sys.executable, "-X", "utf8", "-c", PROBE, str(ETK), *args], cwd=self.dir, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        out = json.loads(r.stdout.rsplit("@@", 1)[1])
        self.assertIn(out["rc"], (0, None), r.stdout + r.stderr)
        return out["spawns"]

    def test_status_starts_at_most_two_git_processes(self):
        self.init()
        self.run_exec("G3")
        self.assertLessEqual(len(self.spawns("status")), 2)
        self.assertLessEqual(len(self.spawns("status", str(self.run_dir))), 2)

    def test_check_and_note_stay_as_cheap(self):
        self.init()
        self.assertLessEqual(len(self.spawns("check")), 2)
        self.assertLessEqual(len(self.spawns("note", "add", "--text", "a note for the budget")), 2)


if __name__ == "__main__":
    unittest.main()
