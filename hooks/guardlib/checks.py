"""The guard's checks: what each program may do for each role."""
from __future__ import annotations

import json
import os
import re

from guardlib.rules import *  # noqa: F401,F403
from guardlib.shell import *  # noqa: F401,F403
from guardlib.shell import _REAL, _fold

# Per-invocation memos (decide() clears them): one tool call asks git the same question once.
_GIT: dict = {}
_PROTECTED: dict = {}
# Links (`ln -s SRC DEST`) made earlier in the command being checked: DEST -> SRC.
_LINKS: dict = {}
# The top-level command being checked (what a shell write of `.npmrc` puts in it is somewhere in here).
_COMMAND: list = [None]


def reset_caches() -> None:
    _GIT.clear()
    _PROTECTED.clear()
    _LINKS.clear()
    _COMMAND[0] = None
    _REAL.clear()
    _TOOL_HOME.clear()
    _PATH_DIRS.clear()


def git_run(args: list[str], cwd: str | None, timeout: int = 5) -> tuple[int, str]:
    """(exit code, stdout) of `git ARGS` in cwd, asked once per tool call. Raises OSError or
    subprocess.TimeoutExpired when git can't be run."""
    key = (tuple(args), cwd)
    if key not in _GIT:
        import subprocess
        r = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        _GIT[key] = (r.returncode, r.stdout)
    return _GIT[key]


def project_root(cwd: str) -> str:
    """The project the call works in: the git work tree that holds cwd (found the way git finds it, by the
    nearest `.git` above, without starting git), else $CLAUDE_PROJECT_DIR when cwd is inside it, else cwd.
    A work tree at the home folder or a drive root (a dotfiles repository) is not taken as the project."""
    home = os.path.normcase(os.path.realpath(os.path.expanduser("~")))
    d = os.path.abspath(cwd)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            if os.path.normcase(os.path.realpath(d)) != home and os.path.dirname(d) != d:
                return d
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    env = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if os.path.isabs(env) and inside(cwd, env) and os.path.normcase(os.path.realpath(env)) != home:
        return env
    return cwd


def staged_by_add(rest: list[str], cur: str | None) -> list[str]:
    """Files `git add REST` would stage, from `git add --dry-run` with the same arguments."""
    import subprocess
    if cur is None:
        raise Blocked("`git add` of a folder, a pattern or everything runs after a `cd` that can't be resolved, "
                      "so the untracked files it would stage can't be listed; add paths explicitly")
    try:
        _, out = git_run(["add", "--dry-run", *rest], cur, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        raise Blocked("couldn't list the untracked files `git add` would stage to look for secrets (git failed or "
                      "timed out); add paths explicitly")
    files = []
    for line in out.splitlines():
        m = re.match(r"^add '(.*)'$", line)
        if m:
            files.append(m.group(1))
    return files


def is_ref(name: str, cwd: str | None) -> bool:
    import subprocess
    if name == "-":
        return True
    for cmd in (["rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"],
                ["for-each-ref", "--count=1", "--format=%(refname)", f"refs/remotes/*/{name}"]):
        try:
            code, out = git_run(cmd, cwd)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if code == 0 and out.strip():
            return True
    return False


def branch_exists(name: str, cwd: str | None) -> bool:
    import subprocess
    try:
        return git_run(["rev-parse", "--verify", "--quiet", f"refs/heads/{name}"], cwd)[0] == 0
    except (OSError, subprocess.TimeoutExpired):
        return True  # can't tell: assume it does


def check_checkout(rest: list[str], cwd: str | None) -> None:
    """Only switching branches or creating one is safe; anything with a path overwrites files."""
    flags = [a for a in rest if a.startswith("-") and a != "-"]
    operands = [a for a in rest if not a.startswith("-") or a == "-"]
    if "--" in rest or [f for f in flags if f not in CHECKOUT_OK_FLAGS]:
        raise Blocked("`git checkout` with paths or force/patch/merge flags discards uncommitted changes")
    if "-b" in flags or "-B" in flags:
        if len(operands) > 2:
            raise Blocked("`git checkout -b NAME` takes a branch name and an optional start point only")
        if "-B" in flags and operands and branch_exists(operands[0], cwd):
            raise Blocked(f"`git checkout -B {operands[0]}` resets an existing branch and can lose commits; "
                          f"use `-b` with a new name")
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


def git_split(args: list[str]) -> tuple[list[tuple[str, str | None]], int]:
    """git's global options as (name, value) pairs, and the index of the subcommand. git doesn't
    abbreviate these, so an option it doesn't list is an error there and can't be followed here."""
    globs, i = [], 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        name = a.split("=", 1)[0]
        if a in GIT_GLOBAL_WITH_ARG:
            globs.append((a, args[i + 1] if i + 1 < len(args) else None))
            i += 2
        elif name.startswith("--") and "=" in a and (name in GIT_GLOBAL_WITH_ARG or name in {"--exec-path", "--list-cmds"}):
            globs.append((name, a.split("=", 1)[1]))
            i += 1
        elif a in GIT_GLOBAL_FLAGS:
            globs.append((a, None))
            i += 1
        else:
            raise Blocked(f"`git {a}` is a global option the guard doesn't know, so it can't tell which subcommand "
                          f"runs")
    return globs, i


def git_operands(rest: list[str], takes_value: set) -> list[str]:
    """Words that aren't options or option values (`-m MSG`, `-am MSG`, `--message=MSG`)."""
    out, i = [], 0
    while i < len(rest):
        w = rest[i]
        if w == "--":
            out += rest[i + 1:]
            break
        if w.startswith("-") and w != "-":
            clustered = not w.startswith("--") and len(w) > 2 and f"-{w[-1]}" in takes_value and w[1:-1].isalpha()
            i += 2 if w in takes_value or clustered else 1
            continue
        out.append(w)
        i += 1
    return out


def long_opt(rest: list[str], *names: str) -> bool:
    """One of these options is given, exactly or by a unique prefix as git accepts (`--har` is `--hard`)."""
    for w in rest:
        if w == "--":
            break
        given = w.split("=", 1)[0]
        for name in names:
            if given == name or (name.startswith("--") and given.startswith("--") and len(given) > 2
                                 and name.startswith(given)):
                return True
    return False


GIT_COMMIT_VALUE = {"-m", "--message", "-F", "--file", "--author", "-t", "--template", "-C", "--reuse-message", "-c",
                    "--reedit-message", "--fixup", "--squash", "--date", "--trailer", "--cleanup",
                    "--pathspec-from-file"}
GIT_ADD_VALUE = {"--chmod", "--pathspec-from-file"}


def check_git(args: list[str], root: str, cur: str | None, role: str = "developer", depth: int = 0,
              appended: bool = False) -> None:
    globs, i = git_split(args)
    for opt, val in globs:
        if opt in {"-c", "--config-env"} and val is not None and GIT_CONFIG_GUARDED.match(val.split("=", 1)[0]):
            raise Blocked(f"`git {opt} {val}` sets an alias, remote, hook or another setting that decides what git "
                          f"runs or where it pushes; that's the Lead's call")
        if opt == "--exec-path" and val is not None:
            raise Blocked("`git --exec-path=DIR` runs git's programs from another folder; can't be checked")
        if opt == "-C" and val is not None:
            cur = absjoin(val, cur)
    if i >= len(args):
        if appended:
            raise Blocked("`xargs git` takes its subcommand from its input, so it can't be checked; "
                          "spell the git command out")
        return
    sub, rest = args[i], args[i + 1:]
    if appended and not re.fullmatch(r"[a-z][a-z0-9-]*", sub):
        raise Blocked(f"`git {sub}` gets its subcommand filled in at run time; can't be checked")

    def has(*names: str) -> bool:
        return long_opt(rest, *names)

    def short(letter: str) -> bool:
        return any(re.match(rf"^-[a-zA-Z]*{letter}", w) and not w.startswith("--") for w in rest)

    words = git_operands(rest, set())
    if sub in {"push", "send-pack", "http-push"} or (sub == "svn" and words[:1] in (["dcommit"], ["set-tree"])) \
            or (sub == "subtree" and "push" in words) or (sub == "p4" and words[:1] == ["submit"]):
        raise Blocked("pushing is up to the user; leave commits local")
    if sub == "submodule" and "foreach" in rest:
        k = rest.index("foreach") + 1
        while k < len(rest) and rest[k] in {"--recursive", "-q", "--quiet"}:
            k += 1
        if k >= len(rest):
            return
        check_bash(" ".join(rest[k:]), root, role, depth + 1, None)  # runs in each submodule, through a shell
    if sub == "bisect" and "run" in rest:
        inner, outputs, assigns = program_ex(rest[rest.index("run") + 1:])
        check_words(inner, root, role, depth + 1, cur, None, outputs, assigns=assigns)
    if sub == "submodule" and words[:1] == ["set-url"]:
        raise Blocked("`git submodule set-url` changes where the submodule pushes; leave remotes to the Lead")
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
        check_checkout(rest, cur)
    if sub in {"rm", "mv", "restore", "apply", "checkout"}:
        for w in rest:
            if not w.startswith("-"):
                check_protected(w, root, cur)
    if sub == "restore" and not (has("--staged") or short("S")) or (sub == "restore" and (has("--worktree") or short("W"))):
        raise Blocked("git restore discards uncommitted changes")
    if sub == "switch" and (has("--force", "--discard-changes") or short("f")):
        raise Blocked("switch --force discards uncommitted changes")
    if sub == "switch" and (has("--force-create") or short("C")):
        raise Blocked("`git switch -C` resets an existing branch and can lose commits; use `-c` with a new name")
    if sub == "checkout-index" and (has("--force") or short("f")):
        raise Blocked("`git checkout-index -f` overwrites files in the working tree")
    if sub == "read-tree" and (short("u") or has("--reset")):
        raise Blocked("`git read-tree -u/--reset` overwrites the working tree or the index")
    if sub == "stash" and not (rest and rest[0] in {"list", "show"}):
        raise Blocked("git stash rewrites the working tree the user is using; use a temporary worktree")
    if sub == "branch" and (short("D") or short("M") or short("C") or short("f") or has("--force")
                            or (short("d") and short("f"))):
        raise Blocked("force-deleting, force-moving or resetting a branch can lose commits; leave it to the Lead")
    if sub == "worktree" and rest[:1] == ["remove"] and (has("--force") or short("f")):
        raise Blocked("force-removing a worktree discards its changes; leave cleanup to the Lead")
    if sub == "rebase":
        raise Blocked("history rewrites are the Lead's call, not a subagent's")
    if sub == "commit" and has("--amend"):
        raise Blocked("amending rewrites history; make a new commit")
    if sub in {"filter-branch", "filter-repo", "update-ref", "replace"}:
        raise Blocked("rewriting or moving refs directly is not allowed here; use ordinary commits and branches")
    if sub == "commit":
        for w in git_operands(rest, GIT_COMMIT_VALUE):
            if is_secret(w, cur):
                raise Blocked(f"`{w}` looks like a secret file and must not be committed")
    if sub == "add":
        ops = git_operands(rest, GIT_ADD_VALUE)
        for w in ops:
            if is_secret(w, cur):
                raise Blocked(f"`{w}` looks like a secret file and must not be committed")
        broad = has("--all", "--force", "--no-ignore-removal") or short("A") or short("f") or not ops or any(
            w in {".", "./", ":/", ":"} or w.startswith(":") or re.search(r"[*?\[]", w)
            or (absjoin(w, cur) is not None and os.path.isdir(absjoin(w, cur))) for w in ops)
        if broad:
            secrets = [f for f in staged_by_add(rest, cur) if is_secret(f, cur)]
            if secrets:
                raise Blocked(f"`git add` would stage secret-looking untracked files {secrets[:3]}; add paths "
                              f"explicitly")


def git_dir_path(path: str, cur: str | None) -> bool:
    """A path inside a `.git` directory, or inside this repository's git directory."""
    if ".git" in path.replace("\\", "/").split("/"):
        return True
    if cur is None:
        return False
    import subprocess
    try:
        out = git_run(["rev-parse", "--git-common-dir"], cur)[1].strip()  # once per directory, not per operand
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
            method = a[2:].lstrip("=")
        elif a in {"-f", "-F", "--field", "--raw-field", "--input"} \
                or a.startswith(("--field=", "--raw-field=", "--input=", "-f", "-F")):
            fields = True
    mutating = (method or "").upper() in {"POST", "PUT", "PATCH", "DELETE"} or (method is None and fields)
    if mutating and "graphql" in args:
        return "mutation" in " ".join(args).lower()
    return mutating


def http_mutates(tool: str, args: list[str]) -> bool:
    """A curl/wget/httpie call that sends a change (a write method or a body)."""
    if tool == "curl":
        for i, a in enumerate(args):
            method = args[i + 1] if a in {"-X", "--request"} and i + 1 < len(args) else (
                a.split("=", 1)[1] if a.startswith("--request=") else a[2:] if a.startswith("-X") and len(a) > 2 else None)
            if method and method.upper() not in {"GET", "HEAD", "OPTIONS"}:
                return True
            if a in {"-d", "-F", "-T", "--form", "--json", "--upload-file"} or a.startswith(
                    ("--data", "--form", "--json", "--upload-file")) or re.match(r"^-[a-zA-Z]*[dFT]", a):
                return True
        return False
    if tool == "wget":
        return any(a.startswith(("--method", "--post-data", "--post-file", "--body-data", "--body-file"))
                   and not re.match(r"^--method=(get|head)$", a, re.I) for a in args)
    pos = [a for a in args if not a.startswith("-")]
    if pos and pos[0].upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        return True
    return any(re.match(r"^[^=:/]+(:=|=|@)", a) and "==" not in a for a in pos[1:]) or any(
        a.startswith(("--raw", "-f", "--form", "--multipart")) for a in args)


def deploy_words(args: list[str], takes_value: set) -> list[str]:
    """The words that aren't options or known option values, up to `--`."""
    if "--" in args:
        args = args[:args.index("--")]
    return positionals(args, takes_value)


def contains_seq(words: list[str], seq: tuple) -> bool:
    n = len(seq)
    return any(tuple(words[k:k + n]) == seq for k in range(len(words) - n + 1))


def dry_run(args: list[str]) -> bool:
    return any(a == "--dry-run" or re.fullmatch(r"--dry-run=(client|server|true)", a) for a in args)


def check_deploy(words: list[str], seg: Seg | None = None) -> None:
    """Publishing, deploys, infra changes, merges and data loss on servers: judged on the real tool."""
    starts = [words]
    if prog_name(words[0]) in RUNNERS:  # npx vercel, pnpm dlx x, python -m twine, ...
        starts += [words[k:] for k in range(1, len(words))]
    for w in starts:
        tool = prog_name(w[0]).lower()
        args = w[1:]
        if tool in SQL_CLIENTS:
            text = " ".join(args) + ("\n".join(seg.herestrings + [b for b, _ in seg.heredocs]) if seg else "")
            if SQL_DESTRUCTIVE.search(text):
                raise Blocked("SQL that changes or drops data on a database server needs explicit user approval")
        if tool == "vercel":
            pos = deploy_words(args, {"--scope", "--token", "-t", "--cwd", "-A", "--local-config", "-S", "-e",
                                      "--env", "-b", "--build-env", "-m", "--meta", "--regions", "-T", "--team"})
            safe = {"dev", "build", "env", "login", "logout", "link", "logs", "inspect", "pull", "ls", "list",
                    "whoami", "help", "domains", "dns", "certs", "secrets", "teams", "switch", "projects", "project",
                    "git", "init", "bisect", "telemetry", "integration", "rollback-status"}
            prod = any(a in {"--prod", "--production"} or a.startswith("--prod=") for a in args)
            info = args and all(a in {"--version", "-v", "--help", "-h"} for a in args)
            if not info and (prod or not pos or pos[0] not in safe):
                raise Blocked("`vercel` deploys (with no subcommand, `deploy`, `promote`, a folder); "
                              "deploys need explicit user approval")
        if tool in {"gh", "glab"} and "api" in deploy_words(args, {"-R", "--repo"})[:1] and gh_api_mutates(args):
            raise Blocked(f"`{tool} api` calls that change things (merge, release, delete) need explicit user approval")
        if tool in HTTP_CLIENTS and any(CODE_HOST_API.search(a) for a in args) and http_mutates(tool, args):
            raise Blocked("changing things through a code host's API (merges, releases, refs) needs explicit user "
                          "approval")
        if tool == "gh" and contains_seq(deploy_words(args, {"-R", "--repo"}), ("pr", "review")) \
                and any(a in {"--approve", "-a"} for a in args):
            raise Blocked("approving a pull request is the user's call")
        if tool == "aws":
            pos = deploy_words(args, {"--profile", "--region", "--output", "--endpoint-url", "--query", "--cli-input-json"})
            if pos[:1] == ["s3"] and pos[1:2] and (pos[1] in {"rm", "rb"} or (
                    pos[1] in {"sync", "cp", "mv"} and pos[-1].lower().startswith("s3://"))):
                raise Blocked("writing to S3 needs explicit user approval")
            if any(p == "deploy" or re.match(r"^(update|delete|put|create|terminate)-", p) for p in pos[1:]):
                raise Blocked("changing cloud resources needs explicit user approval")
        if tool in SCRIPT_RUNNERS:
            pos = deploy_words(args, PKG_OPTS)
            name = pos[1] if pos[:1] and pos[0] in SCRIPT_RUNNERS[tool] and len(pos) > 1 else (
                pos[0] if pos and tool != "npm" and pos[0] not in PKG_BUILTINS else None)
            if name and deploy_name(name):
                raise Blocked(f"`{tool} run {name}` looks like a deploy/release script; that needs explicit user "
                              f"approval")
        if tool in TASK_RUNNERS:
            targets = [p for p in deploy_words(args, TASK_OPTS) if "=" not in p]
            hit = next((t for t in targets if deploy_name(t)
                        or (tool in {"gradle", "gradlew"} and re.search(r"(^|:)publish", t))), None)
            if hit:
                raise Blocked(f"`{tool} {hit}` looks like a deploy/release target; that needs explicit user approval")
        spec = DEPLOY_TOOLS.get(tool)
        if not spec:
            continue
        pos = deploy_words(args, spec[0])
        if tool in {"docker", "podman"}:
            inner = next((k for k, p in enumerate(pos) if p in DOCKER_INNER), len(pos))
            pos = pos[:inner]  # what follows `docker run IMAGE` is the container's command
            if any(p == "build" for p in pos) and any(a == "--push" or re.search(r"type=registry", a) for a in args):
                raise Blocked(spec[2])
        if tool in {"kubectl", "helm"} and dry_run(args):
            continue
        if any(contains_seq(pos, sub) for sub in spec[1]):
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
        if args[:1] and (reads_stdin(args[0], cur) or args[0].startswith(("<(", ">("))):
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
    if s_flag or not operands or reads_stdin(operands[0], cur) or operands[0].startswith(("<(", ">(")):
        return "stdin", None  # `bash <(...)` reads its script from a pipe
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
    """`protected_paths` from <root>/.claude/engineering-team.json (a missing or unreadable file protects nothing)."""
    if root not in _PROTECTED:
        _PROTECTED[root] = _read_protected(root)
    return _PROTECTED[root]


def _read_protected(root: str) -> list[str]:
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


_TOOL_HOME: dict = {}


def tool_home_dirs(home: str) -> tuple[str, list[str], set]:
    """(home, guarded folders, PATH folders under home), resolved once per tool call."""
    if home not in _TOOL_HOME:
        h = os.path.realpath(home).lower()
        whole = [os.path.join(h, os.path.normpath(d.lower())) for d in TOOL_HOME_DIRS]  # nothing in these is a subagent's
        for var in ("PYENV_ROOT", "UV_PYTHON_INSTALL_DIR", "CLAUDE_CONFIG_DIR"):
            v = os.environ.get(var, "")
            if os.path.isabs(v):
                whole.append(os.path.realpath(v).lower())
        # Folders on PATH under HOME (`~/.local/bin`): only an interpreter name there can hijack the hook.
        on_path = {os.path.realpath(x).lower() for x in os.environ.get("PATH", "").split(os.pathsep)
                   if os.path.isabs(x)} | {os.path.join(h, ".local", "bin")}
        _TOOL_HOME[home] = (h, whole, {d for d in on_path if d.startswith(h + os.sep)})
    return _TOOL_HOME[home]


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
    h, whole, on_path = tool_home_dirs(home)
    cands = [full]
    if re.search(r"[*?\[]", full):  # the shell expands these; look at every file they could name
        import fnmatch, glob, itertools  # noqa: E401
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
    import fnmatch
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
        if parts[-1:] == [".git"]:
            return True  # a `.git` file says where the repository is
        if any(a == ".git" and b in {"config", "config.worktree", "hooks", "info", "refs", "HEAD", "head",
                                     "packed-refs", "ORIG_HEAD", "orig_head"}
               for a, b in zip(parts, parts[1:])):
            return True
        # A submodule's repository: `.git/modules/<path>/{config,hooks,info,refs,HEAD,packed-refs}`.
        for k, a in enumerate(parts[:-2]):
            if a == ".git" and parts[k + 1] == "modules" and any(
                    p in {"config", "config.worktree", "hooks", "info", "refs", "HEAD", "head", "packed-refs"}
                    for p in parts[k + 3:]):
                return True
        if any(a == ".git" and b == "worktrees" and c in {"config", "config.worktree"}
               for a, b, c in zip(parts, parts[1:], parts[3:])):
            return True
        if parts[-1:] == [".gitconfig"] or any(a == "git" and b in {"config", "attributes", "ignore"}
                                               and i > 0 and parts[i - 1] == ".config"
                                               for i, (a, b) in enumerate(zip(parts, parts[1:]))):
            return True
    return False


def plugin_root() -> str | None:
    """This plugin's install folder: $CLAUDE_PLUGIN_ROOT, else the folder above hooks/."""
    env = os.environ.get("CLAUDE_PLUGIN_ROOT", "").strip()
    if os.path.isabs(env):
        return env
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def in_plugin_root(path: str, root: str, cur: str | None) -> bool:
    """A path in the plugin's own code (this hook included), unless the project being worked on is the
    plugin itself (a developer working on its source)."""
    plug = plugin_root()
    if not plug or inside(root, plug):
        return False
    full = absjoin(expand_home(path.strip().strip("'\""), os.environ.get("HOME") or None), cur)
    return full is not None and inside(full, plug)


PROJECT_SETTINGS = re.compile(r"(^|/)\.claude/(settings(\.local)?\.json|engineering-team\.json)$", re.I)


def in_project_settings(path: str, cur: str | None) -> bool:
    """Claude Code's project settings (hooks, permissions, `disableAllHooks`) and the plugin's project config
    (`protected_paths`): a subagent changing them could switch this guard off."""
    p = path.strip().strip("'\"")
    spelled = [p, fs_spelling(p)]
    full = absjoin(p, cur)
    if full is not None:
        spelled += [slashes(os.path.normpath(full)), fs_spelling(slashes(os.path.realpath(full)))]
    return any(PROJECT_SETTINGS.search(v) for v in spelled)


def key_files() -> list[str]:
    """Where the ledger and binding keys live: ~/.claude/etk/ (or $ETK_KEY_FILE) and the data dir's binding.key."""
    out = [os.path.join(os.path.expanduser("~"), ".claude", "etk")]
    home = os.environ.get("HOME", "")
    if os.path.isabs(home):
        out.append(os.path.join(home, ".claude", "etk"))
    for var in ("ETK_KEY_FILE",):
        v = os.environ.get(var, "").strip()
        if os.path.isabs(native(v)):
            out.append(native(v))
    data = os.environ.get("CLAUDE_PLUGIN_DATA", "").strip()
    if os.path.isabs(native(data)):
        out.append(os.path.join(native(data), "binding.key"))
    return out


def reads_key(path: str, cur: str | None, recursive: bool = False) -> bool:
    """A path that is (or, for a recursive reader, holds) one of the keys that sign the run ledger and the
    workflow profile. A subagent that read them could forge the Lead's records."""
    p = path.strip().strip("'\"")
    if not p or "\n" in p or "://" in p:
        return False
    flat = fs_spelling(p).lower()
    if "etk_key_file" in flat or re.search(r"(^|/)binding\.key$", flat) or re.search(r"(^|/)\.claude/etk(/|$)", flat):
        return True
    home = os.environ.get("HOME") or os.path.expanduser("~")
    full = absjoin(expand_home(p, home if os.path.isabs(home) else None), cur)
    if full is None:
        return False
    cands = [full]
    if re.search(r"[*?\[]", full):
        import glob, itertools  # noqa: E401
        cands += list(itertools.islice(glob.iglob(full), GLOB_CAP))
    for cand in cands:
        for key in key_files():
            if inside(cand, key) or (recursive and inside(key, cand)):
                return True
    return False


def in_etk_cache(path: str, cur: str | None) -> bool:
    """etk.sh's own cache (`~/.cache/etk/`, `$XDG_CACHE_HOME/etk/`): it remembers which interpreter runs the
    Lead's pre-approved etk.sh when no plugin data dir is set. A subagent writing it chooses that program."""
    p = path.strip().strip("'\"")
    flat = fs_spelling(p)
    if re.search(r"(^|/)\.cache/etk(/|$)", flat, re.I) or re.search(r"XDG_CACHE_HOME\}?/etk(/|$)", flat, re.I):
        return True
    home = os.environ.get("HOME") or os.path.expanduser("~")
    full = absjoin(expand_home(p, home if os.path.isabs(home) else None), cur)
    if full is None:
        return False
    if re.search(r"/\.cache/etk(/|$)", fs_spelling(slashes(os.path.realpath(full))), re.I):
        return True
    bases = [os.path.join(os.path.expanduser("~"), ".cache", "etk")]
    if os.path.isabs(home):
        bases.append(os.path.join(home, ".cache", "etk"))
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if os.path.isabs(native(xdg)):
        bases.append(os.path.join(native(xdg), "etk"))
    return any(inside(full, b) for b in bases)


def check_location(path: str, root: str, cur: str | None) -> None:
    """Places no subagent writes, whatever the program: git's control files, run records, the plugin's data
    and code, Claude Code's user and project settings, Python installs."""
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
        raise Blocked(f"`{path}` is git's config, hooks or refs; only the Lead changes where pushes go, what git "
                      f"runs or where branches point")
    if in_run_records(path, cur):
        raise Blocked(f"`{path}` is an ETK run record; only the Lead writes the ledger")
    if in_plugin_data(path, cur):
        raise Blocked(f"`{path}` is in the plugin data dir (the developer's workflow profile); only the Lead "
                      f"records workflow profile / release decisions")
    if in_tool_home(path, cur):
        raise Blocked(f"`{path}` is Claude Code's settings, an installed plugin or a Python install; "
                      "only the user changes those")
    if in_etk_cache(path, cur):
        raise Blocked(f"`{path}` is etk's cache (it picks the interpreter etk.sh runs); only etk itself writes it")
    if in_project_settings(path, cur):
        raise Blocked(f"`{path}` is Claude Code's project settings or the plugin's project config; they decide "
                      f"which hooks and limits apply, so only the user changes them")
    if in_plugin_root(path, root, cur):
        raise Blocked(f"`{path}` is part of the engineering-team plugin itself; only the user changes it")
    if shell_on_path(path, root, cur):
        raise Blocked(f"`{path}` would put a shell or Python in a project folder on PATH (an activated venv), where "
                      f"it could stand in for the one the hooks run; only the user changes those")


SHELL_NAMES = re.compile(r"^(sh|bash|dash|zsh|ksh|mksh|busybox|py|pyw|python[0-9.]*|pythonw[0-9.]*)(\.exe)?$", re.I)


_PATH_DIRS: dict = {}


def project_path_dirs(root: str, cur: str | None) -> tuple[str, ...]:
    """PATH folders inside the project or the working directory (an activated venv's bin), real paths."""
    key = (root, cur, os.environ.get("PATH", ""))
    if key not in _PATH_DIRS:
        out = []
        for d in key[2].split(os.pathsep):
            if d and os.path.isabs(native(d)):
                real = real_base(d)
                if inside(real, root) or (cur and inside(real, cur)):
                    out.append(real)
        _PATH_DIRS[key] = tuple(out)
    return _PATH_DIRS[key]


def shell_on_path(path: str, root: str, cur: str | None) -> bool:
    """`path` is a shell or Python (by name) in a project folder on PATH, or is such a folder itself."""
    dirs = project_path_dirs(root, cur)
    full = absjoin(path.strip().strip("'\""), cur)
    if not dirs or full is None:
        return False
    real = real_base(full)
    if any(_fold(real) == _fold(d) for d in dirs):
        return True
    return bool(SHELL_NAMES.match(os.path.basename(full))) and any(
        _fold(real_base(os.path.dirname(full))) == _fold(d) for d in dirs)


def check_protected(path: str, root: str, cur: str | None) -> None:
    check_location(path, root, cur)
    if is_protected(path, root, cur):
        raise Blocked(f"`{path}` is listed in protected_paths (.claude/engineering-team.json); ask the user first")


def check_write_target(target: str, role: str, root: str, cur: str | None) -> None:
    """A file a redirect (or `time -o`) will write."""
    check_protected(target, root, cur)
    if is_secret(target, cur, content=_COMMAND[0]):
        raise Blocked(f"writing to `{target}` (looks like a secrets file)")
    linked = _LINKS.get(os.path.normpath(target))
    if linked is not None:
        if is_secret(linked, cur):
            raise Blocked(f"writing to `{target}`, a link made earlier in this command to `{linked}` (looks like "
                          f"a secrets file)")
        check_protected(linked, root, cur)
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
                    return (k, name) if name in {"etk_run.py", "etk_profile.py", "etk_handoff.py"} else None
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
    return name if name in {"etk_run.py", "etk_profile.py", "etk_handoff.py"} else file_name(w)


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
        if base == "etk.sh" and rest[:1] in (["profile"], ["run"], ["handoff"]):
            base, rest = {"profile": "etk_profile.py", "run": "etk_run.py", "handoff": "etk_handoff.py"}[rest[0]], rest[1:]
        if base == "etk_handoff.py":  # session checkpoints are the Lead's; a subagent may only read one
            sub = next((x for x in rest if not x.startswith("-")), "")
            hit = sub != "show" if ran else sub in {"save", "hook", "allow"}
        elif base == "etk_profile.py":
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


def etk_verify(words: list[str]) -> bool:
    """`etk.sh verify ...` (or etk_profile.py's `verify`): runs the workflow profile's confirmed command and
    records it, like `etk exec`."""
    run = etk_program(words)
    for k in range(len(words)):
        name = etk_name(words, k, run)
        rest = words[k + 1:]
        if (name == "etk.sh" and (rest[:1] == ["verify"] or (rest[:1] == ["profile"] and "verify" in rest))) \
                or (name == "etk_profile.py" and "verify" in rest):
            return True
    return False


def cmd_candidates(args: list[str]) -> list[list[str]]:
    """Where the command in `args` may start: the first word that isn't an option, and the next one too
    when an unknown option before it could have taken it as a value."""
    out = []
    for k, w in enumerate(args):
        if w.startswith("-"):
            continue
        out.append(args[k:])
        if k == 0 or not args[k - 1].startswith("-") or args[k - 1] == "--":
            break
    return out


def runner_commands(prog: str, args: list[str]) -> list[tuple[str, object]]:
    """What `flock`, `script`, `watch` and `parallel` run: ("script", shell text), ("words", argv) or
    ("stdin", None) for commands read from input."""
    out: list[tuple[str, object]] = []
    if prog == "flock":
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in {"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"} else 1
        rest = args[i + 1:]  # after the lock file
        if rest[:1] in (["-c"], ["--command"]):
            out.append(("script", rest[1] if len(rest) > 1 else ""))
        elif rest:
            out.append(("words", rest))
    elif prog == "script":
        cmd, pos, i = None, [], 0
        while i < len(args):
            a = args[i]
            if a in {"-c", "--command"} or re.fullmatch(r"-[a-zA-Z]*c", a):
                cmd, i = (args[i + 1] if i + 1 < len(args) else ""), i + 2
            elif a.startswith("--command="):
                cmd, i = a.split("=", 1)[1], i + 1
            elif re.match(r"^-c.", a):
                cmd, i = a[2:], i + 1
            elif a in {"-E", "--echo", "-I", "--log-in", "-O", "--log-out", "-B", "--log-io", "-T", "--log-timing",
                       "-m", "--logging-format"}:
                i += 2
            elif a.startswith("-"):
                i += 1
            else:
                pos.append(a)
                i += 1
        if cmd is not None:
            out.append(("script", cmd))
        elif len(pos) > 1:
            out.append(("words", pos[1:]))  # BSD: script [-q] FILE COMMAND...
        else:
            out.append(("stdin", None))  # an interactive shell
    elif prog == "watch":
        out += [("script", " ".join(c)) for c in cmd_candidates(args)]
    elif prog == "parallel":
        end = next((k for k, a in enumerate(args) if a in {":::", "::::", ":::+", "::::+"}), len(args))
        cands = cmd_candidates(args[:end])
        out += [("script", " ".join(c)) for c in cands]
        if not cands:
            out.append(("stdin", None))
    return out


AWK = {"awk", "gawk", "mawk", "nawk"}


def awk_program(args: list[str]) -> str | None:
    """The program text of an awk call, or None when it comes from a file (`-f`)."""
    i, texts = 0, []
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if a in {"-f", "--file"} or a.startswith(("--file=", "-f")):
            return None
        if a in {"-e", "--source"}:
            texts.append(args[i + 1] if i + 1 < len(args) else "")
            i += 2
            continue
        if a in {"-F", "-v", "--assign", "--field-separator", "-i", "--include", "-l", "--load"}:
            i += 2
            continue
        if not a.startswith("-") or a == "-":
            break
        i += 1
    if not texts and i < len(args):
        texts.append(args[i])
    return "\n".join(texts)


def awk_effects(text: str) -> tuple[bool, bool]:
    """(runs commands: system(), pipes to or from a command; writes files: print/printf > FILE)."""
    t = re.sub(r'"(?:[^"\\\n]|\\.)*"', '""', text)  # strings
    t = re.sub(r"(^|[\s(~!,{;&|])/(?:[^/\\\n]|\\.)+/", r"\1//", t)  # regex literals
    runs = re.search(r"\bsystem\s*\(", t) is not None or re.search(r"(?<!\|)\|&?(?!\|)", t) is not None
    writes = re.search(r"\bprintf?\b[^;}\n]{0,500}>", t) is not None
    return runs, writes


def sed_scripts(args: list[str]) -> list[str] | None:
    """The scripts a sed call runs, or None when one comes from a file (`-f`)."""
    scripts, first, i = [], None, 0
    while i < len(args):
        a = args[i]
        if a in {"-e", "--expression"} or (re.fullmatch(r"-[a-zA-Z]*e", a) and a not in {"-ie"}):
            scripts.append(args[i + 1] if i + 1 < len(args) else "")
            i += 2
        elif a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
            i += 1
        elif a in {"-f", "--file"} or a.startswith("--file=") or re.fullmatch(r"-[a-zA-Z]*f", a):
            return None
        elif a in {"-l", "--line-length"}:
            i += 2
        elif a.startswith("-") and a != "-":
            i += 1
        else:
            first = a if first is None else first
            i += 1
    return scripts or ([first] if first is not None else [])


def sed_effects(script: str) -> tuple[bool, bool]:
    """(executes commands: the `e` command or `s///e`; writes files: `w`/`W` or `s///w`)."""
    execs = writes = False
    rest = []
    pos = 0
    for m in re.finditer(r"s([^\\\n;{}a-zA-Z0-9\s])((?:\\.|(?!\1).){0,4000}?)\1((?:\\.|(?!\1).){0,4000}?)\1([a-zA-Z0-9]*)",
                         script):
        flags = m.group(4)
        execs = execs or "e" in flags
        writes = writes or "w" in flags.lower()
        rest.append(script[pos:m.start()])
        pos = m.end()
    rest.append(script[pos:])
    t = re.sub(r"/(?:\\.|[^/\\\n]){0,4000}/", "//", "".join(rest))  # address regexes
    if re.search(r"(?:^|[;{}\n!\d$,/])\s*e(?:\s|;|}|$)", t):
        execs = True
    if re.search(r"(?:^|[;{}\n!\d$,/])\s*[wW]\s*\S", t):
        writes = True
    return execs, writes


def option_values(args: list[str], names: set) -> list[str]:
    """Values given to these options: `-o FILE`, `-oFILE` (one-letter ones), `--output=FILE`."""
    out = []
    for k, a in enumerate(args):
        if a in names and k + 1 < len(args):
            out.append(args[k + 1])
        elif a.startswith("--") and "=" in a and a.split("=", 1)[0] in names:
            out.append(a.split("=", 1)[1])
        elif not a.startswith("--") and len(a) > 2 and a[:2] in names:
            out.append(a[2:])
    return out


GZIP_FAMILY = {"gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "lzma", "unlzma", "zstd", "unzstd", "lz4"}


def written_paths(prog: str, args: list[str]) -> list[str] | None:
    """Paths these programs write (`.` = the current folder, for ones that write where they run), or None
    for a program this doesn't model."""
    ops = [a for a in args if not a.startswith("-") or a == "-"]
    short = [a for a in args if a.startswith("-") and not a.startswith("--")]
    if prog == "patch":  # without a file operand it patches the files the diff names, from here
        return [] if "--dry-run" in args else (option_values(args, {"-o", "--output"}) or ops[:1] or ["."])
    if prog in SHELL_WRITERS:
        return write_operands(prog, args)
    if prog in {"unlink", "rmdir", "mkdir", "shred"}:
        return [a for a in ops if a != "-"]
    if prog in GZIP_FAMILY:
        if any(a in {"--stdout", "--to-stdout", "--list", "--test"} for a in args) or any(
                re.search(r"[clt]", a[1:]) for a in short):
            return option_values(args, {"-o", "--output"})
        return [a for a in ops if a != "-"] + option_values(args, {"-o", "--output"})
    if prog in {"rsync", "scp"}:
        if prog == "rsync" and ("--dry-run" in args or any("n" in a[1:] for a in short)):
            return []
        return ops[-1:]
    if prog == "sort":
        return option_values(args, {"-o", "--output"})
    if prog == "curl":
        outs = option_values(args, {"-o", "--output"})
        outs += [args[k + 1] for k, a in enumerate(args) if k + 1 < len(args) and re.fullmatch(r"-[a-zA-Z]+o", a)
                 and a != "-o"]
        if any(a in {"-O", "--remote-name", "--remote-name-all"} or (a in short and "O" in a) for a in args):
            outs += [u.rstrip("/").rsplit("/", 1)[-1] or "." for u in ops if "://" in u] or ["."]
        return [o for o in outs if o != "-"]
    if prog == "wget":
        if "--spider" in args:
            return []
        outs = option_values(args, {"-O", "--output-document", "-P", "--directory-prefix"})
        outs += [args[k + 1] for k, a in enumerate(args) if k + 1 < len(args) and re.fullmatch(r"-[a-zA-Z]+[OP]", a)]
        outs += [m.group(1) for m in (re.match(r"^-[a-zA-Z]+?[OP](.+)$", a) for a in short) if m]  # -qOFILE
        outs = [o for o in outs if o != "-"]
        if not option_values(args, {"-O", "--output-document"}) and not any(re.fullmatch(r"-[a-zA-Z]*O.*", a)
                                                                               for a in short):
            outs.append(".")
        return outs
    if prog in {"tar", "bsdtar"}:
        first = args[0] if args else ""
        modes = set(first.lstrip("-")) if first and not first.startswith("--") else set()
        for a in short:
            modes |= set(a[1:])
        longs = {a.split("=", 1)[0] for a in args if a.startswith("--")}
        archive = option_values(args, {"-f", "--file"})
        if "f" in modes and not archive:  # `tar czf X ...` / `tar -czf X ...`: the value follows the cluster
            k = next((k for k, a in enumerate(args) if not a.startswith("--") and "f" in a.lstrip("-")
                      and re.fullmatch(r"-?[a-zA-Z]+", a)), None)
            if k is not None and k + 1 < len(args):
                archive = [args[k + 1]]
        if modes & set("cruA") or longs & {"--create", "--append", "--update", "--delete", "--concatenate"}:
            return [a for a in archive if a != "-"]
        if "x" in modes or longs & {"--extract", "--get"}:
            if "O" in modes or "--to-stdout" in longs:
                return []
            return option_values(args, {"-C", "--directory"}) or ["."]
        return []
    if prog == "zip":
        return ops if "-m" in args else ops[:1]
    if prog == "unzip":
        if any(a in {"-l", "-p", "-t", "-Z", "-v", "-z"} for a in args):
            return []
        return option_values(args, {"-d"}) or ["."]
    return None


RECURSIVE_READERS = {"rg", "ag", "ack", "rsync", "tar", "bsdtar", "zip", "7z", "find", "fd"}


def reads_recursively(prog: str, args: list[str]) -> bool:
    short = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
    if prog in RECURSIVE_READERS:
        return True
    if prog in {"grep", "egrep", "fgrep", "zgrep"}:
        return "r" in short or "R" in short or any(a in {"--recursive", "--dereference-recursive"} or
                                                   a.startswith("--directories=recurse") for a in args)
    if prog in {"cp", "scp"}:
        return bool(set(short) & set("rRa")) or "--recursive" in args or "--archive" in args
    return False


def check_key_reads(prog: str, words: list[str], seg: Seg | None, cur: str | None) -> None:
    """No subagent reads the keys that sign the ledger and the workflow profile."""
    args = words[1:]
    recursive = reads_recursively(prog, args)
    names = [a.split("=", 1)[1] if a.startswith("-") and "=" in a else a for a in args]
    names += [t for op, t in (seg.redirs if seg else []) if op in {"<", "<>"}]
    for name in names:
        if name.startswith("-") or not name:
            continue
        if reads_key(name, cur, recursive):
            raise Blocked(f"`{name}` is (or holds) a key that signs the run ledger or the workflow profile; "
                          f"subagents don't read it")


def check_operand_locations(prog: str, words: list[str], root: str, cur: str | None) -> None:
    """Any program can write a file it is given (`sort -o`, `curl -o`, `tar -C`, `rsync`, `unlink`): every
    path it names or is told to write to must stay out of the places no subagent writes."""
    args = words[1:]
    paths = written_paths(prog, args)
    if paths is None:
        if prog in READERS or prog in {"git", "find", "cd", "pushd", "popd", "fd", "tree"} or etk_program(words):
            return
        ops = [a for a in args if not a.startswith("-") and "://" not in a and "\n" not in a]
        if (INLINE_CODE.match(prog) or prog in SHELLS or prog in OTHER_SHELLS) and ops:
            ops = ops[1:]  # the script it runs is read, not written
        paths = ops + option_values(args, OUTPUT_OPTS)
    elif prog in SHELL_WRITERS:
        return  # checked in full (protected_paths too) by check_words
    for p in paths:
        if p in SAFE_SINKS or not p:
            continue
        check_location(p, root, cur)
        if p != "." and is_secret(p, cur, content=_COMMAND[0]):
            raise Blocked(f"writing to `{p}` (looks like a secrets file)")


def check_words(words: list[str], root: str, role: str, depth: int, cur: str | None, seg: Seg | None = None,
                outputs: list[str] | None = None, created: set | None = None,
                assigns: list[str] | None = None, appended: bool = False) -> None:
    """Judge one simple command (already stripped of wrappers and shell keywords).

    `assigns` are the NAME=VALUE words program_ex() stripped from in front of it; `appended` says `xargs`
    or `parallel` will add arguments from its input."""
    read_only = role in READ_ONLY_ROLES or role in DOCS_ONLY_ROLES
    create_only = role == "qa-engineer"
    check_assigned(assigns or [], words, role)
    check_name_tables(words, assigns or [])
    if not words:
        return
    check_link_sources(words, cur)
    redirs = seg.redirs if seg else []
    outputs = outputs or []
    created = created or set()
    prog = prog_name(words[0])
    if prog in WINDOWS_LAUNCHERS:
        raise Blocked(f"`{words[0]}` runs commands the guard can't read (cmd, PowerShell, WSL or a new window); "
                      f"run them in this Bash shell directly")
    if prog in CLAUDE_CLI:
        raise Blocked("starting Claude Code from a subagent opens a session this guard doesn't cover; "
                      "report what you need to the Lead")
    if appended and prog in SUBCOMMAND_TOOLS and not positionals(words[1:], set()):
        raise Blocked(f"`xargs {prog}` takes its subcommand from its input, so it can't be checked; "
                      f"spell the command out")
    check_key_reads(prog, words, seg, cur)
    if prog == "eval":
        check_bash(" ".join(words[1:]), root, role, depth + 1, cur)
        return
    for command in launched(words):
        inner_words, _, inner_assigns = program_ex(command)
        check_words(inner_words, root, role, depth + 1, cur, assigns=inner_assigns)
    for kind, payload in runner_commands(prog, words[1:]) if prog in RUNNER_PROGRAMS else []:
        if kind == "stdin":
            raise Blocked(f"`{prog}` reading commands from its input can't be checked; give the command explicitly")
        if kind == "script":
            check_bash(str(payload), root, role, depth + 1, cur)
        else:
            inner_words, inner_out, inner_assigns = program_ex(list(payload))
            check_words(inner_words, root, role, depth + 1, cur, None, inner_out, assigns=inner_assigns,
                        appended=prog == "parallel")
    check_etk_state(words)
    inner = etk_exec_command(words)
    if inner is not None:
        if read_only:
            raise Blocked(f"{role} is read-only; it can't run gate commands through `etk exec`")
        inner_words, _, inner_assigns = program_ex(inner)
        check_words(inner_words, root, role, depth + 1, cur, assigns=inner_assigns)
    if etk_verify(words) and read_only:
        raise Blocked(f"{role} is read-only; it can't run gate commands through `etk verify`")
    if prog == "trap":
        ops = [w for w in words[1:] if w != "--"]
        if ops[:1] not in (["-l"], ["-p"]):
            if any(re.sub(r"^SIG", "", x.upper()) in {"DEBUG", "RETURN", "ERR", "EXIT", "0"} for x in ops[1:]):
                raise Blocked("`trap` on EXIT/ERR/DEBUG/RETURN runs code later that can't be checked")
            if ops and ops[0] != "-":
                check_bash(ops[0], root, role, depth + 1, None)  # runs later, from wherever we are then
    for script in callback_scripts(prog, words[1:]):
        check_bash(script, root, role, depth + 1, cur)
    if prog in OTHER_SHELLS:
        mode, _ = shell_input(prog, words[1:], cur)
        if mode != "file":
            raise Blocked(f"`{prog}` commands can't be checked (the guard reads POSIX shell only); use bash")
    if prog in SHELLS or prog in {"source", "."}:
        mode, script = shell_input(prog, words[1:], cur)
        if mode == "file" and script is not None and os.path.normpath(script) in created:
            raise Blocked(f"`{script}` is created earlier in this command; it could be a link to stdin, so the "
                          f"guard can't tell what it runs")
        if mode == "script":
            check_bash(script, root, role, depth + 1, cur)
        elif mode == "stdin":
            if seg is None or not (seg.heredocs or seg.herestrings):
                raise Blocked(f"`{prog}` reading commands from stdin or a pipe (`<(...)`) can't be checked; pass a "
                              f"script file or use -c")
            for text in seg.herestrings + [body for body, _ in seg.heredocs]:
                check_bash(text, root, role, depth + 1, cur)
    if prog in AWK:
        text = awk_program(words[1:])
        if text is not None:
            runs, writes = awk_effects(text)
            if runs:
                raise Blocked("awk running commands (`system()` or a pipe to a command) can't be checked; "
                              "run the command directly")
            if writes and read_only:
                raise Blocked(f"{role} is read-only; awk `print > FILE` writes a file")
    if prog == "sed":
        for text in sed_scripts(words[1:]) or []:
            execs, writes = sed_effects(text)
            if execs:
                raise Blocked("sed's `e` command runs a shell command that can't be checked")
            if writes and read_only:
                raise Blocked(f"{role} is read-only; sed `w` writes a file")
    if prog == "find":
        check_find(words[1:], root, role, depth, cur)
    check_deploy(words, seg)
    targets = dest_operands(prog, words[1:]) if prog in SHELL_WRITERS else []
    if prog == "sed" and any(w == "--in-place" or w.startswith(("--in-place=", "-i")) for w in words[1:]) \
            or (re.match(r"^(perl|ruby)[\d.]*$", prog) and any(PERL_INPLACE.match(w) for w in words[1:])):
        targets = [w for w in words[1:] if not w.startswith("-")]
    for t in targets:
        if is_secret(t, cur, content=_COMMAND[0]):
            raise Blocked(f"writing to `{t}` (looks like a secrets file)")
        linked = _LINKS.get(os.path.normpath(t))
        if linked is not None and is_secret(linked, cur):
            raise Blocked(f"writing to `{t}`, a link made earlier in this command to `{linked}` (a secrets file)")
    if prog in SHELL_WRITERS:
        for t in write_operands(prog, words[1:]) + targets:
            check_protected(t, root, cur)
    else:
        for t in targets:
            check_protected(t, root, cur)
    check_operand_locations(prog, words, root, cur)
    if prog == "git":
        check_git(words[1:], root, cur, role, depth, appended)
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
        ops = written_paths(prog, words[1:]) if prog in SHELL_WRITERS or prog in READ_ONLY_WRITERS else None
        writes = ops is not None and not all(scratch(t, root, cur) for t in ops)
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
        elif args[i] in GIT_GLOBAL_READ:
            i += 1
        else:
            return f"`git {args[i]}` can run programs or change which repository is read"
    if i >= len(args):
        return None
    sub, rest = args[i], args[i + 1:]
    if sub == "tag":
        k, listing, names = 0, False, []
        while k < len(rest):
            a = rest[k]
            name = a.split("=", 1)[0]
            if name in LIST_VALUE_FLAGS and "=" not in a:
                k += 2
                continue
            if a.startswith("-") and name not in LIST_FLAGS and name not in LIST_VALUE_FLAGS                     and not re.fullmatch(r"-n\d*", a):
                return f"`git tag {a}` isn't an option the guard knows to be read-only"
            listing = listing or name in {"-l", "--list"}
            if not a.startswith("-"):
                names.append(a)
            k += 1
        return None if listing or not names else "`git tag NAME` creates a tag"
    if sub == "reflog":
        verb = next((a for a in rest if not a.startswith("-")), None)
        if verb in {"expire", "delete", "drop"}:
            return f"`git reflog {verb}` changes the reflog"
    if sub == "fetch":
        if any(":" in a or a.startswith("+") for a in rest if not a.startswith("-")):
            return "`git fetch` with a `src:dst` refspec updates local branches"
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
    if sub == "remote" and rest[:1] in ([], ["-v"], ["-vv"], ["show"], ["get-url"]):
        return None
    if sub == "worktree" and rest[:1] == ["list"]:
        return None
    if sub == "stash" and rest[:1] in (["list"], ["show"]):
        return None
    if sub == "reflog" or sub == "fetch":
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
    return None


def files_created(seg: Seg) -> list[str]:
    """Paths this command may create or replace: link/copy/move destinations, tee, redirect targets."""
    words = program(seg.words)
    if words and prog_name(words[0]) == "ln":
        ops = [w for w in words[1:] if not w.startswith("-")]
        if len(ops) == 2:
            _LINKS[os.path.normpath(ops[1])] = ops[0]
        elif ops:
            for src in ops[:-1]:
                _LINKS[os.path.normpath(os.path.join(ops[-1], os.path.basename(src)))] = src
    out = redirect_targets(seg.redirs)
    if words and prog_name(words[0]) in {"ln", "mv", "cp", "install", "tee", "touch", "dd"}:
        out += [w for w in words[1:] if not w.startswith("-")] + [w[3:] for w in words[1:] if w.startswith("of=")]
    return out


def check_assigned(assigns: list[str], words: list[str], role: str) -> None:
    """Variables a command sets that run code, redirect git, or rewrite snapshots."""
    assigned = variables_set(assigns, words)
    check_startup_hook_vars(assigned)
    keyed = [w for w in assigned if re.match(r"ETK_KEY_FILE(\+?=|$)", w)]
    if keyed:  # `ETK_KEY_FILE=x etk.sh ...` as well as `export ETK_KEY_FILE=x`
        raise Blocked("`ETK_KEY_FILE` picks the key that signs the run ledger; subagents don't set it")
    if role in READ_ONLY_ROLES or role in DOCS_ONLY_ROLES or role == "qa-engineer":
        if any(GIT_ENV_HOOKS.match(w) for w in assigned):
            raise Blocked(f"{role} may not set git environment that runs programs or changes config")
        if any(SNAPSHOT_ENV.match(w) for w in assigned):
            raise Blocked(f"{role} may not rewrite test snapshots")


def inline_codes(words: list[str], seg: Seg | None) -> list[str | None]:
    """Code an interpreter is given inline (`-c CODE`, `-e CODE`) or on stdin (a heredoc or here-string;
    None for a pipe, whose code isn't in sight). Empty when it runs a script file."""
    if not words or not INLINE_CODE.match(prog_name(words[0])):
        return []
    args = words[1:]
    if args and all(a in {"--version", "-v", "-V", "--help", "-h"} for a in args):
        return []
    codes: list[str | None] = []
    stdin = not args
    for k, a in enumerate(args):
        if a == "-":
            stdin = True
        elif INLINE_FLAG.match(a):
            codes.append(args[k + 1] if k + 1 < len(args) else "")
    if stdin:
        codes += (seg.herestrings + [b for b, _ in seg.heredocs]) if seg and (seg.heredocs or seg.herestrings) else [None]
    return codes


class _Walk:
    """Where the shell is while the guard walks a command: directory, pushd stack, ( ... ) groups."""
    __slots__ = ("cur", "dirs", "groups", "pending", "pending_from", "taint", "trapped")

    def __init__(self, cur):
        self.cur, self.dirs, self.groups = cur, [], []
        self.pending = False  # a cd whose success we assumed; a later `;`/`||` may run where it failed
        self.pending_from: list = []  # where we were before each of those cds: (cur, dirs)
        self.taint = False  # something may have set CDPATH through an expansion
        self.trapped = False  # a trap handler is installed: it can fire from any directory

    def copy(self) -> "_Walk":
        w = _Walk(self.cur)
        w.dirs, w.groups = list(self.dirs), list(self.groups)
        w.pending, w.pending_from, w.taint, w.trapped = self.pending, list(self.pending_from), self.taint, self.trapped
        return w

    def unknown(self) -> None:
        self.cur, self.dirs[:], self.pending = None, ["?"], False


# How many times one command may be split into "the cd worked" / "the cd failed" before the guard stops
# following both and treats the directory as unknown.
FORK_BUDGET = 8


SHELL_TABLES = re.compile(r"BASH_(CMDS|ALIASES)\b")
DEFAULTED = re.compile(r"\$\{(?:\w+|[@*#?$!])(?:\[[^\]{}]*\])?:?[-=+]([^{}$`]*)\}")


def check_shell_tricks(cmd: str) -> None:
    """Ways to make a later word run something else than it says, found anywhere in the command."""
    if re.search(r"@P\s*\}", cmd):
        raise Blocked("`${var@P}` runs the command substitutions stored in the variable; write the command out "
                      "instead")
    found = SHELL_TABLES.search(cmd)
    if found:
        raise Blocked(f"`{found.group(0)}` makes a name run another program or text; call the program by its "
                      f"own name instead")


def check_name_tables(words: list[str], assigns: list[str]) -> None:
    """alias definitions, `hash -p`, `enable -f` and the BASH_CMDS / BASH_ALIASES tables: each makes a later
    name run something the guard never sees. Blocked for every subagent."""
    for w in [*assigns, *words]:
        found = SHELL_TABLES.search(w)
        if found:
            raise Blocked(f"`{found.group(0)}` makes a name run another program or text; call the program by "
                          f"its own name instead")
    if not words:
        return
    prog, args = prog_name(words[0]), words[1:]
    opts = [a for a in args if a.startswith("-") and a != "--"]
    if prog == "alias" and any("=" in a for a in args):
        raise Blocked("subagents don't define aliases (bash may expand them, and the guard reads the command "
                      "as written); run the command itself")
    if prog == "hash" and any("p" in o[1:] for o in opts):
        raise Blocked("`hash -p` makes a name run another program; call the program by its path instead")
    if prog == "enable" and any("f" in o[1:] for o in opts):
        raise Blocked("`enable -f` loads a builtin from a library the guard can't read")


def makes_links(words: list[str]) -> bool:
    """`ln` (hard or symbolic), or `cp` told to link instead of copy (`-l`, `-s`, `--link`, `--symbolic-link`)."""
    prog = prog_name(words[0])
    if prog == "ln":
        return True
    if prog != "cp":
        return False
    if long_opt(words[1:], "--link", "--symbolic-link"):
        return True
    for w in words[1:]:
        if w == "--":
            break
        if w.startswith("-") and not w.startswith("--") and any(ch in "ls" for ch in w[1:]):
            return True
    return False


def check_link_sources(words: list[str], cur: str | None) -> None:
    """A link out of the ledger, the plugin data dir or the key folder lets a later write somewhere else change
    it (a hard link) or a later read reach it. Every operand counts: the target is checked as a write anyway."""
    if not makes_links(words):
        return
    for w in words[1:]:
        if w.startswith("-") and w != "-":
            continue
        if (in_run_records(w, cur) or in_plugin_data(w, cur) or reads_key(w, cur, recursive=True)
                or in_etk_cache(w, cur)):
            raise Blocked(f"`{words[0]} {w}` would link to ETK's records, data or signing keys; a write through the "
                          f"link would change them. Copy the file instead if you need to read it elsewhere")


def check_bash(cmd: str, root: str, role: str, depth: int = 0, cur: str | None = UNSET) -> None:
    if depth > MAX_DEPTH:
        raise Blocked("command nests shells too deeply to check")
    if cur is UNSET:
        cur = root
    # What bash parses: no carriage returns (Git Bash drops them) and no backslash-newlines. Nested
    # `bash -c` / `eval` bodies come through here too.
    cmd = splice(cmd.replace("\r", ""))
    check_shell_tricks(cmd)
    # `${x:-git} push` runs git when x is unset (and `${x:+git}` when it is set): check the command once
    # more with each such expansion replaced by its word. Each pass removes them, so this ends.
    alt = DEFAULTED.sub(lambda m: m.group(1), cmd)
    if alt != cmd:
        check_bash(alt, root, role, depth, cur)
    if depth == 0:
        global _CD_HOME
        _CD_HOME = safe_home(cmd)
        _COMMAND[0] = cmd
    events = parse(cmd)
    read_only = role in READ_ONLY_ROLES or role in DOCS_ONLY_ROLES
    if read_only or role == "qa-engineer":
        for e in events:
            if isinstance(e, Seg):
                for code in inline_codes(program(e.words), e):
                    if WRITE_CODE.search(cmd if code is None else code):
                        raise Blocked(f"{role} may not change existing files; inline code that writes files isn't "
                                      f"allowed")
    created = {os.path.normpath(t) for e in events if isinstance(e, Seg) for t in files_created(e)}
    _walk(events, 0, _Walk(cur), root, role, depth, created, [FORK_BUDGET])


def _fork(events: list, i: int, alts: list, root: str, role: str, depth: int, created: set, budget: list) -> bool:
    """Walk the rest of the command once per possible directory. False when that can't be done."""
    if budget[0] <= 0 or any(a.cur is None for a in alts):
        return False
    budget[0] -= 1
    for a in alts:
        _walk(events, i, a, root, role, depth, created, budget)
    return True


def _walk(events: list, i: int, st: _Walk, root: str, role: str, depth: int, created: set, budget: list) -> None:
    while i < len(events):
        seg = events[i]
        i += 1
        if seg is PUSH:
            st.groups.append((st.cur, list(st.dirs), st.pending, list(st.pending_from)))
            continue
        if seg is POP:
            if st.groups:
                st.cur, dirs, st.pending, pending_from = st.groups.pop()
                st.dirs, st.pending_from = list(dirs), list(pending_from)
            continue
        in_pipe = seg.sep in {"|", "|&"} or seg.after in {"|", "|&", "&"}
        if st.pending and not in_pipe and seg.sep in {";", "||"}:
            alts = [st.copy()]
            for where, stack in st.pending_from:
                alts.append(st.copy())
                alts[-1].cur, alts[-1].dirs = where, list(stack)
            for a in alts:
                a.pending, a.pending_from = False, []
            if _fork(events, i - 1, alts, root, role, depth, created, budget):
                return
            st.unknown()
        if st.trapped:
            st.cur = None
        cur = st.cur
        for body in seg.subs:
            check_bash(body, root, role, depth + 1, cur)
        for body, expands in seg.heredocs:
            if expands:  # an unquoted heredoc still runs $(...) and backticks; the rest is text
                for inner in find_subs(body):
                    check_bash(inner, root, role, depth + 1, cur)
        words, outputs, assigns = program_ex(seg.words)
        bg_reset = st.pending and seg.after == "&"  # a backgrounded list runs in a subshell
        first = prog_name(words[0]) if words else ""
        assignish = any(re.match(r"^\w+\+?=", w) for w in seg.words) or first in {
            "export", "declare", "typeset", "local", "readonly"}
        if (assignish and (seg.subs or any(re.search(r"[$`]", w) for w in seg.words))) \
                or first == "read" or (first == "printf" and "-v" in words):
            st.taint = True
        if any(re.search(r"\bCDPATH\b", w) for w in seg.words) and not in_pipe:
            st.cur = cur = None  # `cd x` may land somewhere else entirely
        if words and first in {"cd", "pushd", "popd"}:
            check_assigned(assigns, words, role)
            for t in [w for w in words[1:] if not w.startswith(("-", "+"))]:
                for spelled in {t, expand_home(t, _CD_HOME)}:
                    if in_run_records(spelled, cur) or in_plugin_data(spelled, cur) or in_etk_cache(spelled, cur):
                        raise Blocked(f"`cd {t}` goes into ETK run records, the plugin data dir or etk's cache; only the Lead "
                                      "works there (read files by their full path instead)")
            before = (cur, list(st.dirs))
            new = next_dir(words, cur, list(st.dirs) if in_pipe else st.dirs, st.taint)
            if not in_pipe:
                if bg_reset:
                    st.unknown()
                elif seg.after in {";", "||"}:  # the cd may have failed, leaving us where we were
                    ok, failed = st.copy(), st.copy()
                    ok.cur = new
                    failed.cur, failed.dirs = before
                    alts = [ok, failed]
                    for where, stack in st.pending_from:  # an earlier cd in the chain may have failed too
                        alts.append(st.copy())
                        alts[-1].cur, alts[-1].dirs = where, list(stack)
                    for a in alts:
                        a.pending, a.pending_from = False, []
                    if _fork(events, i, alts, root, role, depth, created, budget):
                        return
                    st.unknown()
                else:
                    st.pending_from.append(before)
                    st.cur, st.pending = new, True
            elif bg_reset:
                st.unknown()
            continue
        appended = any(prog_name(w) == "xargs" for w in seg.words[:max(len(seg.words) - len(words), 0)])
        if not in_pipe and any(prog_name(w) in {"cd", "pushd", "popd"} for w in words[1:]):
            st.cur = cur = None  # a cd we can't attribute (find -exec cd, xargs cd): stay strict
        check_words(words, root, role, depth, cur, seg, outputs, created, assigns, appended)
        if bg_reset:
            st.unknown()
        if words and first == "trap" and not in_pipe:
            st.trapped = True
        if words and first in {"eval", "source", ".", "trap"} and not in_pipe:
            st.cur, st.dirs[:] = None, ["?"]  # whatever it did to the directory isn't visible to us


def check_mcp(tool: str) -> None:
    if MCP_BROWSER.match(tool) or MCP_READ.match(tool):
        return
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tool.split("__")[-1]).lower()
    verbs = MCP_WRITE_VERBS & set(re.split(r"[_\-\s]+", name))
    if verbs:
        raise Blocked(f"MCP tool `{tool}` looks like it changes something outside the project ({sorted(verbs)[0]}); "
                      f"the user decides that")
