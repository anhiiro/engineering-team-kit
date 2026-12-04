"""The guard's checks: what each program may do for each role."""
from __future__ import annotations

import fnmatch
import glob
import itertools
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
from typing import Any

from guardlib.rules import *  # noqa: F401,F403
from guardlib.shell import *  # noqa: F401,F403


def untracked_secrets(cwd: str) -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=cwd,
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        raise Blocked("couldn't list untracked files to look for secrets (git failed or timed out); "
                      "add paths explicitly")
    return [f for f in out.splitlines() if is_secret(f)]


def is_ref(name: str, cwd: str) -> bool:
    if name == "-":
        return True
    for cmd in (["git", "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"],
                ["git", "for-each-ref", "--count=1", "--format=%(refname)", f"refs/remotes/*/{name}"]):
        try:
            out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if out.returncode == 0 and out.stdout.strip():
            return True
    return False


def check_checkout(rest: list[str], cwd: str) -> None:
    """Only switching branches or creating one is safe; anything with a path overwrites files."""
    flags = [a for a in rest if a.startswith("-") and a != "-"]
    operands = [a for a in rest if not a.startswith("-") or a == "-"]
    if "--" in rest or [f for f in flags if f not in CHECKOUT_OK_FLAGS]:
        raise Blocked("`git checkout` with paths or force/patch/merge flags discards uncommitted changes")
    if "-b" in flags or "-B" in flags:
        if len(operands) > 2:
            raise Blocked("`git checkout -b NAME` takes a branch name and an optional start point only")
        return
    if len(operands) > 1 or (operands and not is_ref(operands[0], cwd)):
        raise Blocked("`git checkout` of anything but a single branch or commit overwrites files; "
                      "use `git switch` for branches")


def git_config_writes(rest: list[str]) -> list[str] | None:
    """Names (keys or sections) a `git config` call writes, [""] for one that can't be told (`--edit`),
    or None for a read. Knows the classic flags and the `git config set|unset|...` verbs (git 2.46+)."""
    words, flags, i = [], set(), 0
    while i < len(rest):
        w = rest[i]
        if w == "--":
            words += rest[i + 1:]
            break
        if w.startswith("-") and w != "-":
            name = w.split("=", 1)[0]
            flags.add(name)
            i += 2 if name in GIT_CONFIG_WITH_VALUE and "=" not in w else 1
            continue
        words.append(w)
        i += 1
    verb = words[0] if words else ""
    if verb in {"get", "list"}:
        return None
    if verb in {"set", "unset", "rename-section", "remove-section", "edit"}:
        args = words[1:]
        return [""] if verb == "edit" or not args else args[:2] if verb == "rename-section" else args[:1]
    if flags & {"--edit", "-e"}:
        return [""]
    if flags & GIT_CONFIG_WRITES:
        return (words[:2] if "--rename-section" in flags else words[:1]) or [""]
    if flags & GIT_CONFIG_READS or len(words) < 2:
        return None
    return words[:1]


def check_git(args: list[str], cwd: str, cur: str | None) -> None:
    root = cwd
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args):
            cur = absjoin(args[i + 1], cur)
        i += 2 if args[i] in GIT_GLOBAL_WITH_ARG else 1
    cwd = cur or cwd
    if i >= len(args):
        return
    sub, rest = args[i], args[i + 1:]
    flags = set(rest)

    def has(*names: str) -> bool:
        return any(n in flags for n in names)

    def short(letter: str) -> bool:
        return any(re.match(rf"^-[a-zA-Z]*{letter}", w) and not w.startswith("--") for w in rest)

    if sub == "push":
        raise Blocked("pushing is up to the user; leave commits local")
    if sub == "config":
        names = git_config_writes(rest)
        if names is not None and any(n == "" or GIT_CONFIG_GUARDED.match(n) for n in names):
            raise Blocked("changing remotes, URL rewrites, hooks, filters, diff drivers, credentials or includes "
                          "in git config is the Lead's call (it decides where pushes go and what git runs); "
                          "reads like `git config --get` are fine")
    if sub == "remote":
        verb = next((w for w in rest if not w.startswith("-")), "")
        if verb in GIT_REMOTE_WRITES:
            raise Blocked(f"`git remote {verb}` changes where the Lead pushes; leave remotes to the Lead")
    if sub == "reset" and has("--hard", "--merge", "--keep"):
        raise Blocked("reset --hard discards work; ask the Lead instead")
    if sub == "clean" and not (short("n") or has("--dry-run")):
        raise Blocked("git clean deletes untracked files that may be the user's; only a dry run (-n) is allowed")
    if sub == "rm" and not (has("--cached") and not (short("f") or has("--force"))):
        broad = {".", "*", "./", ":/", "./*"}
        if short("r") or short("f") or has("--force") or any(w in broad for w in rest):
            raise Blocked("`git rm` with -r/-f or a broad pathspec deletes work from the tree")
    if sub == "checkout":
        check_checkout(rest, cwd)
    if sub in {"rm", "mv", "restore", "apply", "checkout"}:
        for w in rest:
            if not w.startswith("-"):
                check_protected(w, root, cur)
    if sub == "restore" and not (has("--staged", "-S") and not has("--worktree", "-W")):
        raise Blocked("git restore discards uncommitted changes")
    if sub == "switch" and has("-f", "--force", "--discard-changes"):
        raise Blocked("switch --force discards uncommitted changes")
    if sub == "stash" and not (rest and rest[0] in {"list", "show"}):
        raise Blocked("git stash rewrites the working tree the user is using; use a temporary worktree")
    if sub == "branch" and (has("-D") or (has("-d", "--delete") and has("-f", "--force"))):
        raise Blocked("force-deleting a branch can lose commits; leave cleanup to the Lead")
    if sub == "worktree" and rest[:1] == ["remove"] and has("-f", "--force"):
        raise Blocked("force-removing a worktree discards its changes; leave cleanup to the Lead")
    if sub == "rebase":
        raise Blocked("history rewrites are the Lead's call, not a subagent's")
    if sub == "commit" and has("--amend"):
        raise Blocked("amending rewrites history; make a new commit")
    if sub in {"filter-branch", "filter-repo"} or (sub == "update-ref" and has("-d")):
        raise Blocked("history rewrites are not allowed here")
    if sub in {"add", "commit"}:
        for w in rest:
            if not w.startswith("-") and is_secret(w):
                raise Blocked(f"`{w}` looks like a secret file and must not be committed")
        if sub == "add" and (has("-A", "--all", ".") or short("A")):
            secrets = untracked_secrets(cwd)
            if secrets:
                raise Blocked(f"`git add -A/.` would stage secret-looking files {secrets[:3]}; add paths explicitly")


def git_dir_path(path: str, cur: str | None) -> bool:
    """A path inside a `.git` directory, or inside this repository's git directory."""
    if ".git" in path.replace("\\", "/").split("/"):
        return True
    if cur is None:
        return False
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=cur, capture_output=True,
                             text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool(out) and inside(absjoin(path, cur), os.path.join(cur, out))


def check_rm(args: list[str], root: str, cur: str | None) -> None:
    for target in (a for a in args if not a.startswith("-")):
        if git_dir_path(target, cur):
            raise Blocked(f"`rm {target}` would damage the repository's .git directory")
    opts = [a for a in args if a.startswith("-")]
    recursive = any("r" in o.lower() for o in opts if not o.startswith("--")) or "--recursive" in opts
    if not recursive:
        return
    for target in (a for a in args if not a.startswith("-")):
        if target in {"/", "~", "*", "./*", ".", ".."} or target.startswith("~"):
            raise Blocked(f"`rm -r {target}` is too broad")
        if "$" in target or "`" in target:
            raise Blocked(f"`rm -r {target}` uses a variable; spell the path out so it can be checked")
        path = absjoin(target, cur)
        if path is None:
            raise Blocked(f"`rm -r {target}` runs after a `cd` that can't be resolved; use absolute paths")
        if (inside(path, root) and os.path.realpath(path) != os.path.realpath(root)) or in_temp(path, cur):
            continue
        raise Blocked(f"`rm -r {target}` is outside the project")


def positionals(args: list[str], takes_value: set) -> list[str]:
    """Words that aren't options, skipping the values of options known to take one."""
    out, i = [], 0
    while i < len(args):
        w = args[i]
        if w.startswith("+") and len(w) > 1:  # cargo +nightly
            i += 1
        elif w.startswith("-") and w != "-":
            i += 2 if w in takes_value else 1
        else:
            out.append(w)
            i += 1
    return out


def gh_api_mutates(args: list[str]) -> bool:
    method, fields = None, False
    for i, a in enumerate(args):
        if a in {"-X", "--method"} and i + 1 < len(args):
            method = args[i + 1]
        elif a.startswith("--method="):
            method = a.split("=", 1)[1]
        elif a.startswith("-X") and len(a) > 2:
            method = a[2:]
        elif a in {"-f", "-F", "--field", "--raw-field", "--input"} or a.startswith(("-f", "-F")) and "=" in a:
            fields = True
    mutating = (method or "").upper() in {"POST", "PUT", "PATCH", "DELETE"} or (method is None and fields)
    if mutating and "graphql" in args:
        return "mutation" in " ".join(args).lower()
    return mutating


def check_deploy(words: list[str]) -> None:
    """Publishing, deploys, infra changes: judged on the real tool, after its global options."""
    starts = [words]
    if prog_name(words[0]) in RUNNERS:  # npx vercel, pnpm dlx x, python -m twine, ...
        starts += [words[k:] for k in range(1, len(words))]
    for w in starts:
        tool = prog_name(w[0]).lower()
        args = w[1:]
        if tool in {"psql", "mysql", "sqlite3", "mongosh"} and SQL_DESTRUCTIVE.search(" ".join(args)):
            raise Blocked("destructive SQL needs explicit user approval")
        if tool in {"vercel", "netlify"}:
            prod = any(a in {"--prod", "--production"} or a.startswith("--prod=") for a in args)
            if prod or (tool == "netlify" and positionals(args, set())[:1] == ["deploy"] and "-p" in args):
                raise Blocked("deploys need explicit user approval")
        if tool == "gh" and positionals(args, {"-R", "--repo"})[:1] == ["api"] and gh_api_mutates(args):
            raise Blocked("`gh api` calls that change things (merge, release, delete) need explicit user approval")
        spec = DEPLOY_TOOLS.get(tool)
        if spec:
            pos = positionals(args, spec[0])
            if any(tuple(pos[:len(sub)]) == sub for sub in spec[1]):
                raise Blocked(spec[2])
            if tool == "docker" and pos[:1] == ["buildx"] and "--push" in args:
                raise Blocked(spec[2])


def write_operands(prog: str, args: list[str]) -> list[str]:
    """Paths a shell-writer command would modify."""
    ops = [a for a in args if not a.startswith("-")]
    if prog == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if prog in {"cp", "install", "ln", "mv"}:
        for i, a in enumerate(args):
            d = None
            if a in {"-t", "--target-directory"} and i + 1 < len(args):
                d = args[i + 1]
            elif a.startswith("--target-directory="):
                d = a.split("=", 1)[1]
            elif (a.startswith("-") and not a.startswith("--") and "t" in a and a != "-t") \
                    or (a.startswith("--t") and a != "--target-directory"):
                # attached (-t.), clustered (-rt) or abbreviated (--target) forms: fail closed
                raise Blocked(f"`{prog} {a}` can't be checked; use `-t DIR` or spell the destination out")
            if d is not None:
                srcs = [x for x in ops if x != d]
                written = [d] + [os.path.join(d, os.path.basename(s)) for s in srcs]
                return written + (srcs if prog == "mv" else [])
        if prog != "mv":
            return ops[-1:]  # only the destination is written
    return ops  # rm, mv (sources disappear too), chmod, chown, touch, truncate, tee, patch


def dest_operands(prog: str, args: list[str]) -> list[str]:
    """Files a shell writer creates or overwrites (not the ones it only reads or removes)."""
    write_operands(prog, args)  # raises on target-directory spellings it can't follow
    ops = [a for a in args if not a.startswith("-")]
    if prog == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if prog in {"cp", "install", "ln", "mv"}:
        for i, a in enumerate(args):
            d = args[i + 1] if a in {"-t", "--target-directory"} and i + 1 < len(args) else (
                a.split("=", 1)[1] if a.startswith("--target-directory=") else None)
            if d is not None:
                return [d] + [os.path.join(d, os.path.basename(x)) for x in ops if x != d]
        return ops[-1:]
    if prog in {"tee", "touch", "patch", "truncate"}:
        return ops
    return []


def writes_existing(target: str, root: str, cur: str | None) -> bool:
    path = absjoin(target, cur)
    return path is None or (os.path.exists(path) and not scratch(path, root, cur))


def real_tool(words: list[str]) -> list[str]:
    """See through package-runner wrappers: `npx prettier -w` is prettier, `python -m black` is black."""
    prog = prog_name(words[0]) if words else ""
    rest = words[1:]
    if re.match(r"^python[\d.]*$", prog) and "-m" in rest and rest.index("-m") + 1 < len(rest):
        k = rest.index("-m")
        return rest[k + 1:]
    if prog in {"pnpm", "yarn", "npm"} and rest and rest[0] in {"exec", "dlx", "x"}:
        rest = rest[1:]
    elif prog not in {"npx", "bunx", "pnpx"}:
        return words
    while rest and rest[0].startswith("-"):
        rest = rest[1:]
    return rest or words


def runs_inline_code(words: list[str]) -> bool:
    """An interpreter given code inline (-c/-e/--eval) or on stdin (`-`, or no arguments at all)."""
    if not words or not INLINE_CODE.match(prog_name(words[0])):
        return False
    args = words[1:]
    if args and all(a in {"--version", "-v", "-V", "--help", "-h"} for a in args):
        return False
    return not args or any(INLINE_FLAG.match(a) for a in args)


def variables_set(assigns: list[str], words: list[str]) -> list[str]:
    """Variables this command sets: leading and `env` assignments, what export/declare/typeset/local/readonly
    assign, and the names `read` / `printf -v` fill. Words that merely look like assignments in
    other arguments (`grep ENV= src`, `make ENV=ci`) are not included."""
    out = list(assigns)
    first = prog_name(words[0]) if words else ""
    args = words[1:]
    if first in DECLARERS:
        out += [a.split("=", 1)[0] + ("=" + a.split("=", 1)[1] if "=" in a else "")
                for a in args if not a.startswith("-") and ASSIGN_RE.match(a)]
    elif first == "read":
        out += [a for a in args if not a.startswith("-") and re.match(r"^\w+(\[[^\]]*\])?$", a)]
    elif first == "printf" and "-v" in args and args.index("-v") + 1 < len(args):
        out.append(args[args.index("-v") + 1])
    return out


def check_startup_hook_vars(assigned: list[str]) -> None:
    """Variables the shell evaluates as code (BASH_ENV, PS0, PS4, PROMPT_COMMAND)."""
    named = [w for w in assigned if HOOK_VAR.match(w)]
    if named:
        raise Blocked(f"`{named[0].split('=')[0]}` makes the shell run code later; can't be checked")


def safe_home(cmd: str) -> str | None:
    """$HOME for expanding `cd ~` / `cd $HOME/x`, or None when the command could change HOME first
    (any mention of HOME other than reading `$HOME`/`${HOME}`), or HOME isn't an absolute path."""
    home = os.environ.get("HOME", "")
    # Quotes and backslashes are dropped first so `H"OME"=x` or `HO\\ME=x` still count as a mention.
    flat = re.sub(r"[\"'\\]", "", cmd)
    if not os.path.isabs(home) or re.search(r"\bHOME\b", re.sub(r"\$(\{HOME\}|HOME\b)", "", flat)):
        return None
    return os.path.normpath(home)


def expand_home(target: str, home: str | None) -> str:
    """`~`, `~/x`, `$HOME`, `${HOME}/x` with HOME filled in; anything else unchanged."""
    if home is None:
        return target
    m = re.match(r"^(~|\$HOME\b|\$\{HOME\})(/.*)?$", target)
    return home + (m.group(2) or "") if m else target


# HOME as the current top-level command may use it (set per check at depth 0; None = don't expand).
_CD_HOME: str | None = None


def next_dir(words: list[str], cur: str | None, dirs: list, cdpath_unknown: bool = False) -> str | None:
    """Working directory after `cd`/`pushd`/`popd`; None once it can't be known.

    `dirs` is the pushd stack; a "?" entry means a stack operation we didn't model.
    """
    prog, args = words[0], words[1:]
    odd = [a for a in args if a.startswith(("-", "+")) and a not in {"-", "--"}]
    operands = [a for a in args if not a.startswith(("-", "+")) or a == "-"]
    if prog == "cd":
        if [a for a in odd if a != "-L"] or len(operands) > 1:
            return None  # -P/-e/-@ resolve symlinks differently; extra operands are an error
    elif odd or (prog == "pushd" and len(operands) != 1) or (prog == "popd" and args):
        dirs[:] = ["?"]  # rotations, -n, bare swap, odd shapes
        return None
    if prog == "popd":
        return None if "?" in dirs or not dirs else dirs.pop()
    target = operands[0] if operands else None
    if prog == "pushd":
        dirs.append(cur)
    if target is not None and not cdpath_unknown:
        target = expand_home(target, _CD_HOME)
    if target is None or target == "-" or target.startswith("~") or re.search(r"[$`*?\[(]", target):
        return None
    if (cdpath_unknown or os.environ.get("CDPATH")) and not target.startswith(("/", "./", "../")) and target not in {".", ".."}:
        return None  # an inherited CDPATH can send a bare `cd x` anywhere
    joined = absjoin(target, cur)
    return None if joined is None else os.path.normpath(joined)


def reads_stdin(operand: str, cur: str | None) -> bool:
    """`-`, or anything that resolves under /dev or /proc from where the shell is (symlinks included)."""
    if operand == "-":
        return True
    path = absjoin(re.sub(r"/{2,}", "/", operand), cur)
    if path is None:
        return True  # relative to a directory we can't know
    return any(posix_view(p).startswith(("/dev/", "/proc/")) for p in (os.path.normpath(path), os.path.realpath(path)))


def posix_view(path: str) -> str:
    """A native path as Git Bash spells it under its own root (`C:\\Program Files\\Git\\dev\\x` is `/dev/x`).
    Unchanged on other systems."""
    if not WINDOWS:
        return path
    p, root = slashes(path), msys_root()
    if root and p.lower().startswith(root.lower() + "/"):
        return p[len(root):]
    return p


def shell_input(prog: str, args: list[str], cur: str | None) -> tuple[str, str | None]:
    """Where a shell gets its commands: ("script", text) for -c, ("stdin", None), or ("file", None)."""
    if prog in {"source", "."}:
        if args[:1] and reads_stdin(args[0], cur):
            return "stdin", None
        return "file", args[0] if args else None
    i, c_flag, s_flag = 0, False, False
    while i < len(args):
        w = args[i]
        if w == "--":
            i += 1
            break
        if w == "-":
            break
        if w.startswith("--"):
            i += 2 if w in SHELL_OPT_WITH_ARG else 1
        elif w[0] in "-+" and len(w) > 1:
            if w[0] == "-":
                c_flag = c_flag or "c" in w[1:]
                s_flag = s_flag or "s" in w[1:]
            wants = sum(c in "oO" for c in w[1:])  # each o/O in the cluster takes the next argument
            if i + wants >= len(args) and wants:
                raise Blocked(f"`{prog} {w}` is missing its value; can't tell what it runs")
            i += 1 + wants
        else:
            break
    operands = args[i:]
    if c_flag:
        if not operands:
            raise Blocked(f"`{prog} -c` without a script can't be checked")
        return "script", operands[0]
    if s_flag or not operands or reads_stdin(operands[0], cur):
        return "stdin", None
    return "file", operands[0]


def check_find(args: list[str], root: str, role: str, depth: int, cur: str | None) -> None:
    """`find -delete` is an rm -r over the start points; `-exec CMD {} ;` runs CMD on them."""
    i = 0
    while i < len(args) and re.match(r"^-([HLP]|[DO]\w*)$", args[i]):
        i += 1
    roots = []
    while i < len(args) and not args[i].startswith(("-", "(", "!")):
        roots.append(args[i])
        i += 1
    roots = [r.rstrip("/") + "/__match__" if r != "/" else "/__match__" for r in roots or ["."]]
    exprs = args[i:]
    if "-delete" in exprs:
        for r in roots:
            check_words(["rm", "-r", r], root, role, depth + 1, cur)
        if role == "qa-engineer" and not all(scratch(r, root, cur) for r in roots):
            raise Blocked("qa-engineer may only create new files, not delete existing ones")
    for j, e in enumerate(exprs):
        if e in {"-fprint", "-fprint0", "-fprintf", "-fls"} and j + 1 < len(exprs):
            check_write_target(exprs[j + 1], role, root, cur)
        if e not in {"-exec", "-execdir", "-ok", "-okdir"}:
            continue
        end = next((k for k in range(j + 1, len(exprs)) if exprs[k] in {";", "+"}), len(exprs))
        for r in roots:
            words, outputs, assigns = program_ex([w.replace("{}", r) for w in exprs[j + 1:end]])
            check_words(words, root, role, depth + 1, cur, None, outputs, assigns=assigns)


def load_protected(root: str) -> list[str]:
    """`protected_paths` from <cwd>/.claude/engineering-team.json (a missing or unreadable file protects nothing)."""
    try:
        with open(os.path.join(root, ".claude", "engineering-team.json"), encoding="utf-8") as f:
            value = json.load(f).get("protected_paths")
    except (OSError, ValueError, AttributeError):
        return []
    if isinstance(value, str):
        value = [value]
    return [v for v in value if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def glob_regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z", re.I if WINDOWS else 0)  # Windows paths compare without case


def is_protected(path: str, root: str, cur: str | None) -> bool:
    patterns = load_protected(root)
    if not patterns:
        return False
    full = absjoin(path, cur)
    if full is None:
        return True  # can't tell where a relative path lands, and something here is protected
    real_root = os.path.realpath(root)
    try:
        rel = slashes(os.path.relpath(os.path.realpath(full), real_root))
    except ValueError:
        return False  # another drive: outside the project
    if rel == ".." or rel.startswith("../"):
        return False
    prefixes = []
    for spelled in dict.fromkeys((rel, fs_spelling(rel))):  # as written, and as Windows reads it
        parts = spelled.split("/")
        prefixes += ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
    for pat in patterns:
        pat = pat.strip()
        while pat.startswith("./"):
            pat = pat[2:]
        pat = pat.rstrip("/")
        if pat in {"", "."}:
            return True
        for variant in {pat, pat[:-3] if pat.endswith("/**") else pat}:  # `dir/**` protects `dir` itself too
            rx = glob_regex(variant)
            if any(rx.match(pre) for pre in prefixes):
                return True
    return False


def in_plugin_data(path: str, cur: str | None) -> bool:
    """A path inside the plugin's data dir (the developer's workflow profile lives there).

    The hook gets CLAUDE_PLUGIN_DATA in its environment; the agent's shell doesn't, so a path that
    spells the variable or the data dir's usual location is treated as inside it too."""
    p = path.strip().strip("'\"")
    if "CLAUDE_PLUGIN_DATA" in p or re.search(r"(^|/)\.claude/plugins/data(/|$)", fs_spelling(p), re.I):
        return True
    full = absjoin(p, cur)
    if full is not None and re.search(r"/\.claude/plugins/data(/|$)", fs_spelling(os.path.normpath(full)), re.I):
        return True  # a relative path after `cd ~/.claude/plugins` lands there too
    data = os.environ.get("CLAUDE_PLUGIN_DATA", "").strip()
    if not data or not os.path.isabs(data):
        return False
    if p == "~" or p.startswith("~/"):
        p = os.path.expanduser(p)
    return inside(absjoin(p, cur), data)


def in_tool_home(path: str, cur: str | None) -> bool:
    """User-level files that decide what runs for the Lead and for this hook: Claude Code's own
    config (`~/.claude`, `~/.claude.json`, $CLAUDE_CONFIG_DIR), installed plugins (this hook's code
    included), the folders `find-python.sh` picks an interpreter from and the shim folders on PATH.
    A subagent never needs to write there.

    Compared case-insensitively (macOS), with shell globs expanded the way the shell will, and a
    relative path into a Python or `.local` folder is blocked when the directory is unknown."""
    home = os.environ.get("HOME", "")
    if not os.path.isabs(home):
        return False
    p = path.strip().strip("'\"")
    full = absjoin(expand_home(p, home), cur)
    if full is None:
        return re.match(r"^(\./)?\.(pyenv|asdf|local)(/|$)", p) is not None
    if WINDOWS:
        full = full.replace("/", os.sep)
    h = os.path.realpath(home).lower()
    whole = [os.path.join(h, os.path.normpath(d.lower())) for d in TOOL_HOME_DIRS]  # nothing in these is a subagent's
    for var in ("PYENV_ROOT", "UV_PYTHON_INSTALL_DIR", "CLAUDE_CONFIG_DIR"):
        v = os.environ.get(var, "")
        if os.path.isabs(v):
            whole.append(os.path.realpath(v).lower())
    # Folders on PATH under HOME (`~/.local/bin`): only an interpreter name there can hijack the hook.
    on_path = {os.path.realpath(x).lower() for x in os.environ.get("PATH", "").split(os.pathsep)
               if os.path.isabs(x)} | {os.path.join(h, ".local", "bin")}
    on_path = {d for d in on_path if d.startswith(h + os.sep)}
    cands = [full]
    if re.search(r"[*?\[]", full):  # the shell expands these; look at every file they could name
        parts = full.split(os.sep)  # as written: normpath would fold a `..` that follows a wildcard
        wild = [i for i, c in enumerate(parts) if re.search(r"[*?\[]", c)]
        # `..`, or a part that can match it (`.*`, `.[.]`): where it lands depends on the matches.
        if any(c == ".." or (c.startswith((".", "[")) and fnmatch.fnmatchcase("..", c)) for c in parts[wild[0]:]):
            return True
        if "**" in full or len(wild) > 2:
            # Too deep to expand inside the hook's time limit. Block it when its fixed part (symlinks
            # resolved) is, or leads into, a guarded folder. A symlink inside a deep wildcard part is a
            # known gap (docs/limitations.md).
            prefix = os.path.realpath(os.sep.join(parts[:wild[0]]) or os.sep).lower()
            guarded = whole + [os.path.join(h, f) for f in TOOL_HOME_FILES] + sorted(on_path)
            if any(g == prefix or g.startswith(prefix.rstrip(os.sep) + os.sep) or prefix.startswith(g + os.sep)
                   for g in guarded):
                return True
        else:  # at most two wildcard parts: expand, and judge every file they name
            found = list(itertools.islice(glob.iglob(full), GLOB_CAP + 1))
            if len(found) > GLOB_CAP:
                return True  # too many to judge: block rather than guess
            cands += found
    for cand in cands:
        real = os.path.realpath(cand).lower()
        if any(real == w or real.startswith(w + os.sep) for w in whole) or real in {
                os.path.join(h, f) for f in TOOL_HOME_FILES}:
            return True
        if os.path.dirname(real) in on_path and os.path.basename(real).startswith("python"):
            return True
    return False


def in_run_records(path: str, cur: str | None) -> bool:
    """A path inside `.etk/` (run ledgers: gates, permissions, release actions). Only the Lead writes them."""
    p = path.strip().strip("'\"")
    # Case-insensitive filesystems (macOS, Windows) treat `.ETK` as `.etk`; a glob such as
    # `.e*` can expand to it too.
    # Windows also reads `.etk.`, `.etk ` and `.etk::$DATA` as `.etk`, and `\` as a separator.
    for v in (p, fs_spelling(p)):
        if re.search(r"(^|/)\.etk(/|$)", v, re.I) or any(
                part.startswith(".") and re.search(r"[*?\[]", part) and fnmatch.fnmatch(".etk", part.lower())
                for part in v.split("/")):  # a bare `*` doesn't match dotfiles in the shell
            return True
    full = absjoin(p, cur)
    return full is not None and re.search(r"/\.etk(/|$)", fs_spelling(os.path.realpath(full)), re.I) is not None


def in_git_control(path: str, cur: str | None) -> bool:
    """`.git/config` or a file under `.git/hooks/`: writing them changes where pushes go or what runs on
    the Lead's next commit/push, the same as the `git config` keys check_git refuses."""
    p = path.strip().strip("'\"")
    variants = []
    full = absjoin(p, cur)
    # As written, its absolute form, and with links and Windows short names (`GIT~1`) resolved.
    for spelled in (p, full, os.path.realpath(full) if full is not None else None):
        if spelled is not None:
            norm = slashes(os.path.normpath(spelled))
            variants += [norm, fs_spelling(norm).lower()]  # `.GIT/Config`, `.git./config` on Windows
    for v in variants:
        parts = v.split("/")
        if any(a == ".git" and b in {"config", "config.worktree", "hooks", "info"}
               for a, b in zip(parts, parts[1:])):
            return True
        if any(a == ".git" and b == "worktrees" and c in {"config", "config.worktree"}
               for a, b, c in zip(parts, parts[1:], parts[3:])):
            return True
        if parts[-1:] == [".gitconfig"] or any(a == "git" and b in {"config", "attributes", "ignore"}
                                               and i > 0 and parts[i - 1] == ".config"
                                               for i, (a, b) in enumerate(zip(parts, parts[1:]))):
            return True
    return False


def check_protected(path: str, root: str, cur: str | None) -> None:
    if WINDOWS:
        spelled = slashes(path.strip().strip("'\"")).lower()
        # `\\?\...` and `\\.\...` (long-path, device, volume GUID) and `\\localhost\C$\...` reach the same
        # files under names the other checks don't compare. A subagent never needs them.
        if spelled.startswith(("//?/", "//./")):
            raise Blocked(f"`{path}` uses a Windows device path; spell it with its drive letter (`C:\\...`)")
        if re.match(r"^//[^/]+/[a-z]\$(/|$)", spelled):
            raise Blocked(f"`{path}` goes through an admin share; spell the path with its drive letter")
        # A short name (`GIT~1`) can only be resolved where the folder is known.
        if absjoin(path, cur) is None and re.search(r"(^|/)[^/.~]{1,6}~\d+(\.[^/.]{0,3})?(/|$)", spelled):
            raise Blocked(f"`{path}` uses a short (8.3) name after a `cd` that can't be resolved; use the long name")
    if in_git_control(path, cur):
        raise Blocked(f"`{path}` is git's config or hooks; only the Lead changes where pushes go or what git runs")
    if in_run_records(path, cur):
        raise Blocked(f"`{path}` is an ETK run record; only the Lead writes the ledger")
    if in_plugin_data(path, cur):
        raise Blocked(f"`{path}` is in the plugin data dir (the developer's workflow profile); only the Lead "
                      f"records workflow profile / release decisions")
    if in_tool_home(path, cur):
        raise Blocked(f"`{path}` is Claude Code's settings, an installed plugin or a Python install; "
                      "only the user changes those")
    if is_protected(path, root, cur):
        raise Blocked(f"`{path}` is listed in protected_paths (.claude/engineering-team.json); ask the user first")


def check_write_target(target: str, role: str, root: str, cur: str | None) -> None:
    """A file a redirect (or `time -o`) will write."""
    check_protected(target, root, cur)
    if is_secret(target):
        raise Blocked(f"writing to `{target}` (looks like a secrets file)")
    if role in READ_ONLY_ROLES or role in DOCS_ONLY_ROLES:
        if target not in SAFE_SINKS and not scratch(target, root, cur):
            raise Blocked(f"{role} is read-only; it reports findings and the developer changes files")
    elif role == "qa-engineer" and target not in SAFE_SINKS and writes_existing(target, root, cur):
        raise Blocked("qa-engineer may only create new files, not change existing ones")


def callback_scripts(prog: str, args: list[str]) -> list[str]:
    """Command strings handed to builtins that run them later (mapfile -C, complete -C, bind -x)."""
    flag = {"mapfile": "C", "readarray": "C", "complete": "C", "bind": "x"}.get(prog)
    out = []
    for i, w in enumerate(args):
        if flag is None or not w.startswith("-") or w.startswith("--") or flag not in w[1:]:
            continue
        if w.endswith(flag) and i + 1 < len(args):
            out.append(args[i + 1])
        elif not w.endswith(flag):
            out.append(w[w.index(flag) + 1:])
    if prog == "bind":
        out = [v[v.rfind('":') + 2:] if '":' in v else v.split(":", 1)[-1] for v in out]
    return out


def etk_program(words: list[str]) -> tuple[int, str] | None:
    """(index, entry point file) when what this command RUNS is an ETK script: the program itself, or the
    script or module given to Python or a shell. None when such a name is only an argument."""
    prog = prog_name(words[0]) if words else ""
    python = re.fullmatch(r"(python|pypy)[\d.]*", prog) is not None
    if not python and prog not in SHELLS and prog not in {"source", "."}:
        return (0, prog) if prog in ETK_ENTRYPOINTS | {"etk_profile.py"} else None
    k = 1
    while k < len(words):
        w = words[k]
        if w == "--":
            k += 1
            break
        if len(w) < 2 or w[0] not in "-+":
            break
        if w.startswith("--"):
            k += 2 if w in {"--rcfile", "--init-file", "--check-hash-based-pycs"} else 1
            continue
        if python:
            flag = re.match(r"-[A-Za-z]*?([mcXW])", w)
            if flag:
                value = w[flag.end():]
                if flag[1] == "c":
                    return None
                if flag[1] == "m":
                    if not value:
                        k += 1
                        value = words[k] if k < len(words) else ""
                    name = value.rsplit(".", 1)[-1].lower() + ".py"
                    return (k, name) if name in {"etk_run.py", "etk_profile.py"} else None
                k += 1 if value else 2
                continue
        elif "c" in w[1:] and w[0] == "-":
            return None  # the -c script is checked on its own
        k += 2 if not python and w[-1] in "oO" else 1
    if k >= len(words):
        return None
    base = file_name(words[k])
    return (k, base) if base in ETK_ENTRYPOINTS | {"etk_profile.py"} else None


def file_name(word: str) -> str:
    """The file name a word opens, folded the way the filesystem compares it (`ETK.SH`, and on Windows
    `etk_run.py.`, open the same file)."""
    return fs_spelling(re.split(r"[\\/]", word)[-1]).lower()


def etk_name(words: list[str], k: int, run: tuple[int, str] | None) -> str:
    """The ETK file word k stands for: what runs, a plain mention, or a module spelling (`-metk_run`,
    `-m scripts.etk_run`) behind a program the guard doesn't parse."""
    if run is not None and run[0] == k:
        return run[1]
    w = words[k]
    if w.startswith(("-m", "--module=")):
        module = w[2:].lstrip("=") if w[1] == "m" else w[len("--module="):]
    else:
        module = w if k and re.fullmatch(r"-[A-Za-z]*m|--module", words[k - 1]) else ""
    name = module.rsplit(".", 1)[-1].lower() + ".py"
    return name if name in {"etk_run.py", "etk_profile.py"} else file_name(w)


def shell_strings(prog: str, words: list[str], k: int) -> list[list[str]]:
    """Shell text a launcher is given: the value of `-c`/`--call`, or a command word that is a whole command
    line (`pixi run "git push"`). Only the launcher's own options and its command word count: what follows
    the command (`jest -t "a > b"`) is that program's argument. With a shell-mode flag among those options
    every spaced word after it is shell text."""
    found = []
    shell_from = None

    def option(i: int) -> int:
        """Record what option i hands to a shell; returns how many extra words it takes."""
        nonlocal shell_from
        w = words[i]
        attached = re.match(r"(?:--call=|-c=?)(.+)", w, re.S)
        if w not in {"-c", "--call", "--shell-mode"} and not attached:
            return 0
        shell_from = i if shell_from is None else shell_from
        if attached:
            found.append(["sh", "-c", attached[1]])
        elif prog in {"npx", "npm"} and w != "--shell-mode" and i + 1 < len(words):
            found.append(["sh", "-c", words[i + 1]])
            return 1
        return 0

    for i in range(1, k - 1):  # before the keyword: `npm --call="..." exec`, `pnpm -c exec`
        if words[i].startswith("-"):
            option(i)
    while k < len(words):
        w = words[k]
        if w == "--":
            k += 1
            break
        if not w.startswith("-"):
            break
        taken = option(k)
        if not taken and w in LAUNCHER_VALUE_OPTS:
            taken = 1
        elif not taken and "=" not in w and w not in LAUNCHER_FLAGS | {"-c", "--shell-mode"} and not w.startswith("-c"):
            after = words[k + 2] if k + 2 < len(words) and not words[k + 1].startswith("-") else ""
            if not after.startswith("-") and re.search(r"\s", after):  # unknown option: the next word may be its value
                found.append(["sh", "-c", " ".join(words[k + 2:])])
            if k + 2 < len(words) and words[k + 2].startswith(("-c", "--call", "--shell-mode")):
                option(k + 2)  # `--unknown value -c "..."`
        k += 1 + taken
    if k < len(words) and re.search(r"\s", words[k]):
        found.append(["sh", "-c", " ".join(words[k:])])
    if shell_from is not None:
        found += [["sh", "-c", " ".join(words[i:])] for i in range(shell_from + 1, len(words))
                  if not words[i].startswith("-") and re.search(r"\s", words[i])]
    return found


def launched(words: list[str]) -> list[list[str]]:
    """The commands `uv run`, `npx`, `bundle exec` and the like may start. An option can take the next word
    as its value, so every word that follows an option is tried too, up to the first that can't be a value."""
    prog = prog_name(words[0]) if words else ""
    if prog not in LAUNCHERS and prog not in DIRECT_LAUNCHERS:
        return []
    found = []
    if prog == "nix":
        for i, w in enumerate(words[:-1]):
            if w in {"-c", "--command"}:
                found.append(words[i + 1:])
    if prog == "nix" and "run" in words:  # `nix run nixpkgs#git -- push`: the package names the program
        rest = words[words.index("run") + 1:]
        target = next((x for x in rest if "#" in x), None)
        if target is not None:
            args = rest[rest.index("--") + 1:] if "--" in rest else rest[rest.index(target) + 1:]
            found.append([target.rsplit("#", 1)[1].rsplit(".", 1)[-1], *args])
    anchors = [0] if prog in DIRECT_LAUNCHERS else []
    anchors += [i for i, w in enumerate(words) if i and w in LAUNCHERS.get(prog, ())]  # every one: it may be a value
    for run in anchors:
        if prog in SHELL_LAUNCHERS:
            found += shell_strings(prog, words, run + 1)
        for k in range(run + (2 if prog == "direnv" else 1), len(words)):  # `direnv exec DIR cmd`
            if words[k].startswith("-"):
                continue
            first = re.sub(r"^[\w.-]+:", "", words[k]) if prog == "hatch" else words[k]  # `hatch run ENV:cmd`
            found.append([first, *words[k + 1:]])
            if any(re.fullmatch(r"-[A-Za-z]*m|--module", x) for x in words[run + 1:k]) and prog == "uv":
                found.append(["python", "-m", first, *words[k + 1:]])  # `uv run -m --frozen MODULE`
            if not words[k - 1].startswith("-") or words[k - 1] == "--":
                break
    return found


def check_etk_state(words: list[str]) -> None:
    """Only the Lead changes the workflow profile or writes the run ledger.

    Where an ETK script is what runs, only the reading subcommands pass. Where its name is just an
    argument of something else, which may still be a wrapper that runs it, known writing verbs block."""
    run = etk_program(words)
    for k, w in enumerate(words):
        ran = run is not None and run[0] == k
        base = etk_name(words, k, run)
        rest = words[k + 1:]
        if base == "etk.sh" and rest[:1] in (["profile"], ["run"]):
            base, rest = ("etk_profile.py" if rest[0] == "profile" else "etk_run.py"), rest[1:]
        if base == "etk_profile.py":
            hit = any(x in PROFILE_WRITES for x in rest)  # `--data DIR` can sit anywhere: any write verb counts
        elif base == "etk_run.py":
            sub = next((x for x in rest[rest[:1] == ["run"]:] if not x.startswith("-")), "")
            if ran:  # fail closed: no visible subcommand (xargs adds it later) is not a read
                hit = sub not in LEDGER_READS and not (not sub and {"-h", "--help"} & set(rest))
            else:
                hit = sub in LEDGER_WRITES
        else:
            continue
        if hit:
            raise Blocked("only the Lead records workflow profile / release decisions; report what you found "
                          "to the Lead instead")


def etk_exec_command(words: list[str]) -> list[str] | None:
    """The command `etk.sh exec GATE --type T -- CMD...` will run, or None if this isn't that.

    The entry point can sit behind interpreter options (`python3 -u etk_run.py exec ...`). An `exec`
    that isn't right after it can't be told apart from the real thing, so that is blocked too."""
    run = etk_program(words)
    for k, w in enumerate(words):
        if etk_name(words, k, run) not in ETK_ENTRYPOINTS:
            continue
        rest = words[k + 1:]
        if rest[:1] == ["exec"]:
            rest = rest[1:]
            if "--" not in rest:
                raise Blocked("`etk exec` without `-- <command>` can't be checked")
            return rest[rest.index("--") + 1:]
        if "exec" in rest:
            raise Blocked("`etk exec` with options before `exec` can't be checked; put `exec` right after the script")
    return None


def check_words(words: list[str], root: str, role: str, depth: int, cur: str | None, seg: Seg | None = None,
                outputs: list[str] | None = None, created: set | None = None,
                assigns: list[str] | None = None) -> None:
    """Judge one simple command (already stripped of wrappers and shell keywords).

    `assigns` are the NAME=VALUE words program_ex() stripped from in front of it."""
    read_only = role in READ_ONLY_ROLES or role in DOCS_ONLY_ROLES
    create_only = role == "qa-engineer"
    check_assigned(assigns or [], words, role)
    if not words:
        return
    redirs = seg.redirs if seg else []
    outputs = outputs or []
    created = created or set()
    prog = prog_name(words[0])
    if prog in WINDOWS_LAUNCHERS:
        raise Blocked(f"`{words[0]}` runs commands the guard can't read (cmd, PowerShell, WSL or a new window); "
                      f"run them in this Bash shell directly")
    if prog == "eval":
        check_bash(" ".join(words[1:]), root, role, depth + 1, cur)
        return
    for command in launched(words):
        inner_words, _, inner_assigns = program_ex(command)
        check_words(inner_words, root, role, depth + 1, cur, assigns=inner_assigns)
    check_etk_state(words)
    inner = etk_exec_command(words)
    if inner is not None:
        if read_only:
            raise Blocked(f"{role} is read-only; it can't run gate commands through `etk exec`")
        inner_words, _, inner_assigns = program_ex(inner)
        check_words(inner_words, root, role, depth + 1, cur, assigns=inner_assigns)
    if prog == "trap":
        ops = [w for w in words[1:] if w != "--"]
        if ops[:1] not in (["-l"], ["-p"]):
            if any(re.sub(r"^SIG", "", x.upper()) in {"DEBUG", "RETURN", "ERR", "EXIT", "0"} for x in ops[1:]):
                raise Blocked("`trap` on EXIT/ERR/DEBUG/RETURN runs code later that can't be checked")
            if ops and ops[0] != "-":
                check_bash(ops[0], root, role, depth + 1, None)  # runs later, from wherever we are then
    for script in callback_scripts(prog, words[1:]):
        check_bash(script, root, role, depth + 1, cur)
    if prog in SHELLS or prog in {"source", "."}:
        mode, script = shell_input(prog, words[1:], cur)
        if mode == "file" and script is not None and os.path.normpath(script) in created:
            raise Blocked(f"`{script}` is created earlier in this command; it could be a link to stdin, so the "
                          f"guard can't tell what it runs")
        if mode == "script":
            check_bash(script, root, role, depth + 1, cur)
        elif mode == "stdin":
            if seg is None or not (seg.heredocs or seg.herestrings):
                raise Blocked(f"`{prog}` reading commands from stdin can't be checked; pass a script file or use -c")
            for text in seg.herestrings + [body for body, _ in seg.heredocs]:
                check_bash(text, root, role, depth + 1, cur)
    if prog == "find":
        check_find(words[1:], root, role, depth, cur)
    check_deploy(words)
    targets = dest_operands(prog, words[1:]) if prog in SHELL_WRITERS else []
    if prog == "sed" and any(w == "--in-place" or w.startswith(("--in-place=", "-i")) for w in words[1:]) \
            or (re.match(r"^(perl|ruby)[\d.]*$", prog) and any(PERL_INPLACE.match(w) for w in words[1:])):
        targets = [w for w in words[1:] if not w.startswith("-")]
    for t in targets:
        if is_secret(t):
            raise Blocked(f"writing to `{t}` (looks like a secrets file)")
    if prog in SHELL_WRITERS:
        for t in write_operands(prog, words[1:]) + targets:
            check_protected(t, root, cur)
    else:
        for t in targets:
            check_protected(t, root, cur)
    if prog == "git":
        check_git(words[1:], root, cur)
    if prog == "rm":
        check_rm(words[1:], root, cur)
    if prog == "mv" and any(git_dir_path(w, cur) for w in words[1:] if not w.startswith("-")):
        raise Blocked("moving a .git directory would damage the repository")
    for target in redirect_targets(redirs) + outputs:
        check_write_target(target, role, root, cur)
    if create_only:
        if (prog in SHELL_WRITERS and any(writes_existing(t, root, cur) for t in write_operands(prog, words[1:]))) \
                or (prog == "sed" and any(w.startswith("-i") for w in words[1:])):
            raise Blocked("qa-engineer may only create new files, not change existing ones")
        qa_reason = rewrites_files(words) or (
            git_read_only_reason(words[1:], qa=True) if prog == "git" else None)
        if qa_reason:
            raise Blocked(f"qa-engineer may only create new files ({qa_reason})")
    if read_only:
        words = real_tool(words)
        prog = prog_name(words[0])
        ops = write_operands(prog, words[1:])
        writes = prog in SHELL_WRITERS and not (ops and all(scratch(t, root, cur) for t in ops))
        extra = rewrites_files(words) or read_only_extra_reason(words, root, cur)
        if writes or extra:
            raise Blocked(f"{role} is read-only; it reports findings and the developer changes files"
                          + (f" ({extra})" if extra else ""))


def unknown_git_option(sub: str, rest: list[str]) -> str | None:
    """The first option that isn't on the subcommand's list of known read-only ones."""
    allowed = GIT_OPTION_ALLOW.get(sub)
    if allowed is None:  # no list for this subcommand: any option is unknown
        before_paths = rest[:rest.index("--")] if "--" in rest else rest
        return next((a for a in before_paths if a.startswith("-") and a != "-"), None)
    for a in rest:
        if a == "--":
            break
        if not a.startswith("-") or a == "-":
            continue
        name = a.split("=", 1)[0]
        if name in allowed or re.match(r"^-\d+$", a):
            continue
        if not a.startswith("--") and (name[:2] in allowed and name[:2] in SHORT_WITH_VALUE
                                       or all(f"-{c}" in allowed for c in a[1:])):
            continue
        return a
    return None


def git_read_only_reason(args: list[str], qa: bool = False) -> str | None:
    """Why this git command isn't read-only, or None. Subcommands outside an allowlist are refused."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C":
            i += 2
        elif args[i] in {"--no-pager", "--no-optional-locks"}:
            i += 1
        else:
            return f"`git {args[i]}` can run programs or change which repository is read"
    if i >= len(args):
        return None
    sub, rest = args[i], args[i + 1:]
    bad = unknown_git_option(sub, rest)
    if bad:
        return f"`git {sub} {bad}` isn't an option the guard knows to be read-only"
    if sub in GIT_READ or (qa and sub in QA_GIT):
        return None
    if qa and sub == "worktree" and rest[:1] in (["add"], ["remove"], ["list"]):
        return None
    if sub == "branch" and all(a in LIST_FLAGS or not a.startswith("-") for a in rest) \
            and (not [a for a in rest if not a.startswith("-")] or set(rest) & {"-l", "--list", "--contains", "--merged",
                                                                                "--no-merged", "--points-at"}):
        return None
    if sub == "tag" and all(a.split("=", 1)[0] in LIST_FLAGS for a in rest):
        return None
    if sub == "remote" and rest[:1] in ([], ["-v"], ["-vv"], ["show"], ["get-url"]):
        return None
    if sub == "worktree" and rest[:1] == ["list"]:
        return None
    if sub == "stash" and rest[:1] in (["list"], ["show"]):
        return None
    if sub == "reflog" and rest[:1] in ([], ["show"], ["exists"]):
        return None
    if sub == "submodule" and rest[:1] in ([], ["status"], ["summary"]):
        return None
    if sub == "config" and len(rest) == 1 and not rest[0].startswith("-"):
        return None  # `git config user.name` only reads
    if sub == "config" and set(rest) & {"--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin"} \
            and not set(rest) & {"--add", "--unset", "--unset-all", "--replace-all", "--edit", "-e"}:
        return None
    return f"`git {sub}` can change the repository or working tree"


def rewrites_files(words: list[str]) -> str | None:
    """In-place editors, formatters that write, and test runs that rewrite snapshots."""
    words = real_tool(words)
    prog = prog_name(words[0])
    args = words[1:]
    rest = [w for w in args if not w.startswith("-") and w not in {"exec", "dlx", "run"}]
    tool = prog_name(rest[0]) if prog in {"npx", "pnpx", "bunx", "pnpm", "yarn", "uvx", "pipx"} and rest else prog
    if (prog == "sed" and any(w.startswith("-i") or w.startswith("--in-place") for w in args)) \
            or (re.match(r"^(perl|ruby)[\d.]*$", prog) and any(PERL_INPLACE.match(w) for w in args)) \
            or any(w in {"--write", "--fix", "--apply", "--apply-unsafe"} or w.startswith(("--write=", "--fix="))
                   for w in args) \
            or (any(tool == name and (flag is None or flag in args) for name, flag in FORMATTER_WRITE)
                and not any(w in {"--check", "-check", "--diff", "--check-only", "-l", "--list-different"} for w in args)):
        return "it edits files in place"
    if any(w in SNAPSHOT_FLAGS or w.startswith("--update-snapshots=") for w in args) \
            or ("-u" in args and (tool in {"jest", "vitest", "ava", "tap"} or prog in {"npm", "pnpm", "yarn", "bun", "npx"})):
        return "it rewrites test snapshots"
    return None


def read_only_extra_reason(words: list[str], root: str, cur: str | None) -> str | None:
    """Mutations a read-only role must not make that the generic writer checks don't see."""
    prog = prog_name(words[0])
    args = words[1:]
    if prog == "git":
        return git_read_only_reason(args)
    pos = positionals(args, PKG_OPTS)
    if prog == "yarn" and not pos and not any(a in {"--version", "-v", "--help", "-h"} for a in args):
        return "bare `yarn` installs dependencies"
    if pos and pos[0] in INSTALL_SUBS.get(prog, set()):
        return f"`{prog} {pos[0]}` installs or changes packages"
    if prog == "go" and pos[:1] == ["mod"] and pos[1:2] and pos[1] != "graph" and pos[1] != "why":
        return "`go mod` rewrites go.mod"
    if prog == "uv" and pos[:2] == ["pip", "install"]:
        return "`uv pip install` installs packages"
    if prog in {"awk", "gawk", "mawk"} and ("inplace" in args or "-iinplace" in args):
        return "`awk -i inplace` edits files"
    if prog == "curl":
        outs = []
        for k, a in enumerate(args):
            if a in {"-o", "--output"} or (re.match(r"^-[a-zA-Z]+$", a) and a.endswith("o")):
                outs += args[k + 1:k + 2]  # -o FILE, or a cluster ending in o like -sSLo FILE
            elif a.startswith("--output="):
                outs.append(a.split("=", 1)[1])
        if any(o != "-" and o not in SAFE_SINKS and not scratch(o, root, cur) for o in outs):
            return "`curl -o` writes a file"
        if any(a in {"-O", "--remote-name", "--remote-name-all", "-T", "--upload-file"}
               or (re.match(r"^-[a-zA-Z]+$", a) and ("O" in a or "T" in a)) for a in args):
            return "`curl -O`/`-T` writes or uploads files"
    if prog == "wget":
        outs = [args[k + 1] for k, a in enumerate(args) if k + 1 < len(args) and (
            a in {"-O", "--output-document", "-P", "--directory-prefix"}
            or (re.match(r"^-[a-zA-Z]+$", a) and a[-1] in "OP"))]  # -qO FILE
        outs += [a.split("=", 1)[1] for a in args if a.startswith(("--output-document=", "--directory-prefix="))]
        outs += [m.group(1) for m in (re.match(r"^-[a-zA-Z]*[OP](.+)$", a) for a in args) if m]  # -O- / -qO-
        if "--spider" not in args and (not outs or any(
                o != "-" and o not in SAFE_SINKS and not scratch(o, root, cur) for o in outs)):
            return "`wget` saves files"
    if prog in {"tar", "bsdtar"}:
        first = args[0] if args else ""
        modes = set(first.lstrip("-")) if first and not first.startswith("--") else set()
        if modes & set("xcruA") or any(a in {"--extract", "--get", "--create", "--append", "--update", "--delete"}
                                       for a in args):
            return "`tar` extracts or creates archives"
    if prog == "unzip" and not any(a in {"-l", "-p", "-t", "-Z", "-v"} for a in args):
        d = [args[k + 1] for k, a in enumerate(args) if a == "-d" and k + 1 < len(args)]
        if not d or any(not scratch(x, root, cur) for x in d):
            return "`unzip` extracts files"
    return None


def files_created(seg: Seg) -> list[str]:
    """Paths this command may create or replace: link/copy/move destinations, tee, redirect targets."""
    words = program(seg.words)
    out = redirect_targets(seg.redirs)
    if words and prog_name(words[0]) in {"ln", "mv", "cp", "install", "tee", "touch", "dd"}:
        out += [w for w in words[1:] if not w.startswith("-")] + [w[3:] for w in words[1:] if w.startswith("of=")]
    return out


def check_assigned(assigns: list[str], words: list[str], role: str) -> None:
    """Variables a command sets that run code, redirect git, or rewrite snapshots."""
    assigned = variables_set(assigns, words)
    check_startup_hook_vars(assigned)
    if role in READ_ONLY_ROLES or role in DOCS_ONLY_ROLES or role == "qa-engineer":
        if any(GIT_ENV_HOOKS.match(w) for w in assigned):
            raise Blocked(f"{role} may not set git environment that runs programs or changes config")
        if any(SNAPSHOT_ENV.match(w) for w in assigned):
            raise Blocked(f"{role} may not rewrite test snapshots")


def check_bash(cmd: str, root: str, role: str, depth: int = 0, cur: str | None = UNSET) -> None:
    if depth > MAX_DEPTH:
        raise Blocked("command nests shells too deeply to check")
    if cur is UNSET:
        cur = root
    if depth == 0:
        global _CD_HOME
        _CD_HOME = safe_home(cmd)
    events = parse(cmd)
    read_only = role in READ_ONLY_ROLES or role in DOCS_ONLY_ROLES
    if (read_only or role == "qa-engineer") and WRITE_CODE.search(cmd) and any(runs_inline_code(program(e.words)) for e in events if isinstance(e, Seg)):
        raise Blocked(f"{role} may not change existing files; inline code that writes files isn't allowed")
    created = {os.path.normpath(t) for e in events if isinstance(e, Seg) for t in files_created(e)}
    dirs: list = []
    groups: list = []
    pending = False  # a cd whose success we assumed; a later `;`/`||` may run where it failed
    taint = False  # something may have set CDPATH through an expansion
    trapped = False  # a trap handler is installed: it can fire from any directory
    for seg in events:
        if seg is PUSH:
            groups.append((cur, list(dirs), pending))
            continue
        if seg is POP:
            if groups:
                cur, dirs, pending = groups.pop()
            continue
        if trapped:
            cur = None
        for body in seg.subs:
            check_bash(body, root, role, depth + 1, cur)
        for body, expands in seg.heredocs:
            if expands:  # an unquoted heredoc still runs $(...) and backticks; the rest is text
                for inner in find_subs(body):
                    check_bash(inner, root, role, depth + 1, cur)
        words, outputs, assigns = program_ex(seg.words)
        in_pipe = seg.sep in {"|", "|&"} or seg.after in {"|", "|&", "&"}
        bg_reset = pending and seg.after == "&"  # a backgrounded list runs in a subshell
        if pending and not in_pipe and seg.sep in {";", "||"}:
            cur, dirs[:], pending = None, ["?"], False
        first = prog_name(words[0]) if words else ""
        assignish = any(re.match(r"^\w+\+?=", w) for w in seg.words) or first in {
            "export", "declare", "typeset", "local", "readonly"}
        if (assignish and (seg.subs or any(re.search(r"[$`]", w) for w in seg.words))) \
                or first == "read" or (first == "printf" and "-v" in words):
            taint = True
        if any(re.search(r"\bCDPATH\b", w) for w in seg.words) and not in_pipe:
            cur = None  # `cd x` may land somewhere else entirely
        if words and prog_name(words[0]) in {"cd", "pushd", "popd"}:
            check_assigned(assigns, words, role)
            for t in [w for w in words[1:] if not w.startswith(("-", "+"))]:
                for spelled in {t, expand_home(t, _CD_HOME)}:
                    if in_run_records(spelled, cur) or in_plugin_data(spelled, cur):
                        raise Blocked(f"`cd {t}` goes into ETK run records or the plugin data dir; only the Lead "
                                      "works there (read files by their full path instead)")
            new = next_dir(words, cur, list(dirs) if in_pipe else dirs, taint)
            if not in_pipe:
                if seg.after in {";", "||"}:  # the cd may have failed, leaving us where we were
                    cur, dirs[:], pending = None, ["?"], False
                else:
                    cur, pending = new, True
            if bg_reset:
                cur, dirs[:], pending = None, ["?"], False
            continue
        if not in_pipe and any(prog_name(w) in {"cd", "pushd", "popd"} for w in words[1:]):
            cur = None  # a cd we can't attribute (find -exec cd, xargs cd): stay strict
        check_words(words, root, role, depth, cur, seg, outputs, created, assigns)
        if bg_reset:
            cur, dirs[:], pending = None, ["?"], False
        if words and prog_name(words[0]) == "trap" and not in_pipe:
            trapped = True
        if words and prog_name(words[0]) in {"eval", "source", ".", "trap"} and not in_pipe:
            cur, dirs[:] = None, ["?"]  # whatever it did to the directory isn't visible to us


def check_mcp(tool: str) -> None:
    if MCP_BROWSER.match(tool) or MCP_READ.match(tool):
        return
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tool.split("__")[-1]).lower()
    verbs = MCP_WRITE_VERBS & set(re.split(r"[_\-\s]+", name))
    if verbs:
        raise Blocked(f"MCP tool `{tool}` looks like it changes something outside the project ({sorted(verbs)[0]}); "
                      f"the user decides that")
