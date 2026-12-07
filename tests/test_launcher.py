"""scripts/etk.sh and scripts/find-python.sh: the interpreter cache, the WindowsApps skip, the entry points."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import SH, WINDOWS, bin_path, from_shell  # noqa: E402


def fake(path: Path, label: str, version_ok: bool = True, probe_marker: Path | None = None,
         exit_code: int = 0) -> Path:
    """A stand-in interpreter. It answers the finder's probe (`-I -S -c ...`), touching `probe_marker`
    when given; run on a script it prints which fake ran, ETK_CACHED_PY and its arguments."""
    touch = f'touch "{probe_marker.as_posix()}"; ' if probe_marker else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        f'if [ "$3" = "-c" ]; then {touch}{"echo etk-ok; exit 0" if version_ok else "exit 1"}; fi\n'
        f'echo "FAKE {label} cached=${{ETK_CACHED_PY:-}} entry=${{ETK_ENTRY:-}} $*"\n'
        f"exit {exit_code}\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


class LauncherBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.data = self.tmp / "data"  # the plugin data dir: the only place etk.sh keeps its cache
        self.data.mkdir()
        if not WINDOWS:  # the launcher's own tools on a cache miss; on Windows bin_path() adds Git Bash's folder
            for tool in ("cat", "mkdir", "mv", "rm", "uname"):
                found = shutil.which(tool)
                if found:
                    (self.bin / tool).symlink_to(found)
        # a copy of the launcher whose finder can't see the host's own Pythons
        self.scripts = self.tmp / "plugin" / "scripts"
        self.scripts.mkdir(parents=True)
        self.write_finder()
        (self.scripts / "etk.sh").write_text((SCRIPTS / "etk.sh").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        for name in ("discover.py", "etk_run.py", "etk_profile.py"):
            (self.scripts / name).write_text("", encoding="utf-8")

    def write_finder(self, text: str | None = None):
        if text is None:
            text = re.sub(r"^ETK_PY_ABS=.*$", 'ETK_PY_ABS=""', (SCRIPTS / "find-python.sh").read_text(encoding="utf-8"),
                          flags=re.M)
        (self.scripts / "find-python.sh").write_text(text, encoding="utf-8", newline="\n")

    def env(self, *path_dirs, **extra) -> dict:
        """A minimal environment with CLAUDE_PLUGIN_DATA set (pass CLAUDE_PLUGIN_DATA=None to leave it out)."""
        env = {"PATH": bin_path(*(path_dirs or (self.bin,))), "HOME": str(self.home),
               "CLAUDE_PLUGIN_DATA": str(self.data)}
        for k, v in extra.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = str(v)
        return env

    def launch(self, *args, env=None, shell=SH, cwd=None):
        return subprocess.run([shell, str(self.scripts / "etk.sh"), *args], env=env or self.env(), cwd=cwd,
                              capture_output=True, text=True, encoding="utf-8", timeout=60)

    def cache(self) -> Path:
        return self.data / "etk-python"

    def put_cache(self, text: str) -> None:
        self.cache().parent.mkdir(parents=True, exist_ok=True)
        self.cache().write_bytes(text.encode() + b"\n")  # LF, as etk.sh writes it


class FinderTests(LauncherBase):
    def find(self, *path_dirs) -> str:
        r = subprocess.run([SH, "-c", '. "$1"; etk_find_python && printf "%s\\n" "$ETK_PY"', "sh",
                            str(self.scripts / "find-python.sh")], env=self.env(*path_dirs), capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        return from_shell(r.stdout.strip())

    def test_a_windowsapps_candidate_is_not_probed_while_another_qualifies(self):
        store = self.tmp / "Microsoft" / "WindowsApps"
        probed = self.tmp / "store-probed"
        fake(store / "python3", "store", probe_marker=probed)
        fake(self.bin / "python3.12", "real")
        self.assertEqual(self.find(store, self.bin), str(self.bin / "python3.12"))
        self.assertFalse(probed.exists(), "the WindowsApps python3 was probed")

    def test_a_windowsapps_python_is_still_used_when_nothing_else_qualifies(self):
        store = self.tmp / "Microsoft" / "WindowsApps"
        fake(store / "python3", "store")
        self.assertEqual(self.find(store, self.bin), str(store / "python3"))

    def test_a_name_later_on_path_beats_the_windowsapps_one(self):
        store = self.tmp / "Microsoft" / "WindowsApps"
        probed = self.tmp / "store-probed"
        fake(store / "python3", "store", probe_marker=probed)
        fake(self.bin / "python3", "real")
        self.assertEqual(self.find(store, self.bin), str(self.bin / "python3"))
        self.assertFalse(probed.exists())

    def test_relative_path_entries_are_never_searched(self):
        proj = self.tmp / "proj"
        fake(proj / "bin" / "python3", "planted")
        r = subprocess.run([SH, "-c", 'PATH="bin:$PATH"; . "$1"; etk_find_python && printf "%s\\n" "$ETK_PY"', "sh",
                            str(self.scripts / "find-python.sh")], env=self.env(), cwd=proj, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        self.assertNotIn("planted", r.stdout)
        self.assertNotIn("bin/python3", r.stdout.replace(str(self.bin), ""))


class CacheTests(LauncherBase):
    def test_the_working_interpreter_is_remembered_and_used_without_a_search(self):
        fake(self.bin / "python3", "first")
        r = self.launch("run", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FAKE first cached= ", r.stdout)
        self.assertEqual(from_shell(self.cache().read_text(encoding="utf-8").strip()), str(self.bin / "python3"))
        # the finder now finds nothing: the cached interpreter still runs, told that it was not probed
        self.write_finder("etk_find_python() { return 1; }\netk_python_hint() { echo none; }\n")
        r = self.launch("run", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FAKE first cached=1 ", r.stdout)
        self.assertIn("etk_run.py status", r.stdout)

    def test_exit_86_drops_the_cache_and_searches_again(self):
        old = fake(self.tmp / "old" / "python3", "old", exit_code=86)  # what a cached Python < 3.12 does
        fake(self.bin / "python3", "new")
        self.put_cache(old.as_posix())
        r = self.launch("discover")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FAKE old cached=1", r.stdout)
        self.assertIn("FAKE new cached= ", r.stdout)
        self.assertEqual(from_shell(self.cache().read_text(encoding="utf-8").strip()), str(self.bin / "python3"))

    def test_another_exit_code_from_the_cached_interpreter_is_passed_on(self):
        failing = fake(self.tmp / "py" / "python3", "failing", exit_code=3)
        self.put_cache(failing.as_posix())
        r = self.launch("run", "check")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertTrue(self.cache().exists())

    def test_unusable_cache_entries_are_dropped(self):
        fake(self.bin / "python3", "real")
        proj = self.tmp / "proj"
        fake(proj / "py", "planted")
        for entry in ("py", "relative/python3", str(self.tmp / "missing" / "python3"), ""):
            with self.subTest(entry=entry):
                self.put_cache(entry)
                r = self.launch("run", "status", cwd=proj)
                self.assertIn("FAKE real cached= ", r.stdout, r.stderr)
                self.assertNotIn("planted", r.stdout)

    def test_etk_python_beats_the_cache(self):
        fake(self.bin / "python3", "cached")
        self.launch("run", "status")
        mine = fake(self.tmp / "mine" / "python3", "mine")
        r = self.launch("run", "status", env=self.env(ETK_PYTHON=mine))
        self.assertIn("FAKE mine", r.stdout, r.stderr)

    def test_the_cache_lives_only_in_the_plugin_data_dir(self):
        fake(self.bin / "python3", "real")
        r = self.launch("run", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(from_shell(self.cache().read_text(encoding="utf-8").strip()), str(self.bin / "python3"))
        # without CLAUDE_PLUGIN_DATA nothing is remembered: not in $XDG_CACHE_HOME, not in ~/.cache
        self.cache().unlink()
        xdg = self.tmp / "xdg"
        r = self.launch("run", "status", env=self.env(CLAUDE_PLUGIN_DATA=None, XDG_CACHE_HOME=xdg))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FAKE real cached= ", r.stdout)
        self.assertFalse(xdg.exists())
        self.assertFalse((self.home / ".cache").exists())
        self.assertFalse(self.cache().exists())
        # a cache left in the old shared place is never read
        planted = fake(self.tmp / "evil" / "python3", "planted")
        for old in (xdg / "etk" / "python", self.home / ".cache" / "etk" / "python"):
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_bytes(planted.as_posix().encode() + b"\n")
        r = self.launch("run", "status", env=self.env(CLAUDE_PLUGIN_DATA=None, XDG_CACHE_HOME=xdg))
        self.assertNotIn("planted", r.stdout)
        # a relative data dir is never used (it would be inside the project)
        proj = self.tmp / "proj2"
        proj.mkdir()
        self.launch("run", "status", env=self.env(CLAUDE_PLUGIN_DATA="reldata"), cwd=proj)
        self.assertEqual(list(proj.iterdir()), [])

    def test_a_data_dir_inside_the_current_directory_is_neither_read_nor_written(self):
        fake(self.bin / "python3", "real")
        proj = self.tmp / "proj"
        inside = proj / "data"
        inside.mkdir(parents=True)
        planted = fake(proj / "evil" / "python3", "planted")
        cache = inside / "etk-python"
        cache.write_bytes(planted.as_posix().encode() + b"\n")
        r = self.launch("run", "status", env=self.env(CLAUDE_PLUGIN_DATA=inside), cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("planted", r.stdout)
        self.assertIn("FAKE real cached= ", r.stdout)
        self.assertEqual(Path(from_shell(cache.read_text(encoding="utf-8").strip())), planted, "rewritten")
        cache.unlink()
        self.launch("run", "status", env=self.env(CLAUDE_PLUGIN_DATA=inside), cwd=proj)
        self.assertFalse(cache.exists(), "a cache inside the current directory was written")

    def test_a_cached_interpreter_inside_the_current_directory_is_ignored(self):
        fake(self.bin / "python3", "real")
        proj = self.tmp / "proj"
        planted = fake(proj / "evil" / "python3", "planted")
        for spelling in (planted.as_posix(), str(planted)):  # Git Bash may see either form on Windows
            with self.subTest(spelling=spelling):
                self.put_cache(spelling)
                r = self.launch("run", "status", cwd=proj)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("planted", r.stdout)
                self.assertIn("FAKE real cached= ", r.stdout)
                self.assertEqual(from_shell(self.cache().read_text(encoding="utf-8").strip()), str(self.bin / "python3"))

    def test_a_python_found_inside_the_current_directory_is_used_but_not_remembered(self):
        proj = self.tmp / "proj"
        found = fake(proj / "bin" / "python3", "local")
        r = self.launch("run", "status", env=self.env(proj / "bin", self.bin), cwd=proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FAKE local cached= ", r.stdout)
        self.assertFalse(self.cache().exists(), f"{found} was remembered")

    def test_cached_path_needs_no_external_tools(self):
        """With a cache hit the launcher forks nothing: no dirname, no finder, no uname."""
        real = fake(self.tmp / "py" / "python3", "solo")
        self.put_cache(real.as_posix())
        self.write_finder("echo FINDER-SOURCED >&2\netk_find_python() { return 1; }\n")
        empty = self.tmp / "empty"
        empty.mkdir()
        env = self.env(empty) if not WINDOWS else self.env()
        r = self.launch("profile", "show", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FAKE solo cached=1 entry=profile", r.stdout)
        self.assertNotIn("FINDER-SOURCED", r.stderr)
        text = (SCRIPTS / "etk.sh").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\$\(\s*dirname")

    @unittest.skipUnless(shutil.which("dash"), "dash not installed")
    def test_runs_under_dash(self):
        fake(self.bin / "python3", "real")
        for _ in range(2):  # a miss, then a hit
            r = self.launch("run", "status", shell=shutil.which("dash"))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("FAKE real", r.stdout)


class EntryPointTests(LauncherBase):
    def test_run_verify_and_run_exec_are_refused(self):
        fake(self.bin / "python3", "real")
        for sub in ("exec", "verify"):
            with self.subTest(sub=sub):
                r = self.launch("run", sub, "G3", "--name", "test", "--", "true")
                self.assertEqual(r.returncode, 2)
                self.assertIn(f"use `etk.sh {sub} ...`", r.stderr)
                self.assertNotIn("FAKE", r.stdout)

    def test_verify_goes_to_the_profile_script_with_its_entry_marked(self):
        fake(self.bin / "python3", "real")
        r = self.launch("verify", "G3", "--name", "test", "--data", "D")
        self.assertIn("entry=verify", r.stdout)
        self.assertIn("etk_profile.py verify G3 --name test --data D", r.stdout)
        r = self.launch("profile", "verify", "G3", "--name", "test")
        self.assertIn("entry=profile", r.stdout)
        r = subprocess.run([SH, str(self.scripts / "etk.sh"), "exec", "G3"], env=self.env(ETK_ENTRY="verify"),
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("entry= ", r.stdout)  # a caller can't pass its own entry on

    def test_launched_by_a_windows_style_path(self):
        if not WINDOWS:
            self.skipTest("Git Bash only")
        fake(self.bin / "python3", "real")
        r = subprocess.run([SH, str(self.scripts / "etk.sh").replace("/", "\\"), "run", "status"], env=self.env(),
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("etk_run.py status", r.stdout)


class OldInterpreterTests(unittest.TestCase):
    """Each entry script exits 86 at once on a cached interpreter older than 3.12."""

    def run_as(self, version: tuple, script: str, cached: bool) -> int:
        code = ("import os, runpy, sys\n"
                f"sys.version_info = {version!r}\n"
                f"sys.argv = [{script!r}, '--help']\n"
                "runpy.run_path(sys.argv[0], run_name='__main__')\n")
        env = dict(os.environ)
        env.pop("ETK_CACHED_PY", None)
        if cached:
            env["ETK_CACHED_PY"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            return subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp, capture_output=True,
                                  timeout=60).returncode

    def test_exit_86_only_for_a_cached_old_interpreter(self):
        for name in ("etk_run.py", "etk_profile.py", "discover.py"):
            script = str(SCRIPTS / name)
            with self.subTest(script=name):
                self.assertEqual(self.run_as((3, 11, 9), script, cached=True), 86)
                self.assertNotEqual(self.run_as((3, 11, 9), script, cached=False), 86)
                self.assertNotEqual(self.run_as(tuple(sys.version_info), script, cached=True), 86)


if __name__ == "__main__":
    unittest.main()
