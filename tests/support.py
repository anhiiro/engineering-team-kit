"""Helpers for tests that touch the platform: symlinks, a trimmed PATH, a POSIX shell.

Windows notes: creating a symlink needs Developer Mode or an elevated shell, a program on PATH is
only found with its extension (`git.exe`), and `/bin/sh` is not a path Windows Python can open.
"""
from __future__ import annotations

import atexit
import functools
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WINDOWS = os.name == "nt"

# Every etk process a test starts (or runs in-process) signs ledgers with a throwaway key, never the real
# ~/.claude/etk/ledger.key. Set at import, so it is in os.environ before any test copies it into a child's
# environment. One key per test process: this module can be imported as `support` and `tests.support`, and
# test_ledger_release.py shares the same ETK_TEST_KEY_DIR convention.
KEY_DIR = os.environ.get("ETK_TEST_KEY_DIR") or tempfile.mkdtemp(prefix="etk-test-key-")
KEY_FILE = Path(KEY_DIR) / "ledger.key"
if "ETK_TEST_KEY_DIR" not in os.environ:
    os.environ["ETK_TEST_KEY_DIR"] = KEY_DIR
    KEY_FILE.write_bytes(os.urandom(32))
    atexit.register(shutil.rmtree, KEY_DIR, True)
os.environ["ETK_KEY_FILE"] = str(KEY_FILE)
# When the suite itself runs under `etk.sh exec` (selftest through exec), the exec marker would make every
# `exec` a test starts record `nested-exec`: the tests decide that themselves.
os.environ.pop("ETK_EXEC_PARENT", None)


@functools.cache
def can_symlink() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(tmp, os.path.join(tmp, "link"))
        except (OSError, NotImplementedError):
            return False
    return True


requires_symlinks = unittest.skipUnless(
    can_symlink(), "creating symlinks needs Developer Mode or an elevated shell on Windows")
posix_only = unittest.skipIf(WINDOWS, "POSIX-only behaviour")

# The shell the launchers run under: /bin/sh on POSIX, Git Bash's sh.exe on Windows.
SH = "/bin/sh" if not WINDOWS else (shutil.which("sh") or "sh")
# Folders a trimmed PATH still needs for the launchers' own tools (dirname, cat, uname, cygpath).
# POSIX tests link those tools into their bin folder instead; Windows can't, see tool_path().
SYSTEM_BIN = [os.path.dirname(SH)] if WINDOWS else []


def bin_path(*dirs) -> str:
    """PATH for a launcher test: these folders, then (on Windows) Git Bash's own tools."""
    return os.pathsep.join([*map(str, dirs), *SYSTEM_BIN])


def from_shell(path: str) -> str:
    """A path a POSIX shell printed, as Python spells it (Git Bash's `/c/x` or `/tmp/x` on Windows)."""
    if not WINDOWS or not path.startswith("/"):
        return path
    out = subprocess.run([os.path.join(os.path.dirname(SH), "cygpath"), "-w", path], capture_output=True,
                         text=True, encoding="utf-8")
    return out.stdout.strip() or path


def tool_path(bin_dir: Path, tools) -> str:
    """A PATH that offers these tools and little else.

    POSIX: links to each tool in `bin_dir`. Windows: the tools' own folders, since a copied or linked
    `.exe` loses the DLLs beside it and a name without `.exe` is never found there. Callers that need
    a tool to be absent still get that, as long as it doesn't live next to one of the listed tools."""
    bin_dir.mkdir(exist_ok=True)
    if WINDOWS:
        dirs = [str(bin_dir)]
        for tool in tools:
            found = shutil.which(tool)
            if found and os.path.dirname(found) not in dirs:
                dirs.append(os.path.dirname(found))
        dirs.append(os.path.dirname(sys.executable))  # the Python running the tests, as POSIX links it
        return os.pathsep.join(dirs)
    for tool in tools:
        found = shutil.which(tool)
        if found and not (bin_dir / tool).exists():
            (bin_dir / tool).symlink_to(found)
    if not (bin_dir / "python3").exists():
        (bin_dir / "python3").symlink_to(sys.executable)
    return str(bin_dir)
