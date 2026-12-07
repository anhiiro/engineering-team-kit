#!/usr/bin/env python3
"""PreToolUse guard for ETK subagents.

Only acts when the tool call comes from one of this plugin's agents
(`agent_type` starts with "engineering-team:"). The main session and every
other agent are left alone: the user's own permission settings already cover
them, and a plugin should not change how unrelated sessions behave.

Commands are split into segments (&&, ||, ;, |, newlines) and each segment is
judged by the program it actually runs, so `grep "git push" docs/` or a commit
message mentioning `rebase` is fine, while `git -C . push` is not. A `cd`/`pushd` earlier in
the same command moves the directory later segments are judged in; when the target can't
be known (`cd $X`, `cd -`) relative paths are judged as if they were outside the project.
Nested shells
(`bash -c`, `eval`, `$(...)`, backticks outside single quotes) are checked recursively. A
heredoc or here-string is text unless it feeds a shell; an unquoted heredoc still runs
the `$(...)` inside it. Shell
keywords (`then`, `do`, `{`, `!`), wrappers (`timeout`, `nice`, `sudo -u x`) and
`find -exec/-delete` are seen through; a shell reading commands from a pipe can't be
checked and is blocked.

The project is the git work tree holding the hook's cwd (not cwd itself), so `protected_paths` and
"inside the project" hold from a subfolder too. A `cd x;` that may fail is followed both ways.
Commands over 64 KiB, and quotes or `$(` that never close, are refused before anything else.

Blocks (exit 2, reason on stderr so the agent can adapt):
  - pushing, merging PRs, publishing, deploying, infra changes, destructive SQL on a server
  - writing the places that switch the guard off or redirect the Lead: project and user Claude
    settings, the plugin's code and data, git config/hooks/refs, run records; reading the
    ledger and profile signing keys; starting a `claude` session
  - discarding work: reset --hard, clean -f, checkout/restore of paths, switch -f,
    stash, branch -D, worktree remove --force
  - history rewrites: rebase, commit --amend, filter-branch
  - recursive rm outside the project
  - secret files: staging, writing, or redirecting into .env / keys
  - read-only roles (code-reviewer, ux-reviewer, scout) changing files at all, and the
    tech-writer writing anything but Markdown (or writing through the shell);
    qa-engineer changing existing files (it may only create new ones)

This is a seatbelt, not a sandbox: it stops the accidents agents actually make.
"""
from __future__ import annotations

import json
import os
import sys

# The parts live in guardlib/: rules.py (data tables), shell.py (tokenizer and parser) and
# checks.py (the verdicts). This file reads the hook input, applies the time budget and decides.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from guardlib.rules import *  # noqa: E402,F401,F403
from guardlib.shell import *  # noqa: E402,F401,F403
from guardlib.checks import *  # noqa: E402,F401,F403
from guardlib.checks import check_bash, check_mcp, reset_caches  # noqa: E402,F401  (decide uses these)

# Read-style tools and the input fields that name what they read.
READ_TOOLS = {"Read": ("file_path",), "NotebookRead": ("notebook_path",), "Grep": ("path",), "Glob": ("path",),
              "LS": ("path",)}


def has_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\0" in value
    if isinstance(value, dict):
        return any(has_nul(v) for v in value.values())
    if isinstance(value, list):
        return any(has_nul(v) for v in value)
    return False


def decide(data: dict) -> str | None:
    """Reason to block this tool call, or None to allow it."""
    if not isinstance(data, dict):
        return None  # nothing says this is one of our agents
    agent = str(data.get("agent_type") or "")
    if not agent.startswith(PREFIX):
        return None
    role = agent[len(PREFIX):]
    tool = data.get("tool_name")
    inp = data.get("tool_input") or {}
    cwd = data.get("cwd") or os.getcwd()
    reset_caches()
    try:
        if has_nul([inp.get(k) for k in ("command", "file_path", "notebook_path")] if isinstance(inp, dict) else inp):
            raise ValueError("embedded null byte")  # POSIX refuses such a path; Windows Python may not
        root = project_root(cwd)
        if tool in SHELL_TOOLS:
            command = str(inp.get("command", ""))
            if len(command) > MAX_COMMAND:
                raise Blocked(f"the command is {len(command) // 1024} KiB, over the guard's 64 KiB limit; put long "
                              f"input in a file and pass the file instead")
            check_bash(command, root, role, cur=cwd)
        elif isinstance(tool, str) and tool.startswith("mcp__"):
            check_mcp(tool)
        elif tool in READ_TOOLS:
            for key in READ_TOOLS[tool]:
                value = inp.get(key) if isinstance(inp, dict) else None
                if isinstance(value, str) and value and reads_key(tool_path(value, cwd), cwd, recursive=tool == "Grep"):
                    raise Blocked(f"`{value}` is (or holds) a key that signs the run ledger or the workflow profile; "
                                  f"subagents don't read it")
        elif tool in {"Write", "Edit", "MultiEdit", "NotebookEdit"}:
            path = tool_path(str(inp.get("file_path") or inp.get("notebook_path") or ""), cwd)
            check_protected(path, root, cwd)
            if is_secret(path, cwd, content=written_text(inp)):
                raise Blocked(f"writing `{path}` (looks like a secrets file); edit the .example version instead")
            if role in DOCS_ONLY_ROLES and not all(v.lower().endswith((".md", ".mdx")) for v in (path, fs_spelling(path))):
                raise Blocked(f"{role} writes Markdown only; `{path}` is not a .md file")
            full = absjoin(path, cwd) or path
            rels = []
            for spelled in (full, os.path.realpath(full)):  # realpath: links and short names (`CLAUDE~1`)
                try:
                    rels.append(os.path.relpath(spelled, os.path.realpath(root) if spelled != full else root))
                except ValueError:  # another drive on Windows
                    rels.append(spelled)
            if role in DOCS_ONLY_ROLES and any(INSTRUCTION_MD.search(v) for r in rels for v in (slashes(r), fs_spelling(r))):
                raise Blocked(f"{role} doesn't edit agent instructions or config (`{path}`); ask the Lead")
            if role in READ_ONLY_ROLES:
                raise Blocked(f"{role} is read-only")
            if role == "qa-engineer" and (tool != "Write" or os.path.exists(full)):
                raise Blocked("qa-engineer may only create new test files, not change existing ones")
        elif tool == "PowerShell":
            raise Blocked("the guard checks shell commands in the Bash tool only; on Windows that is Git Bash, "
                          "so run the same command with the Bash tool")
        elif tool not in SAFE_TOOLS:
            raise Blocked(f"the guard doesn't know the `{tool}` tool, so it can't check it; "
                          f"use Bash or the file tools")
    except Blocked as b:
        return str(b)
    except Exception as e:  # a guard that can't decide must not wave the call through
        return f"guard error ({type(e).__name__}: {e}); treating the call as unsafe"
    return None


def written_text(inp: dict) -> str:
    """The text a file tool call puts in the file (Write content, Edit/MultiEdit new strings)."""
    parts = [inp.get("content"), inp.get("new_string"), inp.get("new_source")]
    parts += [e.get("new_string") for e in inp.get("edits") or [] if isinstance(e, dict)]
    return "\n".join(p for p in parts if isinstance(p, str))


# hooks.json gives the hook 10 s. Claude Code lets the tool call proceed when a hook times out, so the
# guard stops itself a little earlier and blocks: a slow check never counts as an allow.
BUDGET_SECONDS = 8


def _out_of_time(signum, frame):
    print("[engineering-team guard] blocked: the check ran out of time and couldn't be completed. "
          "Report it to the Lead.", file=sys.stderr)
    sys.stderr.flush()
    os._exit(verdict(2))


# A cached interpreter has to prove it ran this file on a supported Python: with ETK_GUARD_ACK set,
# the verdict leaves as one of these codes, which `true` or any unrelated program won't produce.
ACKED = {0: 10, 2: 12}


def verdict(code: int) -> int:
    return ACKED[code] if os.environ.get("ETK_GUARD_ACK") else code


def main() -> int:
    if os.environ.get("ETK_GUARD_ACK") and sys.version_info < (3, 12):
        return 3  # a shim that now picks an older Python: the wrapper searches again
    # Claude Code sends UTF-8; the locale (cp1252 on Windows) would garble a non-ASCII path.
    stdin = getattr(sys.stdin, "buffer", None)
    raw = stdin.read().decode("utf-8", errors="replace") if stdin is not None else sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        if PREFIX in raw:  # one of our agents, in a form we can't read: don't let it through
            print("[engineering-team guard] blocked: the hook input isn't valid JSON, so the call can't be "
                  "checked. Report it to the Lead.", file=sys.stderr)
            return verdict(2)
        return verdict(0)
    import signal
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, _out_of_time)
        signal.alarm(BUDGET_SECONDS)
    else:  # Windows: no SIGALRM, so a watchdog thread ends the process instead
        import threading
        watchdog = threading.Timer(BUDGET_SECONDS, _out_of_time, args=(None, None))
        watchdog.daemon = True
        watchdog.start()
    reason = decide(data)
    if reason is not None:
        print(f"[engineering-team guard] blocked: {reason}. If this is really needed, stop and report it "
              f"to the Lead so the user can decide.", file=sys.stderr)
        return verdict(2)
    return verdict(0)


if __name__ == "__main__":
    sys.exit(main())
