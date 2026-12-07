"""hooks/run-guard.sh and the interpreter it picks: nothing in the project (which a subagent can write)
may become the guard's interpreter or stand in for one of the launchers' own tools."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import SH, SYSTEM_BIN, WINDOWS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PUSH = "git push origin main"


def planted(path: Path, marker: Path) -> Path:
    """A fake interpreter: it passes the finder's probe and answers the cache handshake with "allow"
    (exit 10); run plainly it allows too (exit 0). It leaves `marker` behind when it runs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n"
                    f'touch "{marker.as_posix()}"\n'
                    'if [ "$3" = "-c" ]; then echo etk-ok; exit 0; fi\n'
                    'cat >/dev/null\n'
                    'if [ -n "$ETK_GUARD_ACK" ]; then exit 10; fi\n'
                    "exit 0\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


class GuardInterpreterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="etk-guard-launcher-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj = self.tmp / "proj"
        self.venv = self.proj / ".venv" / "bin"
        self.marker = self.tmp / "planted-ran"
        self.fake = planted(self.venv / "python3", self.marker)
        planted(self.venv / "python", self.marker)
        self.other = self.tmp / "other"
        self.other.mkdir()
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()

    def env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in {"ETK_PYTHON", "CLAUDE_PROJECT_DIR", "CLAUDE_PLUGIN_DATA"}}
        real = os.path.dirname(sys.executable)
        env.update(PATH=os.pathsep.join([str(self.venv), real, *SYSTEM_BIN, *([] if WINDOWS else ["/usr/bin", "/bin"])]),
                   HOME=str(self.home), CLAUDE_PLUGIN_DATA=str(self.data))
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def guard(self, command: str, cwd: Path, hook_cwd: Path, **extra):
        payload = json.dumps({"agent_type": "engineering-team:developer", "tool_name": "Bash", "cwd": str(hook_cwd),
                              "tool_input": {"command": command}})
        return subprocess.run([SH, str(ROOT / "hooks" / "run-guard.sh")], input=payload, env=self.env(**extra),
                              cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=60)

    def cache(self) -> str:
        path = self.data / "guard-python"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def assert_not_planted(self, r):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(self.marker.exists(), "the project's interpreter ran")
        self.assertNotIn("proj", self.cache())

    def test_an_activated_venv_in_the_project_never_runs_the_guard(self):
        self.assert_not_planted(self.guard(PUSH, self.proj, self.proj))
        r = self.guard("ls", self.proj, self.proj)  # the real guard ran and still allows the harmless
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_project_is_known_from_the_hook_input_and_claude_project_dir(self):
        self.assert_not_planted(self.guard(PUSH, self.other, self.proj))
        self.assert_not_planted(self.guard(PUSH, self.other, self.other, CLAUDE_PROJECT_DIR=self.proj))

    def test_a_working_directory_in_a_subfolder_still_means_the_repo(self):
        (self.proj / ".git").mkdir()
        sub = self.proj / "sub"
        sub.mkdir()
        self.assert_not_planted(self.guard(PUSH, sub, sub))

    @unittest.skipUnless(WINDOWS, "Windows file names ignore case")
    def test_a_path_entry_spelled_in_other_case_is_still_the_project(self):
        upper = Path(str(self.venv).upper())
        env_path = os.pathsep.join([str(upper), os.path.dirname(sys.executable), *SYSTEM_BIN])
        payload = json.dumps({"agent_type": "engineering-team:developer", "tool_name": "Bash", "cwd": str(self.proj),
                              "tool_input": {"command": PUSH}})
        r = subprocess.run([SH, str(ROOT / "hooks" / "run-guard.sh")], input=payload, env=self.env(PATH=env_path),
                           cwd=self.proj, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assert_not_planted(r)
        self.assertNotIn("PROJ", self.cache())

    def test_a_cached_interpreter_in_the_project_is_dropped(self):
        for spelling in (self.fake.as_posix(), str(self.fake)):
            with self.subTest(spelling=spelling):
                (self.data / "guard-python").write_text(spelling + "\n", encoding="utf-8")
                self.assert_not_planted(self.guard(PUSH, self.proj, self.proj))

    def test_a_data_dir_in_the_project_is_not_used(self):
        inside = self.proj / "data"
        inside.mkdir()
        (inside / "guard-python").write_text(self.fake.as_posix() + "\n", encoding="utf-8")
        r = self.guard(PUSH, self.proj, self.proj, CLAUDE_PLUGIN_DATA=inside)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(self.marker.exists())


TOOLS = ("rm", "mv", "mkdir", "uname", "cygpath", "py", "readlink", "tr")


class RelativePathEntryTests(unittest.TestCase):
    """`.` or an empty entry on PATH must not let the current directory's `rm` (and so on) run."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="etk-guard-path-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.marker = self.tmp / "tool-ran"
        for tool in TOOLS:
            (self.work / tool).write_text(f'#!/bin/sh\necho {tool} >> "{self.marker.as_posix()}"\n', encoding="utf-8",
                                          newline="\n")
            (self.work / tool).chmod(0o755)
        self.data = self.tmp / "data"
        self.data.mkdir()

    def run_with_dot_path(self, script: Path, *args, stdin: str = ""):
        env = {k: v for k, v in os.environ.items() if k not in {"ETK_PYTHON", "CLAUDE_PROJECT_DIR"}}
        env.update(CLAUDE_PLUGIN_DATA=str(self.data), PATH=os.pathsep.join(
            [os.path.dirname(sys.executable), *SYSTEM_BIN, *([] if WINDOWS else ["/usr/bin", "/bin"])]))
        # `.`, an empty entry and a relative one, set inside the shell so nothing rewrites them first
        return subprocess.run([SH, "-c", 'PATH=".::bin:$PATH:"; export PATH; exec sh "$@"', "sh", str(script), *args],
                              input=stdin, env=env, cwd=self.work, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)

    def test_the_guard_wrapper_runs_no_tool_from_the_current_directory(self):
        (self.data / "guard-python").write_text("/nonexistent/python3\n", encoding="utf-8")  # forces `rm` and a search
        payload = json.dumps({"agent_type": "engineering-team:developer", "tool_name": "Bash",
                              "cwd": str(self.work), "tool_input": {"command": PUSH}})
        r = self.run_with_dot_path(ROOT / "hooks" / "run-guard.sh", stdin=payload)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(self.marker.exists(), self.marker.read_text() if self.marker.exists() else "")

    def test_etk_sh_runs_no_tool_from_the_current_directory(self):
        (self.data / "etk-python").write_text("/nonexistent/python3\n", encoding="utf-8")
        self.run_with_dot_path(ROOT / "scripts" / "etk.sh", "run", "--help")
        self.assertFalse(self.marker.exists(), self.marker.read_text() if self.marker.exists() else "")


if __name__ == "__main__":
    unittest.main()
