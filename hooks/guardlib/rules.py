"""Data tables for the guard: roles, patterns, flag lists, tool lists. No logic."""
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



PREFIX = "engineering-team:"


READ_ONLY_ROLES = {"code-reviewer", "ux-reviewer", "scout"}


# Writes files only through Write/Edit, and only Markdown. No shell writes either.
DOCS_ONLY_ROLES = {"tech-writer"}


# Markdown that steers agents is config, not docs: the tech-writer doesn't touch it.
INSTRUCTION_MD = re.compile(r"(^|/)(CLAUDE(\.local)?|AGENTS|SKILL)\.md$|(^|/)\.claude/|(^|/)\.github/copilot-instructions\.md$", re.I)


# Interpreters running inline code, and markers of that code writing files.
INLINE_CODE = re.compile(r"^(python[\d.]*|pypy[\d.]*|node(js)?|ruby[\d.]*|perl[\d.]*|php[\d.]*|deno|bun|osascript)$")


WRITE_CODE = re.compile(
    r"writeFile|appendFile|writeSync|createWriteStream|copyFile|rmSync|unlinkSync|renameSync|"
    r"\.write_(text|bytes)\(|open\([^)]*,\s*(mode\s*=\s*)?['\"](r\+|[wax])|"
    r"os\.(remove|unlink|rename|replace|system|popen)|shutil\.|subprocess|child_process|"
    r"file_put_contents|File\.write|open\s*\(?\s*\w+\s*,\s*['\"]\s*\+?>|print\s*>\s*['\"]", re.I)


# Flags that make an interpreter run code given on the command line, or read it from stdin.
INLINE_FLAG = re.compile(r"^(-[a-zA-Z]*[ceEpr]|--eval|--print|-)$")


# perl/ruby -i (in place): `-i`, `-i.bak`, `-pi`, `-pie`; not `-Ilib`, `-Mstrict`, `-mstrict`.
PERL_INPLACE = re.compile(r"^-[pnlawsTtWXU0-9]*i")  # only switches that take no argument may precede i


FORMATTER_WRITE = {("prettier", "-w"), ("gofmt", "-w"), ("rubocop", "-a"), ("rubocop", "-A"), ("standardrb", "--fix"),
                   ("sed", "--in-place"), ("black", None), ("ruff", "format"), ("isort", None), ("rustfmt", None),
                   ("clang-format", "-i"), ("php-cs-fixer", "fix"), ("go", "fmt"), ("cargo", "fmt"), ("deno", "fmt"),
                   ("terraform", "fmt"), ("dprint", "fmt"), ("shfmt", "-w"), ("gofumpt", "-w"), ("goimports", "-w"),
                   ("autopep8", "--in-place"), ("autopep8", "-i"), ("yapf", "-i"), ("yapf", "--in-place"),
                   ("stylua", None), ("swiftformat", None)}


SECRET_NAME = re.compile(
    r"(^|/)(\.env(\.[\w-]+)?|id_rsa|id_ed25519|[^/]*\.pem|[^/]*\.p12|[^/]*\.key|credentials\.json"
    r"|service-account[^/]*\.json|\.npmrc|\.pypirc)$"
)


SECRET_OK = re.compile(r"\.(example|sample|template|dist)$")


GIT_GLOBAL_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}


WRAPPERS = {"sudo", "doas", "env", "command", "builtin", "nohup", "time", "exec", "xargs", "setsid", "timeout",
            "nice", "ionice", "stdbuf", "caffeinate", "unbuffer"}


# Options that take a value, and the plain flags we know for each wrapper. An option we
# don't know could swallow the next word, so the command can't be attributed: block.
WRAPPER_OPTS_WITH_ARG = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-T", "-r", "-t", "-U", "-D", "-R"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "--unset", "--chdir"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "caffeinate": {"-t", "-w"},
    "xargs": {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--max-args", "--max-procs", "--delimiter"},
    "exec": {"-a"},
    "time": {"-f", "-o", "--format", "--output"},
}


def dash(letters: str) -> set:
    return {f"-{c}" for c in letters}


WRAPPER_FLAGS = {
    "sudo": dash("EHnSsibAkKPelv"), "doas": dash("ns"), "env": dash("i0v"), "command": dash("pvV"),
    "timeout": {"--preserve-status", "--foreground", "-v", "--verbose"}, "ionice": {"-t"},
    "caffeinate": dash("dimsu"), "time": dash("pva") | {"--append", "--portability", "--verbose"},
    "exec": dash("cl"), "setsid": dash("cfw"), "unbuffer": {"-p"}, "builtin": set(), "nohup": set(), "stdbuf": set(),
    "xargs": dash("0rtpxo") | {"--null", "--no-run-if-empty", "--verbose", "--interactive"}, "nice": set(),
}


WRAPPER_POSITIONALS = {"timeout": 1}  # the duration


# Words that start a command inside compound syntax (`if x; then y; fi`, `{ y; }`, `! y`).
SHELL_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "{", "}", "!", "fi", "done", "case", "in",
                  "esac", "select", "coproc"}


SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}

WINDOWS = os.name == "nt"
# Extensions Windows adds when it looks a program up; `git.exe` runs git.
WINDOWS_EXTS = {".exe", ".com", ".cmd", ".bat"}
# Windows programs that run commands in a language this guard doesn't parse (cmd, PowerShell) or
# somewhere it can't see (WSL, a new console or window). Our agents use the Bash tool, so on Windows
# these are blocked as programs. Elsewhere the names are free for ordinary tools (`./start`, `wt`).
WINDOWS_LAUNCHERS = {"cmd", "powershell", "pwsh", "powershell_ise", "wsl", "wslg", "winpty", "start",
                     "conhost", "wt", "cscript", "wscript", "mshta", "runas", "schtasks", "rundll32",
                     "mintty", "forfiles", "git-bash", "git-cmd", "wmic", "explorer"} if WINDOWS else set()


MAX_DEPTH = 4


UNSET: Any = object()  # "not given", as opposed to None (= directory unknown)


OPERATORS = ["&>>", "<<<", "<<-", ">>", "&&", "||", ";;", "|&", "&>", ">&", "<&", ">|", "<<", "<>",
             ";", "&", "|", "(", ")", "<", ">"]


REDIRECTS = {"<", ">", ">>", ">|", "&>", "&>>", ">&", "<&", "<>", "<<", "<<-", "<<<"}


PUSH, POP = "push", "pop"


ASSIGN_RE = re.compile(r"^\w+(\[[^\]]*\])?\+?=", re.S)


CHECKOUT_OK_FLAGS = {"-b", "-B", "--detach", "-q", "--quiet", "--track", "-t", "--no-track"}


# Config that decides where a push goes or which programs git runs. A subagent changing it could
# redirect the Lead's next push (or select another developer's workflow profile), so only reads pass.
GIT_CONFIG_GUARDED = re.compile(r"^((remote|url|filter|diff|credential|include|includeif|branch|alias|pager|"
                                r"sequence|gpg|merge|http|submodule)(\.|$)|core\.(hookspath|sshcommand|fsmonitor|pager|"
                                r"editor|askpass|gitproxy|attributesfile|excludesfile|worktree)$|"
                                r"commit\.gpgsign$|push\.)", re.I)


GIT_CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool",
                    "--list", "-l"}


GIT_CONFIG_WRITES = {"--add", "--unset", "--unset-all", "--replace-all", "--rename-section", "--remove-section"}


GIT_CONFIG_WITH_VALUE = {"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"}


GIT_REMOTE_WRITES = {"add", "set-url", "rename", "remove", "rm", "set-branches"}


SQL_DESTRUCTIVE = re.compile(r"\b(drop\s+(table|database)|truncate\s+table|dropdatabase)", re.I)


PKG_OPTS = {"--prefix", "--workspace", "-w", "--filter", "-C", "--registry", "--cwd", "--userconfig", "--cache"}


KUBE_OPTS = {"-n", "--namespace", "--context", "--cluster", "--user", "--kubeconfig", "-s", "--server", "--token",
             "--as", "--as-group", "--cache-dir", "--certificate-authority", "--client-certificate", "--client-key",
             "--request-timeout", "--tls-server-name", "--username", "--password"}


HELM_OPTS = {"-n", "--namespace", "--kube-context", "--kubeconfig", "--kube-token", "--kube-as-user",
             "--kube-apiserver", "--registry-config", "--repository-config", "--repository-cache"}


DOCKER_OPTS = {"-H", "--host", "--context", "-c", "-l", "--log-level", "--config", "--tlscacert", "--tlscert", "--tlskey"}


# tool -> (global options that take a value, {first subcommand(s)}, reason)
DEPLOY_TOOLS = {
    "npm": (PKG_OPTS, {("publish",), ("unpublish",)}, "publishing packages needs explicit user approval"),
    "pnpm": (PKG_OPTS, {("publish",), ("unpublish",)}, "publishing packages needs explicit user approval"),
    "yarn": (PKG_OPTS, {("publish",), ("npm", "publish")}, "publishing packages needs explicit user approval"),
    "bun": (PKG_OPTS, {("publish",)}, "publishing packages needs explicit user approval"),
    "cargo": ({"-Z", "--config", "--manifest-path"}, {("publish",)}, "publishing packages needs explicit user approval"),
    "twine": (set(), {("upload",)}, "publishing packages needs explicit user approval"),
    "gem": (set(), {("push",)}, "publishing packages needs explicit user approval"),
    "shopify": ({"--path", "--store", "-s"}, {("app", "deploy"), ("app", "release"), ("theme", "push"),
                                              ("theme", "publish"), ("theme", "delete")},
                "deploying to a Shopify store needs explicit user approval"),
    "fly": (set(), {("deploy",)}, "deploys need explicit user approval"),
    "flyctl": (set(), {("deploy",)}, "deploys need explicit user approval"),
    "firebase": (set(), {("deploy",)}, "deploys need explicit user approval"),
    "serverless": (set(), {("deploy",)}, "deploys need explicit user approval"),
    "sls": (set(), {("deploy",)}, "deploys need explicit user approval"),
    "wrangler": (set(), {("deploy",), ("publish",)}, "deploys need explicit user approval"),
    "cdk": (set(), {("deploy",), ("destroy",)}, "deploys need explicit user approval"),
    "kubectl": (KUBE_OPTS, {(v,) for v in ("apply", "delete", "replace", "rollout", "patch", "scale", "create", "edit",
                                           "drain")}, "infrastructure changes need explicit user approval"),
    "helm": (HELM_OPTS, {(v,) for v in ("install", "upgrade", "uninstall", "rollback", "delete")},
             "infrastructure changes need explicit user approval"),
    "terraform": (set(), {("apply",), ("destroy",)}, "infrastructure changes need explicit user approval"),
    "tofu": (set(), {("apply",), ("destroy",)}, "infrastructure changes need explicit user approval"),
    "pulumi": ({"--cwd", "-C", "--stack", "-s"}, {("up",), ("destroy",)}, "infrastructure changes need explicit user approval"),
    "docker": (DOCKER_OPTS, {("push",), ("image", "push"), ("manifest", "push"), ("compose", "push")},
               "pushing images needs explicit user approval"),
    "gh": ({"-R", "--repo"}, {("pr", "merge"), ("release", "create"), ("repo", "delete")},
           "merging/releasing needs explicit user approval"),
}


RUNNERS = {"npx", "bunx", "pnpx", "pnpm", "yarn", "npm", "uvx", "pipx", "python", "python3"}


SHELL_WRITERS = {"rm", "mv", "cp", "tee", "touch", "truncate", "dd", "chmod", "chown", "ln", "patch", "install"}


SAFE_SINKS = {"/dev/null", "/dev/stderr", "/dev/stdout"}


HOOK_NAMES = "BASH_ENV|PS0|PS4|PROMPT_COMMAND"


HOOK_VAR = re.compile(rf"^({HOOK_NAMES})(\[[^\]]*\])?(\+?=.*)?$", re.S)


DECLARERS = {"export", "declare", "typeset", "readonly", "local"}


SHELL_OPT_WITH_ARG = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}


TOOL_HOME_DIRS = (".claude", ".pyenv/versions", ".pyenv/shims", ".local/share/uv/python", ".asdf/installs/python",
                  ".asdf/shims", ".local/share/mise/installs/python", ".local/share/mise/shims",
                  ".local/lib", "Library/Python")  # Python's user site-packages (Linux, macOS)
if WINDOWS:  # where find-python.sh looks on Windows, and the user site-packages every Python reads
    TOOL_HOME_DIRS += ("AppData/Local/Programs/Python", "AppData/Roaming/uv/python", ".pyenv/pyenv-win",
                       "AppData/Roaming/Python")


TOOL_HOME_FILES = (".claude.json",)


GLOB_CAP = 256


ETK_ENTRYPOINTS = {"etk.sh", "etk_run.py"}


PROFILE_WRITES = {"set", "unset", "confirm", "remember"}


# The `etk run` subcommands a subagent may use: they read. Every other one writes the ledger (Lead only), so a
# new subcommand is blocked until someone lists it here. `exec` has its own checks (etk_exec_command).
LEDGER_READS = {"check", "render", "status", "latest", "ready", "preflight", "stats", "exec"}


# `<launcher> run <command>`: the command is checked as if it were typed directly.
LAUNCHERS = {**{p: {"run"} for p in ("uv", "poetry", "pipenv", "pdm", "hatch", "rye", "pipx", "conda", "mamba",
                                      "dotenv")},
             "pixi": {"run", "exec"},
             **{p: {"exec", "dlx", "x"} for p in ("npm", "pnpm", "yarn", "bun")},
             "bundle": {"exec"}, "direnv": {"exec"}, "nix": set()}


# These run their first argument without a keyword.
DIRECT_LAUNCHERS = {"npx", "bunx", "pnpx", "uvx", "dotenv"}


# These may hand their command word to a shell (`npx -c`, `pnpm exec -c`, `bun exec "..."`, `pixi run "..."`).
SHELL_LAUNCHERS = {"npm", "npx", "pnpm", "pnpx", "yarn", "bun", "bunx", "pixi"}
LAUNCHER_FLAGS = {"-y", "--yes", "--no", "--no-install", "-q", "--quiet", "-s", "--silent"}
LAUNCHER_VALUE_OPTS = {"-p", "--package", "-w", "--workspace", "-F", "--filter", "--cwd", "--prefix", "-e",
                       "--environment", "--manifest-path", "--registry", "--cache", "--userconfig"}


# Used where etk_run.py is only a word in some other program's arguments (`uv run etk_run.py gate ...`).
LEDGER_WRITES = {"init", "phase", "authorize", "act", "decide", "gate", "ac", "finding", "command", "close",
                 "followup", "spawn", "note", "baseline", "skip"}


GIT_READ = {"diff", "log", "show", "status", "grep", "blame", "rev-parse", "ls-files", "ls-tree", "merge-base",
            "rev-list", "shortlog", "describe", "cat-file", "show-ref", "for-each-ref", "name-rev", "diff-tree",
            "diff-files", "diff-index", "count-objects", "check-ignore", "ls-remote", "version", "help",
            "whatchanged", "show-branch", "range-diff", "cherry", "verify-commit", "verify-tag"}


LIST_FLAGS = {"-a", "-r", "-v", "-vv", "-l", "--list", "--show-current", "--all", "--remotes", "--verbose", "-n", "-i",
              "--contains", "--no-contains", "--merged", "--no-merged", "--sort", "--format", "--points-at",
              "--column", "--no-column", "--color", "--no-color", "--ignore-case"}


INSTALL_SUBS = {
    "npm": {"install", "i", "ci", "add", "remove", "rm", "uninstall", "update", "upgrade", "link", "unlink", "dedupe",
            "prune", "rebuild", "init", "version", "patch", "install-test"},
    "pip": {"install", "uninstall", "download"}, "poetry": {"add", "install", "remove", "update", "lock", "init"},
    "uv": {"add", "sync", "remove", "lock", "init", "venv"}, "bundle": {"install", "update", "add", "remove"},
    "composer": {"install", "update", "require", "remove"}, "cargo": {"install", "add", "remove", "update", "fix"},
    "go": {"get", "install", "generate"}, "gem": {"install", "uninstall", "update"},
    "brew": {"install", "uninstall", "remove", "upgrade", "update"},
    "apt": {"install", "remove", "upgrade", "update", "purge"}, "apk": {"add", "del", "upgrade", "update"},
}


for _alias, _base in {"pnpm": "npm", "yarn": "npm", "bun": "npm", "pip3": "pip", "apt-get": "apt", "dnf": "apt",
                      "yum": "apt"}.items():
    INSTALL_SUBS[_alias] = INSTALL_SUBS[_base]


QA_GIT = {"add", "commit"}


GIT_ENV_HOOKS = re.compile(r"^(GIT_CONFIG_COUNT|GIT_CONFIG_KEY_\d+|GIT_CONFIG_VALUE_\d+|GIT_CONFIG_PARAMETERS|"
                           r"GIT_CONFIG_GLOBAL|GIT_CONFIG_SYSTEM|GIT_EXTERNAL_DIFF|GIT_SSH|GIT_SSH_COMMAND|GIT_PAGER|"
                           r"GIT_ASKPASS|GIT_PROXY_COMMAND|GIT_EDITOR|GIT_SEQUENCE_EDITOR|GIT_EXEC_PATH|"
                           r"HOME|XDG_CONFIG_HOME|GIT_DIR|GIT_WORK_TREE|GIT_CONFIG|GIT_CONFIG_NOSYSTEM|GIT_COMMON_DIR|"
                           r"GIT_INDEX_FILE|GIT_OBJECT_DIRECTORY|GIT_ALTERNATE_OBJECT_DIRECTORIES)(=|$)")


_DIFF = """--stat --shortstat --numstat --name-only --name-status --summary --patch --no-patch --raw --cached --staged
--no-index --check --quiet --exit-code --color --no-color --color-words --color-moved --word-diff --word-diff-regex
--minimal --patience --histogram --diff-algorithm --ignore-space-change --ignore-all-space --ignore-blank-lines
--ignore-space-at-eol --ignore-cr-at-eol --find-renames --find-copies --find-copies-harder --no-renames
--diff-filter --function-context --unified --abbrev --full-index --binary --src-prefix --dst-prefix --no-prefix
--relative --text --submodule --dirstat --compact-summary --stat-width --stat-name-width --stat-count
--inter-hunk-context --merge-base --cc --combined --dense-combined --no-ext-diff --indent-heuristic
--no-indent-heuristic --irreversible-delete --pickaxe-all --pickaxe-regex --break-rewrites --find-object
--ws-error-highlight --line-prefix --no-color-moved --skip-to --rotate-to
-p -u -s -z -a -b -w -M -C -B -R -S -G -U -l -q -W -1 -2 -3 --""".split()


_LOG = """--oneline --graph --decorate --no-decorate --all --branches --tags --remotes --first-parent --merges --no-merges
--max-count --skip --since --until --after --before --author --committer --grep --invert-grep --all-match
--regexp-ignore-case --extended-regexp --fixed-strings --perl-regexp --format --pretty --date --reverse --follow
--simplify-by-decoration --simplify-merges --abbrev-commit --no-abbrev-commit --topo-order --date-order
--author-date-order --ancestry-path --left-right --cherry-pick --cherry-mark --cherry --boundary --walk-reflogs
--children --parents --show-signature --notes --no-notes --source --use-mailmap --no-use-mailmap --encoding
--log-size --relative-date --count --exclude --glob --not --no-walk --do-walk --full-history --sparse --dense
--show-pulls --max-parents --min-parents --left-only --right-only --objects --header --timestamp
-n -i -E -F -P -g -m -c -L --decorate-refs --decorate-refs-exclude --bisect --stdin --remove-empty""".split()


GIT_OPTION_ALLOW: dict = {}


GIT_OPTION_ALLOW.update({
    "diff": set(_DIFF), "diff-tree": set(_DIFF) | {"-r", "-t", "--root", "--stdin", "--no-commit-id", "-c"},
    "diff-files": set(_DIFF), "diff-index": set(_DIFF), "range-diff": set(_DIFF),
    "log": set(_DIFF) | set(_LOG), "show": set(_DIFF) | set(_LOG), "whatchanged": set(_DIFF) | set(_LOG),
    "rev-list": set(_LOG),
    "shortlog": set(_LOG) | {"-s", "-e", "--summary", "--numbered", "--email", "--group"},
    "status": set("""--short --branch --porcelain --long --untracked-files --ignored --ignore-submodules --no-renames
        --find-renames --column --no-column --show-stash --ahead-behind --no-ahead-behind --verbose -s -b -u -v -z
        --renames""".split()),
    "grep": set("""--count --line-number --ignore-case --word-regexp --invert-match --files-with-matches
        --files-without-match --name-only --extended-regexp --basic-regexp --perl-regexp --fixed-strings --no-index
        --untracked --cached --no-color --color --heading --break --full-name --max-depth --recursive
        --no-recursive --context --after-context --before-context --function-context --show-function --null --and
        --or --not --all-match --threads --quiet --only-matching --text --column --no-exclude-standard
        --exclude-standard -c -n -i -w -v -l -L -h -H -E -G -P -F -I -a -z -o -q -e -f -A -B -C -W -p -r --""".split()),
    "blame": set("""--porcelain --line-porcelain --incremental --show-name --show-number --show-email --date --abbrev
        --root --reverse --first-parent --since --ignore-rev --ignore-revs-file --show-stats --score-debug
        --minimal -L -p -s -e -w -M -C -b -f -n -t -l -c --""".split()),
    "rev-parse": set("""--short --verify --abbrev-ref --show-toplevel --git-dir --git-common-dir --absolute-git-dir
        --is-inside-work-tree --is-inside-git-dir --is-bare-repository --show-prefix --show-cdup --symbolic
        --symbolic-full-name --quiet --revs-only --no-revs --flags --no-flags --all --branches --tags --remotes
        --default --sq --path-format --show-superproject-working-tree --git-path --is-shallow-repository
        --show-object-format --prefix -q --""".split()),
    "ls-files": set("""--cached --deleted --modified --others --ignored --stage --unmerged --killed --exclude-standard
        --full-name --error-unmatch --directory --no-empty-directory --eol --abbrev --deduplicate --format --sparse
        --recurse-submodules --exclude -x -c -d -m -o -i -s -u -k -t -v -z -f --""".split()),
    "ls-tree": set("-r -d -t -l -z --name-only --name-status --full-name --full-tree --abbrev --long --object-only --".split()),
    "merge-base": set("--is-ancestor --octopus --independent --fork-point --all -a --".split()),
    "describe": set("""--tags --all --long --abbrev --always --contains --match --exclude --first-parent --dirty
        --candidates --exact-match --broken --debug""".split()),
    "cat-file": set("""-p -t -s -e --batch --batch-check --batch-all-objects --allow-unknown-type --follow-symlinks
        --batch-command --buffer -Z --""".split()),
    "show-ref": set("--heads --tags --verify --hash --abbrev --head --dereference --quiet --exists -d -s -q --".split()),
    "for-each-ref": set("""--format --sort --count --contains --no-contains --merged --no-merged --points-at --shell
        --perl --python --tcl --stdin --include-root-refs --ignore-case --omit-empty""".split()),
    "name-rev": set("--tags --refs --name-only --no-undefined --always --all --exclude".split()),
    "count-objects": set("-v -H --verbose --human-readable".split()),
    "check-ignore": set("-v -n --verbose --non-matching --stdin -z -q --quiet --no-index --".split()),
    "ls-remote": set("--heads --tags --refs --get-url --symref --sort -q --quiet -h -t --".split()),
    "version": {"--build-options"},
    "help": {"-a", "-g", "--all", "--guides"},
    "show-branch": set("""-a -r --all --remotes --topics --current --more --list --merge-base --independent --sha1-name
        --no-name --sparse --date-order --topo-order""".split()),
    "cherry": {"-v"}, "verify-commit": set("-v --verbose --raw".split()), "verify-tag": set("-v --verbose --raw".split()),
    "config": set("""--get --get-all --get-regexp --list -l --local --global --system --worktree --show-origin
        --show-scope --name-only -z --null --type --bool --int --default --includes --no-includes -f --file""".split()),
})


GIT_OPTION_ALLOW.update({
    "branch": LIST_FLAGS, "tag": LIST_FLAGS,
    "remote": {"-v", "--verbose", "--push", "--all"}, "worktree": {"--porcelain", "-z", "--verbose", "--detach", "--quiet", "-q", "-b", "-B"},
    "stash": set(_DIFF) | {"--include-untracked", "--only-untracked"},
    "reflog": set(_LOG) | {"--date"}, "submodule": {"--cached", "--recursive", "--quiet", "-q"},
    "add": set("""-A --all -u --update -N --intent-to-add -v --verbose -n --dry-run --ignore-errors --renormalize
        --no-warn-embedded-repo --""".split()),
    "commit": set("""-m --message -F --file -a --all -q --quiet --allow-empty --no-verify -s --signoff --author --date
        -v --verbose --no-edit --allow-empty-message --""".split()),
})


SHORT_WITH_VALUE = {"-n", "-U", "-S", "-G", "-L", "-M", "-C", "-x", "-A", "-B", "-e", "-f", "-m", "-u", "-l", "-c"}


SNAPSHOT_FLAGS = {"--updateSnapshot", "--update-snapshot", "--update-snapshots", "--snapshot-update", "-update",
                  "--update-snapshots=all", "--update-snapshots=changed", "--update-snapshots=missing"}


SNAPSHOT_ENV = re.compile(r"^(UPDATE_SNAPSHOTS?|SNAPSHOT_UPDATE|INSTA_UPDATE|UPDATE_GOLDEN|GOLDEN_UPDATE)(=|$)", re.I)


# Browser tools act on pages, not on the project; everything else is judged by what its name says it does.
MCP_BROWSER = re.compile(r"^mcp__(claude-in-chrome|[\w-]*chrome-devtools[\w-]*|[\w-]*playwright[\w-]*)__")


MCP_WRITE_VERBS = {"push", "merge", "create", "delete", "write", "update", "publish", "deploy", "remove", "edit",
                   "commit", "upload", "send", "post", "promote", "put", "patch", "insert", "add", "set", "move",
                   "rename", "resolve", "reopen"}


MCP_READ = re.compile(r"^mcp__([\w-]*context7[\w-]*)__(resolve-library-id|get-library-docs)$")


# Tools that only read, plan or report. Any other tool not checked in decide() is
# blocked for our agents, so a new shell-capable tool can't slip past the policy.
SAFE_TOOLS = {"Read", "Glob", "Grep", "LS", "NotebookRead", "LSP", "WebFetch", "WebSearch",
              "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "TaskOutput",
              "BashOutput", "KillShell", "KillBash", "TaskStop", "ToolSearch", "Skill",
              "ListMcpResourcesTool", "ReadMcpResourceTool", "SendMessage"}


SHELL_TOOLS = {"Bash", "Monitor"}
