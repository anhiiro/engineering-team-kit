#!/usr/bin/env python3
"""Per-developer workflow profile: how *this* developer commits, pushes, integrates and deploys here.

    etk_profile.py <sub> --data DIR [args]       (--data may come before or after <sub>)
      path                         print the profile file path (even if it doesn't exist yet)
      show [--brief|--json]        the profile (pretty JSON by default; --brief: at most 5 lines)
      detect                       facts read from the repository, as JSON (never writes, never prompts)
      set <dotted.path> <json>     e.g. set release.integrate '"pr"'   (a bare word counts as a string)
      unset <dotted.path>
      missing                      required facts still unknown, one per line (nothing when complete)
      confirm                      record that the developer reviewed the profile
      remember "<fact>" [--source user|detected]
      verify <gate...> --name <name> [--type T] [--timeout D] [--run RUN]
                                   run the confirmed `commands.<name>` through `etk_run.py exec`
                                   (entry point: `etk.sh verify ...`, never `etk.sh profile verify`)

`--data` must be `<CLAUDE_CONFIG_DIR or ~/.claude>/plugins/data/<id>` where <id> contains
`engineering-team`. `confirm` records an HMAC of the settings keyed with that dir's `binding.key`.

The profile lives in Claude Code's per-plugin data dir (`${CLAUDE_PLUGIN_DATA}`), never in the
repository: `<data>/projects/<key>/profile.json`, where <key> hashes the normalized origin URL (so
https and ssh clones of one repo share it) or, without a remote, the repository root. The env var
isn't set for the model's Bash commands, so every call passes `--data` explicitly.

Repository content can never grant anything: release and deploy settings come only from `set`;
`detect` reports facts (names of files and branches, commit-subject statistics) and runs no
repository code. Standard library only.
"""
from __future__ import annotations

import os
import sys

# etk.sh runs a remembered interpreter without probing it first (ETK_CACHED_PY=1). If that one is now
# older than 3.12, say so with 86 before anything else runs: etk.sh drops the cache and searches again.
# etk_run.py and discover.py import this module first, so this covers them too.
if os.environ.pop("ETK_CACHED_PY", None) and sys.version_info < (3, 12):
    sys.exit(86)

import argparse  # noqa: E402
import contextlib  # noqa: E402
import copy  # noqa: E402
import datetime as dt  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shlex  # noqa: E402
import shutil  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from collections import Counter  # noqa: E402
from pathlib import Path  # noqa: E402

try:
    import fcntl
except ImportError:  # Windows: msvcrt locks a byte of the lock file instead
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None

SCHEMA = 1
# Read-only git: no fsmonitor daemon, no hooks, no gpg for signatures, no lock files.
GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "log.showSignature=false",
       "--no-optional-locks"]


def utf8_stdio() -> None:
    """Print UTF-8 whatever the locale. On Windows stdout is the ANSI code page, which can't print an
    arrow or a task written in another language, and a print that fails mid-command leaves the work half done."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


UNSUBSTITUTED = {"${CLAUDE_PLUGIN_DATA}", "$CLAUDE_PLUGIN_DATA", "${CLAUDE_PLUGIN_DATA:-}"}
MAX_STR = 120
MAX_LIST = 10
MAX_MEMORY = 50
MAX_FACT = 300
CONVENTIONAL = re.compile(r"^[a-z]+(\(([^)]+)\))?!?: ")
VIETNAMESE = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]")
DEPLOY_WORD = re.compile(r"deploy|release|publish|ship", re.I)
# C0/C1 controls, zero-width and bidi overrides/isolates (they can hide or reorder what's shown).
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
# What a profile from another checkout or push URL can no longer grant on its own.
RECONFIRM = "profile from a different checkout/remote; re-confirm"
PUSH_NA = "release.push auto is not in effect: no `origin` push URL, or a plain `git push` goes to another remote"

ENUMS = {
    "vcs.type": {"git", "svn", "none"},
    "host.type": {"github", "gitlab", "bitbucket", "azure", "other", "none"},
    "host.cli": {"gh", "glab", None},
    "branches.model": {"trunk", "feature", "gitflow"},
    "commit.style": {"conventional", "project"},
    "release.commit": {"auto", "confirm"},
    "release.push": {"auto", "confirm"},
    "release.integrate": {"pr", "merge", "none"},
    "release.merge.method": {"squash", "merge", "rebase"},
}
BOOLS = {"host.cli_authed", "commit.sign_off", "commit.gpg", "release.pr.draft", "release.merge.delete_branch",
         "release.wait_ci", "deploy.none"}
STRING_LISTS = {"branches.protected", "release.pr.reviewers", "release.pr.labels"}
STRINGS = {"branches.default", "branches.base", "branches.name_pattern", "commit.ticket_pattern", "release.pr.base",
           "commit.language"}
OBJECTS = {"vcs", "host", "branches", "commit", "release", "release.pr", "release.merge", "deploy", "models",
           "commands"}
# `commands.<name>`: a command line (split like a POSIX shell, never run through one) or an argv list.
COMMAND_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
MAX_COMMAND = 1000
MAX_ARGS = 100
# `verify --name <one of these>` records the command under that type; any other name is `other`.
VERIFY_TYPES = ("test", "lint", "typecheck", "build", "e2e")
VERIFY_GATE = re.compile(r"^G[1-7]$")
VERIFY_TIMEOUT = re.compile(r"^\d{1,6}(\.\d{1,3})?[smh]?$")
LEGACY_CONFIRM = "re-confirm: profile confirmation format changed"
MODEL_ROLES = ("scout", "qa-engineer", "developer", "ux-reviewer", "code-reviewer", "tech-writer")
MODEL_NAME = re.compile(r"^[A-Za-z0-9._:/@\[\]-]{1,80}$")
TARGET_KINDS = {"command", "ci-on-merge", "ci-on-tag", "manual"}
READ_ONLY_KEYS = {"schema", "project", "updated_at", "confirmed_at", "confirmed_hash"}
SEGMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


class UsageError(Exception):
    """Bad input: exit 2 with the message, never a traceback."""


# ---------------------------------------------------------------- small helpers

def clip(s, n: int = MAX_STR) -> str:
    s = " ".join(CONTROL.sub(" ", str(s)).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def now() -> str:
    # Microseconds, so a `set` right after `confirm` is later than it (etk_run compares the two).
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def run(cmd: list[str], cwd, timeout: int = 10) -> str | None:
    """stdout on success, None on failure or timeout."""
    try:
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                             stdin=subprocess.DEVNULL, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def git(args: list[str], cwd, timeout: int = 10) -> str | None:
    return run(GIT + args, cwd, timeout)


def read_text(p: Path, limit: int = 200_000) -> str:
    try:
        if not p.is_file():
            return ""
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def read_json(p: Path):
    try:
        return json.loads(read_text(p) or "null")
    except ValueError:
        return None


# ---------------------------------------------------------------- data dir

PLUGIN_ID_WORD = "engineering-team"


def _native(raw: str) -> str:
    """Git Bash spells C:\\Users as /c/Users; Windows Python would read that as a folder on this drive."""
    return re.sub(r"^/([A-Za-z])(?=/|$)", lambda m: m.group(1) + ":", raw) if os.name == "nt" else raw


def plugins_data_root() -> Path:
    """`<CLAUDE_CONFIG_DIR or ~/.claude>/plugins/data`, resolved: the only parent a data dir may have."""
    cfg = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip() or "~/.claude"
    return Path(os.path.realpath(os.path.expanduser(_native(cfg)))) / "plugins" / "data"


def data_dir(raw: str | None) -> Path:
    """The validated plugin data dir: a direct child of `plugins_data_root()` whose name contains
    `engineering-team`. Anything else (a folder made for the purpose elsewhere, a subfolder, another
    plugin's dir) is refused: a profile confirmed there would grant nothing anyway, and must not look
    as if it did."""
    if raw is None or not raw.strip():
        raise UsageError("--data DIR is required: the plugin data dir (${CLAUDE_PLUGIN_DATA} in skill text)")
    raw = raw.strip()
    if raw in UNSUBSTITUTED or "${" in raw or raw.startswith("$"):
        raise UsageError(f"--data {raw!r} was not substituted; pass the real plugin data dir "
                         "(~/.claude/plugins/data/<plugin-id>)")
    real = Path(os.path.realpath(os.path.expanduser(_native(raw))))
    root = plugins_data_root()
    same_parent = os.path.normcase(str(real.parent)) == os.path.normcase(str(root))
    if not same_parent or PLUGIN_ID_WORD not in real.name.lower():
        raise UsageError(f"--data {clip(raw, 300)} is not this plugin's data dir: it must be a folder directly in {root} "
                         f"whose name contains {PLUGIN_ID_WORD!r} (the literal path on the skill's "
                         "\"Plugin data dir\" line; CLAUDE_CONFIG_DIR moves ~/.claude)")
    return real


def refuse_data_in_repo(data: Path, root: Path) -> None:
    """The profile (and the binding key) must live outside the work tree it describes."""
    if data == root or root in data.parents:
        raise UsageError(f"--data {data} is inside the repository; the profile must live outside it")


def check_data_dir(raw: str | None, cwd: Path | None = None) -> Path:
    """`data_dir`, and refuses a data dir inside the git or svn work tree at `cwd`."""
    data = data_dir(raw)
    identify(cwd, data)
    return data


# ---------------------------------------------------------------- project identity

NOT_SHOWN = "(remote not shown)"
_HOST = r"(?P<host>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)"
_TAIL = r"(?:[?#][^@\s\\]*)?$"
_URL = re.compile(r"^(?P<scheme>https?|ssh|git|git\+ssh|ssh\+git|svn|svn\+ssh)://"
                  r"(?:(?P<user>[A-Za-z0-9._~-]+)(?P<pw>:[^@/?#\s\\;%]*)?@)?" + _HOST +
                  r"(?::(?P<port>\d+))?(?P<path>(?:/[A-Za-z0-9._~+-]*)*)" + _TAIL, re.I)
_SCP = re.compile(r"^(?:(?P<user>[A-Za-z0-9._-]+)@)?(?P<host>[A-Za-z0-9.-]{2,}):(?!//)(?P<path>[A-Za-z0-9._~+/-]*)" + _TAIL)
_LOCAL = re.compile(r"^[A-Za-z0-9._~+/ -]+$")


def _safe_parts(url: str) -> tuple[str, str, str, str] | None:
    """(scheme, user, host[:port], path) for a remote that is plainly spelled, else None. Only for
    keys and display: whether a push is allowed is decided by comparing hashes of the raw URL."""
    m = _URL.match(url)
    if m:
        hostport = m.group("host") + (":" + m.group("port") if m.group("port") else "")
        user = "" if m.group("pw") is not None else (m.group("user") or "")
        return m.group("scheme").lower(), user, hostport, m.group("path")
    m = _SCP.match(url)
    if m:
        return "scp", m.group("user") or "", m.group("host"), m.group("path")
    return None


KEY_FILE = "binding.key"


def owner_only(fd: int) -> None:
    """Mode 0600 where there are mode bits. Python 3.12 on Windows has no os.fchmod."""
    if hasattr(os, "fchmod"):
        os.fchmod(fd, 0o600)


def _read_key(path: Path) -> bytes | None:
    """The stored key, or None unless it is a regular file of ours that only we can read, holding 32
    bytes as hex. Anything else (a link, loose permissions, garbage) counts as no key."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            return None
        # Windows has no mode bits or owner uid to check: the data dir under the user's profile is
        # private through its ACL.
        if os.name != "nt" and (st.st_mode & 0o077 or st.st_uid != os.getuid()):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            raw = f.read(129)
        key = bytes.fromhex(raw.decode("ascii").strip())
    except (OSError, ValueError):
        return None
    return key if len(key) == 32 else None


def binding_key(data: Path | None, create: bool = False) -> bytes:
    """The per-data-dir secret the binding hashes are keyed with (`binding.key`, mode 0600). Never
    printed. Only a command that saves a profile (`create`) writes it, on first use; a read-only one
    never writes and, without a usable key, gets a throwaway one that matches nothing. A missing or
    unusable key is replaced by the next save, so every stored hash stops matching: profiles go
    stale, which is the safe direction. Two processes creating it at once
    end up with one key (`link` fails for the loser, who reads the winner's). When no key can be
    stored, a throwaway one is returned: nothing stored will match it."""
    fresh = os.urandom(32)
    if data is None:
        return fresh
    path = data / KEY_FILE
    key = _read_key(path)
    if key or not create:
        return key or fresh
    tmp = None
    try:
        os.makedirs(data, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=data, prefix=".binding.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            owner_only(f.fileno())
            f.write(fresh.hex() + "\n")
        try:
            os.link(tmp, path)
        except FileExistsError:
            key = _read_key(path)
            if key:
                return key
            os.replace(tmp, path)  # present but unusable
            tmp = None
        return fresh
    except OSError:
        return fresh
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def url_hash(url, key: bytes) -> str | None:
    """What a profile remembers of a remote: a keyed hash of the raw string, never the string."""
    if not isinstance(url, str) or not url.strip():
        return None
    return hmac.new(key, b"url\0" + url.strip().encode("utf-8", "surrogateescape"), hashlib.sha256).hexdigest()[:24]


def redact_remote(url: str | None) -> str | None:
    """A remote for display (`detect`): user name only for ssh, no password, query or fragment.
    Anything not plainly spelled shows as NOT_SHOWN."""
    if not url:
        return None
    url = url.strip()
    parts = _safe_parts(url)
    if parts is None:
        return clip(url, 300) if "://" not in url and _LOCAL.match(url) else NOT_SHOWN
    scheme, user, hostport, path = parts
    if scheme == "scp":
        return clip(f"{user + '@' if user else ''}{hostport}:{path}", 300)
    keep = user if scheme in {"ssh", "git+ssh", "ssh+git", "svn+ssh"} else ""
    return clip(f"{scheme}://{keep + '@' if keep else ''}{hostport}{path}", 300)


def normalize_remote(url: str) -> str:
    """The basis of a profile key: `git@host:o/r.git`, `ssh://git@host:22/o/r`, `https://u:p@HOST/o/r/`
    -> `host/o/r`. A remote that is not plainly spelled gets its own key from its raw text, so two
    odd URLs never share a profile."""
    url = url.strip()
    parts = _safe_parts(url)
    if parts is None:
        return "path:" + url.rstrip("/") if "://" not in url and _LOCAL.match(url) else "raw:" + url
    _, _, hostport, path = parts
    host = hostport.lower()
    m = re.match(r"^(\[[^\]]+\]|[^:]+)(?::(\d*))?$", host)
    if m:
        host = m.group(1)
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    return f"{host}/{path}" if path else host


def host_type(remote: str | None) -> str:
    if not remote:
        return "none"
    parts = _safe_parts(remote.strip())
    if parts is None:
        return "other"
    host = re.sub(r":\d*$", "", parts[2].lower())
    if host == "github.com" or host.endswith(".github.com") or host == "ssh.github.com":
        return "github"
    if "gitlab" in host:
        return "gitlab"
    if host == "bitbucket.org" or host.endswith(".bitbucket.org"):
        return "bitbucket"
    if host in {"dev.azure.com", "ssh.dev.azure.com"} or host.endswith(".visualstudio.com"):
        return "azure"
    return "other"


def svn_root(cwd: Path) -> Path | None:
    if shutil.which("svn"):
        out = run(["svn", "info", "--non-interactive", "--show-item", "wc-root"], cwd, timeout=10)
        if out:
            return Path(out)
    for d in [cwd, *cwd.parents]:
        if (d / ".svn").is_dir():
            return d
    return None


BOUND_REMOTE = "origin"
BOUND_FIELDS = ("root", "origin_hash", "push_hash", "config_hash")


def config_entries(root: Path) -> list[tuple[str, str | None]] | None:
    """Every (key, value) git reports for this checkout, all scopes, in git's order (a key with no
    value is a boolean true: value None). None when git can't be asked."""
    out = git(["config", "--list", "-z"], root)
    if out is None:
        return None
    entries = []
    for item in out.split("\0"):
        key, sep, value = item.partition("\n")
        if key:
            entries.append((key, value if sep else None))
    return entries


def config_get(entries: list[tuple[str, str | None]], key: str) -> str | None:
    """`git config --get key` from `config_entries`: the last value wins. Section and variable names
    are case-insensitive, the subsection (a branch name) is not."""
    sec, _, rest = key.partition(".")
    sub, _, var = rest.rpartition(".")
    found = None
    for k, v in entries:
        ks, _, krest = k.partition(".")
        ksub, _, kvar = krest.rpartition(".")
        if ks.lower() == sec.lower() and kvar.lower() == var.lower() and ksub == sub:
            found = v if v is not None else ""
    return found


def push_remote(root: Path, entries: list[tuple[str, str | None]] | None = None) -> str:
    """The remote a plain `git push` on the current branch uses: branch.<b>.pushRemote, then
    remote.pushDefault, then branch.<b>.remote, then origin."""
    branch = git(["symbolic-ref", "--quiet", "--short", "HEAD"], root)
    keys = ([f"branch.{branch}.pushRemote"] if branch else []) + ["remote.pushDefault"] + \
        ([f"branch.{branch}.remote"] if branch else [])
    for key in keys:
        name = config_get(entries, key) if entries is not None else git(["config", "--get", key], root)
        if name and name != ".":
            return name
    return "origin"


# git settings other than the URLs (hashed on their own, after insteadOf) that decide where a push to `origin` goes or what carries it:
# every `remote.origin.*` but the URLs, refspecs and fetch housekeeping (those change in normal use), the
# helper and proxy settings, `http.*` (proxy, TLS verification, extra headers), `push.*` and
# submodule recursion. Hashed, never stored or shown.
PUSH_CONFIG = re.compile(
    rf"^(remote\.{BOUND_REMOTE}\.(?!(url|pushurl|fetch|push|tagopt|prune|prunetags|promisor|partialclonefilter|gh-resolved)$)|"
    r"http\.|push\.|submodule\.recurse$|submodule\..*\.url$|core\.(sshcommand|gitproxy)$)", re.I)


def push_config(root: Path, entries: list[tuple[str, str | None]] | None = None) -> str | None:
    """A canonical (sorted) text of the settings in PUSH_CONFIG from every config scope, or None when
    git can't be asked. Only ever hashed."""
    if entries is None:
        entries = config_entries(root)
    if entries is None:
        return None
    # no value (a boolean that is true) and an empty value (false) must not look alike
    picked = [f"{key.lower()}={value}" if value is not None else key.lower()
              for key, value in entries if PUSH_CONFIG.match(key)]
    return "\n".join(sorted(picked))


def keyed(ident: dict, data: Path | None, create: bool = False) -> dict:
    """`ident` with the keyed hashes of what it found (`bind`): raw origin URLs, push URLs and
    the push-relevant git settings. Without `data` the key is a throwaway, so nothing matches."""
    key = binding_key(data, create)
    cfg = ident.get("config_all")
    ident["bind"] = {
        "origin_hash": url_hash(ident.get("origin_all") or ident.get("remote"), key),
        "push_hash": url_hash(ident.get("push_all"), key),
        "config_hash": hmac.new(key, b"config\0" + cfg.encode("utf-8", "surrogateescape"), hashlib.sha256)
        .hexdigest()[:24] if cfg is not None else None}
    return ident


# What `identify` learnt from git or svn, per working directory: a command asks once per process
# (etk_run asks two or three times per command). Only the unkeyed facts are kept; `identify` adds the
# data-dir checks and keyed hashes on every call.
_IDENT_CACHE: dict[str, dict] = {}


def _probe(cwd: Path) -> dict:
    # One rev-parse for the top level and the common dir, one `config --list` for the push settings
    # and the push remote: 5 git processes instead of 9.
    out = git(["rev-parse", "--show-toplevel", "--git-common-dir"], cwd)
    lines = out.splitlines() if out else []
    origin_all = push_all = config_all = None
    push_ok = False
    if len(lines) == 2:
        root = Path(os.path.realpath(lines[0]))
        # Everything a push to the bound remote reaches: every fetch URL and every push URL, in
        # order, with insteadOf/pushInsteadOf applied. git pushes to all of the push URLs.
        origin_all = git(["remote", "get-url", "--all", BOUND_REMOTE], root) or None
        push_all = git(["remote", "get-url", "--push", "--all", BOUND_REMOTE], root) or None
        entries = config_entries(root)
        config_all = push_config(root, entries)
        remote = origin_all.splitlines()[0] if origin_all else (
            config_get(entries, f"remote.{BOUND_REMOTE}.url") if entries is not None
            else git(["config", "--get", f"remote.{BOUND_REMOTE}.url"], root))
        # `release.push: auto` is only in effect when a plain `git push` goes to the bound remote
        push_ok = bool(push_all) and push_remote(root, entries) == BOUND_REMOTE
        vcs = "git"
        # a linked worktree shares .git/config with its main checkout: same remotes, same profile.
        # --git-common-dir is relative to the directory git ran in (cwd), or absolute.
        # (git before 2.13 printed it relative to the top level instead.)
        common = Path(lines[1])
        if not common.is_absolute():
            common = cwd / common if (cwd / common).is_dir() else root / common
        cp = Path(os.path.realpath(common))
        bind_root = cp.parent if cp.name == ".git" else root
    else:
        root, remote = svn_root(cwd), None
        vcs = "svn" if root else "none"
        root = Path(os.path.realpath(root)) if root else cwd
        if vcs == "svn" and shutil.which("svn"):
            remote = run(["svn", "info", "--non-interactive", "--show-item", "repos-root-url"], root) or None
        bind_root = root
    basis = "remote:" + normalize_remote(remote) if remote else "root:" + str(root)
    return {"vcs": vcs, "root": str(root), "bind_root": str(bind_root), "remote": remote, "origin_all": origin_all,
            "push_all": push_all, "config_all": config_all, "push_ok": push_ok,
            "key": hashlib.sha256(basis.encode()).hexdigest()[:16]}


def identify(cwd: Path | None = None, data: Path | None = None) -> dict:
    """vcs type, root, raw origin URL, push URL and the profile key for the project at cwd, plus the
    keyed hashes (`bind`) a profile records. `data` is the plugin data dir that holds the hash key.

    The key comes from git config, which anything in the repo can change, so it only finds a
    profile; `checkout_mismatch` decides whether that profile's `auto` settings still apply here.
    git is asked once per directory per process (`_IDENT_CACHE`)."""
    cwd = Path(os.path.realpath(cwd or Path.cwd()))
    facts = _IDENT_CACHE.get(str(cwd))
    if facts is None:
        facts = _IDENT_CACHE[str(cwd)] = _probe(cwd)
    ident = copy.deepcopy(facts)
    if data is not None and ident["vcs"] != "none":
        refuse_data_in_repo(data, Path(ident["root"]))
    return keyed(ident, data)


# ---------------------------------------------------------------- detection

def branch_facts(root: Path) -> tuple[str | None, bool]:
    default = None
    head = git(["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], root)
    if head and head.startswith("refs/remotes/origin/"):
        default = head[len("refs/remotes/origin/"):]
    refs = (git(["for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin"], root) or "").splitlines()
    names = {r.split("/", 2)[2] if r.startswith("refs/heads/") else r.split("/", 3)[-1] for r in refs if r.count("/") >= 2}
    if not default:
        default = next((b for b in ("main", "master", "trunk", "develop") if b in names), None)
    if not default:
        default = git(["symbolic-ref", "--quiet", "--short", "HEAD"], root)  # fresh repo, nothing committed yet
    return (clip(default) if default else None), "develop" in names


def commit_facts(subjects: list[str]) -> tuple[str | None, str | None, list[str]]:
    if not subjects:
        return None, None, []
    matches = [CONVENTIONAL.match(s) for s in subjects]
    style = "conventional" if sum(1 for m in matches if m) >= 0.7 * len(subjects) else "project"
    language = "vi" if sum(1 for s in subjects if VIETNAMESE.search(s.lower())) >= 0.5 * len(subjects) else "en"
    scopes = Counter(m.group(2) for m in matches if m and m.group(2))
    return style, language, [clip(s, 40) for s, _ in scopes.most_common(8)]


def commit_tools(root: Path, git_dir: Path | None) -> list[str]:
    found = []
    try:
        top = sorted(p.name for p in root.iterdir())
    except OSError:
        top = []
    pkg = read_json(root / "package.json")
    pkg = pkg if isinstance(pkg, dict) else {}
    cfg = pkg.get("config") if isinstance(pkg.get("config"), dict) else {}
    lint = [n for n in top if re.match(r"^(commitlint\.config\.|\.commitlintrc)", n)]
    if lint or "commitlint" in pkg:
        found.append("commitlint (" + (lint[0] if lint else "package.json") + ")")
    cz = [n for n in top if n in {".czrc", ".cz.toml", ".cz.json", "cz.json"}]
    if not cz and "[tool.commitizen]" in read_text(root / "pyproject.toml"):
        cz = ["pyproject.toml"]
    if not cz and "commitizen" in cfg:
        cz = ["package.json"]
    if cz:
        found.append(f"commitizen ({cz[0]})")
    moji = [n for n in top if n.startswith(".gitmojirc")]
    if moji:
        found.append(f"gitmoji ({moji[0]})")
    hooks = []
    if (root / ".husky" / "commit-msg").is_file():
        hooks.append(".husky/commit-msg")
    hooks += [n for n in top if re.match(r"^\.?lefthook.*\.ya?ml$", n) and "commit-msg" in read_text(root / n)]
    if git_dir and (git_dir / "hooks" / "commit-msg").is_file():
        hooks.append(".git/hooks/commit-msg")
    if re.search(r"commit-msg", read_text(root / ".pre-commit-config.yaml")):
        hooks.append(".pre-commit-config.yaml")
    if hooks:
        found.append(f"commit-msg hook ({hooks[0]})")
    return [clip(x) for x in found][:MAX_LIST]


def deploy_candidates(root: Path) -> list[str]:
    """Names only. Nothing here is ever executed."""
    out = []
    for t in re.findall(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", read_text(root / "Makefile"), re.M):
        if DEPLOY_WORD.search(t):
            out.append(f"make {t}")
    pkg = read_json(root / "package.json")
    scripts = pkg.get("scripts") if isinstance(pkg, dict) and isinstance(pkg.get("scripts"), dict) else {}
    out += [f"package.json script `{clip(k, 60).replace('`', '')}`" for k in scripts if DEPLOY_WORD.search(str(k))]
    wf = root / ".github" / "workflows"
    try:
        flows = sorted(p for p in wf.iterdir() if p.suffix in {".yml", ".yaml"}) if wf.is_dir() else []
    except OSError:
        flows = []
    out += [f".github/workflows/{p.name}" for p in flows if re.search(r"deploy", read_text(p), re.I)]
    out += [n for n in (".gitlab-ci.yml", "bitbucket-pipelines.yml", "Jenkinsfile") if (root / n).is_file()]
    return [clip(x) for x in dict.fromkeys(out)][:MAX_LIST]


def cli_status(host: str) -> tuple[str | None, bool]:
    cli = {"github": "gh", "gitlab": "glab"}.get(host)
    if not cli or not shutil.which(cli):
        return None, False
    try:  # outside the repo: the CLI's auth lives in the user's config, not in the project
        r = subprocess.run([cli, "auth", "status"], cwd=os.path.expanduser("~"), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=5, stdin=subprocess.DEVNULL)
        return cli, r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return cli, False


def detect(cwd: Path | None = None, ident: dict | None = None) -> dict:
    ident = ident or identify(cwd)
    root = Path(ident["root"])
    remote = redact_remote(ident["remote"])
    host = host_type(ident["remote"]) if ident["vcs"] == "git" else ("other" if ident["remote"] else "none")
    cli, authed = cli_status(host)
    facts = {"vcs": ident["vcs"], "root": clip(ident["root"], 300), "remote": remote, "key": ident["key"],
             "host": host, "cli": cli, "cli_authed": authed, "default_branch": None, "has_develop": False,
             "commit_style": None, "commit_language": None, "scopes": [], "commit_tools": [],
             "deploy_candidates": []}
    git_dir = None
    if ident["vcs"] == "git":
        facts["default_branch"], facts["has_develop"] = branch_facts(root)
        log = git(["log", "-20", "--no-merges", "--format=%s"], root)
        subjects = [s for s in (log or "").splitlines() if s.strip()]
        facts["commit_style"], facts["commit_language"], facts["scopes"] = commit_facts(subjects)
        gd = git(["rev-parse", "--git-common-dir"], root)
        git_dir = (root / gd) if gd else None
    facts["commit_tools"] = commit_tools(root, git_dir)
    facts["deploy_candidates"] = deploy_candidates(root)
    return facts


# ---------------------------------------------------------------- store

def profile_path(data: Path, ident: dict) -> Path:
    return data / "projects" / ident["key"] / "profile.json"


def check_store(path: Path) -> None:
    """Refuse a symlink anywhere below the data dir (`projects`, `projects/<key>`, `profile.json`):
    the store must not read or write through a link someone planted."""
    for p in (path.parent.parent, path.parent, path):
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            return
        except OSError as e:
            raise UsageError(f"can't inspect {p}: {e}")
        if stat.S_ISLNK(st.st_mode):
            raise UsageError(f"{p} is a symlink; the profile store must be real directories and files "
                             "(remove the link and retry)")


def read_bytes(path: Path) -> bytes | None:
    """The profile file's bytes (None when absent), opened without following a final symlink."""
    check_store(path)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return None
    except OSError as e:
        raise UsageError(f"can't read {path}: {e}")
    with os.fdopen(fd, "rb") as f:
        return f.read(2_000_000)


def load(path: Path) -> dict:
    """The stored profile, {} when absent. A corrupt file is moved aside to profile.json.bak."""
    raw = read_bytes(path)
    if raw is None:
        return {}
    try:
        prof = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        prof = None
    if isinstance(prof, dict):
        return prof
    try:
        os.replace(path, path.with_name(path.name + ".bak"))
    except OSError:
        pass
    print(f"warning: {path} was not a JSON object; moved it to {path.name}.bak and started empty", file=sys.stderr)
    return {}


def prepare_store(path: Path, data: Path) -> None:
    """Create `projects/<key>/` (mode 0700), refusing links anywhere on the way."""
    if not data.exists():
        os.makedirs(data, mode=0o700, exist_ok=True)
    check_store(path)
    for d in (path.parent.parent, path.parent):
        d.mkdir(mode=0o700, exist_ok=True)
        check_store(path)  # nothing swapped a link in between
        os.chmod(d, 0o700)


@contextlib.contextmanager
def profile_lock(path: Path, data: Path):
    """Serialize read-modify-write of one profile across processes (same scheme as etk_run's ledger
    lock: flock, or msvcrt on Windows). Held only while a command loads, changes and saves."""
    prepare_store(path, data)
    if fcntl is None and msvcrt is None:
        yield
        return
    lock = path.parent.parent / f".{path.parent.name}.lock"  # projects/.<key>.lock, beside the profile's folder
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    locked = False
    try:
        for _ in range(150):  # up to ~15 s, then give up rather than hang
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
                break
            except OSError:  # BlockingIOError from flock, PermissionError from msvcrt
                time.sleep(0.1)
        else:
            raise UsageError(f"{lock} is held by another process; try again")
        yield
    finally:
        if locked and fcntl is None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)  # closing releases a flock


def save(path: Path, prof: dict, data: Path) -> None:
    prepare_store(path, data)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".profile.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            owner_only(f.fileno())
            f.write(json.dumps(prof, indent=2, ensure_ascii=False) + "\n")
        for attempt in range(50):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: a reader (`show`) has the file open for a moment
                if os.name != "nt" or attempt == 49:
                    raise
                time.sleep(0.05)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def binding(ident: dict) -> dict:
    """Where this profile was set up: the checkout and keyed hashes of the raw origin and push URLs and of
    the git settings that decide where a push goes."""
    return {"root": ident.get("bind_root", ident["root"]), **ident["bind"], "key": ident["key"]}


def stamp(prof: dict, ident: dict, rebind: bool = False) -> dict:
    """Schema and timestamps. The checkout binding is written on the first save, on `confirm`
    (rebind) and by `adopt` (which drops the other checkout's `auto` values first)."""
    prof["schema"] = SCHEMA
    if rebind or not isinstance(prof.get("project"), dict):
        prof["project"] = binding(ident)
    prof["updated_at"] = now()
    return prof


UNHASHED = {"memory", "updated_at", "confirmed_at", "confirmed_hash"}


# The binding key of the data dir this process last loaded a profile from (`load_for`, the CLI):
# `settings_hash(prof)` without a key uses it, so etk_run's `settings_hash(stored)` check is keyed.
_ACTIVE_KEY: bytes | None = None


def _settings_body(prof: dict) -> bytes:
    body = {k: v for k, v in prof.items() if k not in UNHASHED}
    return json.dumps(body, sort_keys=True, ensure_ascii=False).encode()


def settings_hash(prof: dict, key: bytes | None = None) -> str:
    """What `confirm` approves: every setting, but not notes or timestamps, as an HMAC-SHA256 keyed
    with the data dir's `binding.key`. Any later change to the file, by `set` or by hand, gives
    another hash and so needs a new confirm, and without the key (which never leaves the data dir
    and is never printed) a hand-made hash can't match. With no key given, the key of the data dir
    this process loaded is used; with none loaded, a throwaway key that matches nothing."""
    key = key if key is not None else (_ACTIVE_KEY or os.urandom(32))
    return hmac.new(key, b"confirm\0" + _settings_body(prof), hashlib.sha256).hexdigest()


def legacy_settings_hash(prof: dict) -> str:
    """The unkeyed SHA-256 older versions stored as `confirmed_hash`. It no longer confirms anything."""
    return hashlib.sha256(_settings_body(prof)).hexdigest()


MIGRATED_FILE = "confirm-keyed"  # in the data dir: older unkeyed confirmations were upgraded once


def migrate_legacy(data: Path) -> None:
    """Upgrade, once per data dir, every profile confirmed in the old unkeyed format to the keyed
    one, so an upgrade never asks the developer to confirm again. Afterwards (the marker file
    exists) an unkeyed hash confirms nothing, so a hand-made one written later doesn't count.
    Needs the data dir's binding key; without one nothing changes. A profile that can't be read
    or locked is skipped, the others still upgrade, and the marker waits so the next call retries."""
    try:
        if (data / MIGRATED_FILE).exists():
            return
        key = _read_key(data / KEY_FILE)
        if not key:
            return
        done = True
        for path in sorted((data / "projects").glob("*/profile.json")):
            try:
                with profile_lock(path, data):
                    prof = load(path)
                    if confirmation(prof, key) == "legacy":
                        prof["confirmed_hash"] = settings_hash(prof, key)
                        save(path, prof, data)
            except (OSError, UsageError, ValueError):
                done = False
        if done:
            (data / MIGRATED_FILE).write_text("1\n", encoding="utf-8")
    except (OSError, UsageError, ValueError):
        return


def confirmation(prof: dict, key: bytes | None = None) -> str:
    """"confirmed", "never" (no confirm recorded), "legacy" (confirmed in the old unkeyed format and
    not upgraded by `migrate_legacy`) or "changed" (edited since the confirm, or under another key)."""
    stored = prof.get("confirmed_hash")
    if not prof.get("confirmed_at") or not isinstance(stored, str):
        return "never"
    if hmac.compare_digest(stored, settings_hash(prof, key)):
        return "confirmed"
    if hmac.compare_digest(stored, legacy_settings_hash(prof)):
        return "legacy"
    return "changed"


def confirmation_problem(prof: dict, key: bytes | None = None) -> str | None:
    """Why the profile's settings don't count as confirmed by the developer, or None when they do."""
    return {"never": "it was never confirmed (`profile confirm`)",
            "legacy": "the confirmation format changed; show the profile to the developer and run `profile confirm`",
            "changed": "it changed after it was last confirmed; show it to the developer and run `profile confirm`",
            }.get(confirmation(prof, key))


def checkout_mismatch(prof: dict, ident: dict) -> bool:
    """True when the stored profile was set up in another checkout or for other raw origin or push
    URLs, or has no such record (an older file, or anything unreadable).

    The key is derived from `remote.origin.url`, which repository code can rewrite to load
    someone else's profile, so the root and the raw URL hashes recorded at confirm time must still
    match. Compared as raw hashes: no parsing, so no spelling of a URL can pass for another."""
    if not prof:
        return False
    proj = prof.get("project")
    if not isinstance(proj, dict) or any(k not in proj for k in BOUND_FIELDS):
        return True
    now = binding(ident)
    return any(proj[k] != now[k] for k in BOUND_FIELDS)


def push_not_in_effect(prof: dict, ident: dict) -> bool:
    """`release.push: auto` is stored but can't apply here: there is no `origin` push URL to bind, or
    a plain `git push` goes to another remote than the one the profile binds."""
    return get(prof, "release.push") == "auto" and not ident.get("push_ok")


def effective(prof: dict, ident: dict) -> dict:
    """The profile as it may be acted on here: `release.*: auto` counts as unset after a mismatch,
    and `release.push: auto` counts as `confirm` whenever the push isn't to the bound remote."""
    mismatch = checkout_mismatch(prof, ident)
    if not mismatch and not push_not_in_effect(prof, ident):
        return prof
    out = json.loads(json.dumps(prof))
    rel = out.get("release")
    if isinstance(rel, dict):
        if mismatch:
            for k in [k for k, v in rel.items() if v == "auto"]:
                del rel[k]
        else:
            rel["push"] = "confirm"
    return out


def adopt(prof: dict, ident: dict) -> tuple[dict, list[str]]:
    """The profile an edit applies to, and the `release.*: auto` values it dropped. Another
    checkout's `auto` values are dropped and the binding moves here, so only what is answered in
    this checkout survives, and the changed hash still needs a `confirm` before any of it
    pre-authorizes anything."""
    if not checkout_mismatch(prof, ident):
        return prof, []
    out = effective(prof, ident)
    out["project"] = binding(ident)
    rel = prof.get("release") if isinstance(prof.get("release"), dict) else {}
    return out, [f"release.{k}=auto" for k, v in rel.items() if v == "auto"]


def moved(prof: dict, ident: dict) -> str | None:
    """Why the profile is stale, in words of our own: nothing here comes from the repository."""
    proj = prof.get("project")
    if not isinstance(proj, dict) or any(k not in proj for k in BOUND_FIELDS):
        return "profile has no usable checkout record (older format); run `git remote get-url --push --all origin`"
    parts = []
    now = binding(ident)
    if proj["push_hash"] != now["push_hash"]:
        parts.append("push URLs changed since you confirmed (see `git remote get-url --push --all origin`)")
    if proj["origin_hash"] != now["origin_hash"]:
        parts.append("origin URLs changed since you confirmed (see `git remote get-url --all origin`)")
    if proj["config_hash"] != now["config_hash"]:
        parts.append("git settings that decide where a push goes changed")
    if proj["root"] != ident.get("bind_root", ident["root"]):
        parts.append("checkout moved (profile was confirmed at another path)")
    return "; ".join(parts) or None


# ---------------------------------------------------------------- dotted paths + validation

def split_path(dotted: str) -> list[str]:
    segs = dotted.split(".")
    if not dotted or not all(SEGMENT.match(s) for s in segs):
        raise UsageError(f"bad path {dotted!r}: use dotted names like release.integrate")
    if segs[0] in READ_ONLY_KEYS:
        raise UsageError(f"`{segs[0]}` is written by the script, not by `set`/`unset`")
    return segs


def get(prof, dotted: str):
    cur = prof
    for s in dotted.split("."):
        if not isinstance(cur, dict) or s not in cur:
            return None
        cur = cur[s]
    return cur


def validate(prof: dict) -> list[str]:
    errs = []
    for p in OBJECTS:
        v = get(prof, p)
        if v is not None and not isinstance(v, dict):
            errs.append(f"{p} must be an object")
    for p, allowed in ENUMS.items():
        v = get(prof, p)
        if _present(prof, p) and v not in allowed:
            errs.append(f"{p} must be one of " + ", ".join(sorted("null" if a is None else a for a in allowed)))
    for p in BOOLS:
        v = get(prof, p)
        if v is not None and not isinstance(v, bool):
            errs.append(f"{p} must be true or false")
    for p in STRINGS:
        v = get(prof, p)
        if v is not None and not isinstance(v, str):
            errs.append(f"{p} must be a string")
    lang = get(prof, "commit.language")
    if isinstance(lang, str) and not re.match(r"^(auto|[a-z]{2,3}(-[A-Za-z0-9]{2,8})?)$", lang):
        errs.append("commit.language must be en, auto or a language code like vi")
    for p in STRING_LISTS:
        v = get(prof, p)
        if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            errs.append(f"{p} must be a list of strings")
    targets = get(prof, "deploy.targets")
    if targets is not None:
        if not isinstance(targets, list):
            errs.append("deploy.targets must be a list")
        else:
            for i, t in enumerate(targets):
                where = f"deploy.targets[{i}]"
                if not isinstance(t, dict):
                    errs.append(f"{where} must be an object")
                    continue
                if not isinstance(t.get("name"), str) or not t["name"].strip():
                    errs.append(f"{where}.name must be a non-empty string")
                if "production" in t and not isinstance(t["production"], bool):
                    errs.append(f"{where}.production must be true or false")
                if t.get("kind") not in TARGET_KINDS:
                    errs.append(f"{where}.kind must be one of {', '.join(sorted(TARGET_KINDS))}")
                for k in ("command", "verify", "rollback"):
                    if t.get(k) is not None and not isinstance(t[k], str):
                        errs.append(f"{where}.{k} must be a string or null")
                if t.get("kind") == "command" and not t.get("command"):
                    errs.append(f"{where}.command is required when kind is command")
    commands = prof.get("commands")
    for name, cmd in commands.items() if isinstance(commands, dict) else []:
        where = f"commands.{clip(name, 40)}"
        if not COMMAND_NAME.match(name):
            errs.append(f"{where}: a command name is a letter then letters, digits, - or _ (at most 40)")
        elif isinstance(cmd, str):
            if not cmd.strip() or len(cmd) > MAX_COMMAND:
                errs.append(f"{where} must be a non-empty command line of at most {MAX_COMMAND} characters")
            else:
                try:
                    if not shlex.split(cmd, posix=True):
                        errs.append(f"{where} has no words")
                except ValueError as e:
                    errs.append(f"{where} can't be split into words like a POSIX shell would: {e}")
        elif isinstance(cmd, list):
            if not cmd or len(cmd) > MAX_ARGS or not all(isinstance(x, str) for x in cmd) or not cmd[0].strip() \
                    or sum(len(x) for x in cmd) > MAX_COMMAND:
                errs.append(f"{where} as a list must be 1 to {MAX_ARGS} strings (an argv), the first non-empty")
        else:
            errs.append(f"{where} must be a command line (string) or an argv (list of strings)")
    models = prof.get("models")
    for role, model in models.items() if isinstance(models, dict) else []:
        if role not in MODEL_ROLES:
            errs.append(f"models.{clip(role, 40)}: the role must be one of {', '.join(MODEL_ROLES)}")
        elif not isinstance(model, str) or not MODEL_NAME.match(model):
            errs.append(f"models.{role} must be a model name such as sonnet")
    memory = prof.get("memory")
    if memory is not None and not (isinstance(memory, list) and all(
            isinstance(m, dict) and isinstance(m.get("fact"), str) for m in memory)):
        errs.append("memory must be a list of {fact, source, date} objects")
    return errs


def _present(prof: dict, dotted: str) -> set:
    """{dotted} when the key exists (even with a null value), else empty."""
    *parents, last = dotted.split(".")
    cur = prof
    for s in parents:
        if not isinstance(cur, dict) or s not in cur:
            return set()
        cur = cur[s]
    return {dotted} if isinstance(cur, dict) and last in cur else set()


def parse_value(raw: str):
    try:
        return json.loads(raw)
    except ValueError:
        if re.match(r"^[A-Za-z0-9_.:/@+-]+$", raw):
            return raw  # `set release.integrate pr` is fine too
        raise UsageError(f"value {clip(raw, 60)!r} is not valid JSON (quote strings: '\"pr\"')")


def set_value(prof: dict, dotted: str, value) -> dict:
    segs = split_path(dotted)
    new = json.loads(json.dumps(prof))
    cur = new
    for s in segs[:-1]:
        nxt = cur.setdefault(s, {})
        if not isinstance(nxt, dict):
            raise UsageError(f"can't set {dotted}: {s} is not an object")
        cur = nxt
    cur[segs[-1]] = value
    errs = [e for e in validate(new) if e not in set(validate(prof))]
    if errs:
        raise UsageError("; ".join(errs))
    return new


def unset_value(prof: dict, dotted: str) -> bool:
    segs = split_path(dotted)
    cur = prof
    for s in segs[:-1]:
        cur = cur.get(s) if isinstance(cur, dict) else None
    if isinstance(cur, dict) and segs[-1] in cur:
        del cur[segs[-1]]
        return True
    return False


# ---------------------------------------------------------------- reports

def missing(prof: dict, ident: dict) -> list[str]:
    """Required facts still unknown. Pass the stored profile: `auto` values bound to another
    checkout/remote are dropped here and the re-confirm line comes first."""
    out = [RECONFIRM] if checkout_mismatch(prof, ident) else []
    prof = effective(prof, ident)
    vcs = get(prof, "vcs.type")
    if vcs is None:
        if ident["vcs"] == "none":
            return out  # no version control here: nothing to commit, push or integrate
        out.append("vcs.type")
        vcs = ident["vcs"]
    decided = get(prof, "deploy.none") is True or bool(get(prof, "deploy.targets"))
    if vcs == "git":
        out += [p for p in ("branches.model", "release.commit", "release.push") if get(prof, p) is None]
        if ident["remote"] and get(prof, "release.integrate") is None:
            out.append("release.integrate")
        if get(prof, "commit.style") is None:
            out.append("commit.style")
        if not decided:
            out.append("deploy")
    elif vcs == "svn":
        if get(prof, "release.commit") is None:
            out.append("release.commit")
        if not decided:
            out.append("deploy")
    return out


def brief(prof: dict, path: Path, ident: dict | None = None) -> list[str]:
    if not prof:
        return ["no workflow profile yet"]
    orig = prof
    state = confirmation(prof)
    confirmed = state == "confirmed"
    stale = ident is not None and checkout_mismatch(prof, ident)
    push_na = ident is not None and not stale and push_not_in_effect(prof, ident)
    if stale or push_na:
        prof = effective(prof, ident)
    first = [str(get(prof, "vcs.type") or "vcs ?")]
    host = get(prof, "host.type")
    if host and host != "none":
        cli = get(prof, "host.cli")
        first.append(f"{host} ({cli}, {'signed in' if get(prof, 'host.cli_authed') else 'not signed in'})" if cli else host)
    model = get(prof, "branches.model")
    base = get(prof, "branches.base") or get(prof, "branches.default")
    if model == "trunk":
        first.append("trunk-based" + (f" on {base}" if base else ""))
    elif model == "feature":
        first.append("feature branches" + (f" from {base}" if base else ""))
    elif model == "gitflow":
        first.append("gitflow" + (f" from {base}" if base else ""))
    style, lang = get(prof, "commit.style"), get(prof, "commit.language")
    if style or lang:
        first.append(", ".join(str(x) for x in (style, lang) if x))
    lines = [" · ".join(clip(x, 60) for x in first)]
    rel = []
    for k in ("commit", "push"):
        if get(prof, f"release.{k}"):
            rel.append(f"{k} {get(prof, f'release.{k}')}")
    integrate = get(prof, "release.integrate")
    method = get(prof, "release.merge.method")
    if integrate == "pr":
        rel.append("PR" + (" draft" if get(prof, "release.pr.draft") else "") + (f" ({method})" if method else ""))
    elif integrate == "merge":
        rel.append("merge" + (f" ({method})" if method else ""))
    elif integrate == "none":
        rel.append("no PR/merge")
    if get(prof, "release.wait_ci"):
        rel.append("wait for CI")
    lines.append("release: " + (" · ".join(rel) if rel else "not decided"))
    targets = get(prof, "deploy.targets")
    if get(prof, "deploy.none") is True:
        lines.append("deploy: none")
    elif isinstance(targets, list) and targets:
        shown = [f"{clip(t.get('name', '?'), 30)} ({t.get('kind', '?')}{', production' if t.get('production') else ''})"
                 for t in targets[:4] if isinstance(t, dict)]
        lines.append("deploy: " + ", ".join(shown) + (f", … {len(targets) - 4} more" if len(targets) > 4 else ""))
    else:
        lines.append("deploy: not decided")
    models = prof.get("models")
    if isinstance(models, dict) and models:  # on the deploy line, which is never dropped to fit five
        lines[-1] += " · models: " + ", ".join(f"{r} {clip(models[r], 30)}" for r in sorted(models) if r in MODEL_ROLES)
    commands = prof.get("commands")
    if isinstance(commands, dict) and commands:
        shown = [f"{clip(n, 20)}: {clip(command_text(c), 50)}" for n, c in sorted(commands.items())[:4]]
        lines.append("commands: " + " · ".join(shown) + (f" · … {len(commands) - 4} more" if len(commands) > 4 else ""))
    mem = prof.get("memory")
    if isinstance(mem, list) and mem:
        lines.append(f"memory: {len(mem)} note{'s' if len(mem) != 1 else ''}")
    lines.append(f"file: {path}" + ("" if confirmed else " (unconfirmed)"))
    if len(lines) > 5:  # the commands line costs the memory count, never the file line
        lines = [l for l in lines if not l.startswith("memory: ")]
    if state == "legacy":
        lines.insert(0, LEGACY_CONFIRM)
        if len(lines) > 5:
            lines = [l for l in lines if not l.startswith("memory: ")]
    if push_na:
        lines.insert(2, PUSH_NA)
        if len(lines) > 5:
            lines = [l for l in lines if not l.startswith(("memory: ", "file: "))]
    if stale:
        lines.insert(0, RECONFIRM)
        where = moved(orig, ident)
        if where:
            lines.insert(1, where)
        if len(lines) > 5:
            lines = [l for l in lines if not l.startswith(("memory: ", "file: "))]
    return lines[:5]


def command_text(cmd) -> str:
    """A `commands.<name>` value as one line for display."""
    if isinstance(cmd, list):
        return shlex.join(str(x) for x in cmd)
    return str(cmd)


def command_argv(cmd) -> list[str] | None:
    """A `commands.<name>` value as an argv (a string is split like a POSIX shell would), or None."""
    if isinstance(cmd, str):
        try:
            argv = shlex.split(cmd, posix=True)
        except ValueError:
            return None
    elif isinstance(cmd, list) and all(isinstance(x, str) for x in cmd):
        argv = list(cmd)
    else:
        return None
    return argv if argv and argv[0].strip() else None


def activate(data: Path) -> bytes:
    """Make `data`'s binding key the one `settings_hash` uses in this process (a missing key gives a
    throwaway one, so nothing counts as confirmed). Also runs the one-time `migrate_legacy`."""
    global _ACTIVE_KEY
    migrate_legacy(data)
    _ACTIVE_KEY = binding_key(data)
    return _ACTIVE_KEY


def snapshot(raw_data: str | None, cwd: Path | None = None) -> tuple[list[str], list[str], Path]:
    """(brief lines, missing facts, profile path) for discover.py. Raises UsageError on a bad --data."""
    data = data_dir(raw_data)
    activate(data)
    ident = identify(cwd, data)
    path = profile_path(data, ident)
    prof = load(path)
    return brief(prof, path, ident), missing(prof, ident), path


def load_for(raw_data: str | None, cwd: Path | None = None) -> tuple[dict, Path, bytes | None, bool]:
    """(effective profile, path, file bytes, stale) for etk_run: what may be acted on here.
    `stale` means the profile was set up for another checkout/remote and its `auto`s were dropped.
    Afterwards `settings_hash(stored)` / `confirmation(stored)` are keyed with this data dir's key."""
    data = data_dir(raw_data)
    activate(data)
    ident = identify(cwd, data)
    path = profile_path(data, ident)
    raw = read_bytes(path)
    try:  # parse the bytes that get hashed, not a second read
        prof = json.loads(raw.decode("utf-8", errors="replace")) if raw is not None else {}
    except ValueError:
        prof = {}
    prof = prof if isinstance(prof, dict) else {}
    return effective(prof, ident), path, raw, checkout_mismatch(prof, ident)


# ---------------------------------------------------------------- CLI

def pop_data(argv: list[str]) -> tuple[str | None, list[str]]:
    data, rest, i = None, [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--data" or a.startswith("--data="):
            if data is not None:
                raise UsageError("--data given twice")
            if a == "--data":
                if i + 1 >= len(argv):
                    raise UsageError("--data needs a directory")
                data, i = argv[i + 1], i + 2
            else:
                data, i = a.split("=", 1)[1], i + 1
            continue
        rest.append(a)
        i += 1
    return data, rest


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    ap = Parser(prog="etk.sh profile", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=Parser)
    sub.add_parser("path")
    show = sub.add_parser("show")
    g = show.add_mutually_exclusive_group()
    g.add_argument("--brief", action="store_true")
    g.add_argument("--json", action="store_true")
    sub.add_parser("detect")
    s = sub.add_parser("set")
    s.add_argument("dotted")
    s.add_argument("value")
    u = sub.add_parser("unset")
    u.add_argument("dotted")
    sub.add_parser("missing")
    sub.add_parser("confirm")
    r = sub.add_parser("remember")
    r.add_argument("fact")
    r.add_argument("--source", choices=["user", "detected"], default="user")
    v = sub.add_parser("verify")
    v.add_argument("gates", nargs="+", metavar="GATE")
    v.add_argument("--name", required=True, help="the profile's commands.<name> to run")
    v.add_argument("--type", default=None, help="the command type to record (default: the name, or other)")
    v.add_argument("--timeout", default=None)
    v.add_argument("--run", default=None, metavar="RUN_DIR")
    return ap


ETK_SH = Path(__file__).resolve().parent / "etk.sh"
ETK_RUN = Path(__file__).resolve().parent / "etk_run.py"


def verify_argv(prof: dict, ident: dict, data: Path, a, key: bytes | None = None) -> list[str]:
    """The `etk_run.py exec` argv that runs the confirmed `commands.<name>`; UsageError (with the
    commands that fix it) when the profile doesn't hold a confirmed one bound to this checkout."""
    for g in a.gates:
        if not VERIFY_GATE.match(g):
            raise UsageError(f"verify: {clip(g, 20)!r} is not a gate (G1 to G7)")
    name = a.name
    if not COMMAND_NAME.match(name):
        raise UsageError(f"verify: --name {clip(name, 40)!r} is not a command name (letters, digits, - or _)")
    if a.timeout is not None and not VERIFY_TIMEOUT.match(a.timeout):
        raise UsageError(f"verify: --timeout {clip(a.timeout, 20)!r} is not a duration such as 600, 90s, 10m or 1h")
    if a.type is not None and not re.match(r"^[a-z]{1,20}$", a.type):
        raise UsageError(f"verify: --type {clip(a.type, 20)!r} is not a command type")
    etk = f'sh "{ETK_SH}"'
    show = f"{etk} profile show --brief --data \"{data}\""
    confirm = f"{etk} profile confirm --data \"{data}\""
    cmd = get(prof, f"commands.{name}")
    if cmd is None:
        raise UsageError(
            f"verify: the workflow profile has no commands.{name}. Ask the user which command it is, then run\n"
            f"  {etk} profile set commands.{name} '\"<command>\"' --data \"{data}\"\n"
            f"then show them `{show}` and, once they agree,\n  {confirm}")
    argv = command_argv(cmd)
    if argv is None:
        raise UsageError(f"verify: commands.{name} is not a usable command line; fix it with\n"
                         f"  {etk} profile set commands.{name} '\"<command>\"' --data \"{data}\"\n  then {confirm}")
    why = confirmation_problem(prof, key)
    if checkout_mismatch(prof, ident):
        why = f"{RECONFIRM} ({moved(prof, ident) or 'binding changed'})"
    if why:
        raise UsageError(f"verify: commands.{name} ({clip(command_text(cmd), 80)}) is not confirmed: {why}. Show the "
                         f"user `{show}` and, once they agree that this command may run, run\n  {confirm}")
    ctype = a.type or (name if name in VERIFY_TYPES else "other")
    out = [sys.executable, "-X", "utf8", str(ETK_RUN), "exec", *a.gates, "--type", ctype, "--via", f"profile:{name}"]
    if a.timeout is not None:
        out += ["--timeout", a.timeout]
    if a.run is not None:
        out += ["--run", a.run]
    return out + ["--", *argv]


def run_verify(argv: list[str]) -> int:
    """Hand over to etk_run.py exec. POSIX: replace this process. Windows has no real exec (os.execv
    starts a new process and this one exits at once with 0), so wait for it and pass its code on."""
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == "nt":
        return subprocess.run(argv).returncode
    os.execv(argv[0], argv)
    return 127  # not reached


def report_dropped(dropped: list[str]) -> None:
    if dropped:
        print(f"dropped {', '.join(dropped)} (the profile was bound to another checkout or remote); "
              "answer them again here")


def edit(a, path: Path, ident: dict, store) -> int:
    """set / unset / confirm / remember, under the profile lock: each reads the file, changes it
    and saves it before another process may read it."""
    if a.cmd == "set":
        base, dropped = adopt(load(path), ident)
        prof = set_value(base, a.dotted, parse_value(a.value))
        store(stamp(prof, ident))
        print(f"set {a.dotted}")
        report_dropped(dropped)
    elif a.cmd == "unset":
        prof, dropped = adopt(load(path), ident)
        changed = unset_value(prof, a.dotted)
        was_dropped = any(d.split("=")[0] == a.dotted for d in dropped)
        if changed or dropped:
            store(stamp(prof, ident))
        if changed or was_dropped:
            print(f"unset {a.dotted}")
        else:
            print(f"{a.dotted} was not set", file=sys.stderr)
        report_dropped([d for d in dropped if d.split("=")[0] != a.dotted])
    elif a.cmd == "confirm":
        # What `brief` showed is `effective(...)`: after a checkout change, `auto` values were
        # hidden, so they must not be rebound and hashed as if the developer had approved them.
        raw = load(path)
        prof = stamp(effective(raw, ident) if checkout_mismatch(raw, ident) else raw, ident, rebind=True)
        prof["confirmed_at"] = prof["updated_at"]
        prof["confirmed_hash"] = settings_hash(prof)
        store(prof)
        print(f"confirmed {path}")
        if checkout_mismatch(raw, ident):
            rel = raw.get("release") if isinstance(raw.get("release"), dict) else {}
            report_dropped([f"release.{k}=auto" for k, v in rel.items() if v == "auto"])
    elif a.cmd == "remember":
        fact = clip(a.fact, MAX_FACT)
        if not fact:
            raise UsageError("remember needs a non-empty fact")
        prof = load(path)
        mem = prof.get("memory") if isinstance(prof.get("memory"), list) else []
        if any(isinstance(m, dict) and m.get("fact") == fact for m in mem):
            print(f"already remembered ({len(mem)} note(s))")
            return 0
        mem.append({"fact": fact, "source": a.source, "date": dt.date.today().isoformat()})
        prof["memory"] = mem[-MAX_MEMORY:]
        # A note grants nothing, so it keeps `updated_at` and doesn't call for a new confirm.
        store(prof if prof.get("updated_at") else stamp(adopt(prof, ident)[0], ident))
        print(f"remembered ({len(prof['memory'])} note(s))")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    entry = os.environ.pop("ETK_ENTRY", None)  # set by etk.sh; not passed on to `verify`'s command
    try:
        raw, rest = pop_data(argv)
        a = build_parser().parse_args(rest)
        data = data_dir(raw)
        saving = a.cmd in {"set", "unset", "confirm", "remember"}
        ident = identify(None, data)
        ident = keyed(ident, data, create=saving)
        global _ACTIVE_KEY
        migrate_legacy(data)
        _ACTIVE_KEY = binding_key(data)  # created just above when saving

        def store(prof: dict) -> None:
            save(path, prof, data)
            if saving and not _read_key(data / KEY_FILE):
                print(f"etk profile: could not store the binding key in {data}: this profile will be stale next time",
                      file=sys.stderr)
        path = profile_path(data, ident)
        if saving:
            with profile_lock(path, data):
                return edit(a, path, ident, store)
        if a.cmd == "verify":
            if entry != "verify":
                raise UsageError("verify runs commands: call it as `etk.sh verify ...`, not `etk.sh profile verify ...`")
            return run_verify(verify_argv(load(path), ident, data, a))
        if a.cmd == "path":
            print(path)
        elif a.cmd == "detect":
            print(json.dumps(detect(ident=ident), indent=2, ensure_ascii=False))
        elif a.cmd == "show":
            prof = load(path)
            if a.brief:
                print("\n".join(brief(prof, path, ident)))
            elif not prof:
                print("no workflow profile yet" if not a.json else "{}")
            else:
                print(json.dumps(prof, indent=2, ensure_ascii=False))
        elif a.cmd == "missing":
            for m in missing(load(path), ident):
                print(m)
        return 0
    except UsageError as e:
        print(f"etk profile: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"etk profile: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    utf8_stdio()
    sys.exit(main())
