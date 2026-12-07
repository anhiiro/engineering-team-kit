# Known limitations

Honest list. If one of these bites you, an issue is welcome.

## Verification

- **UI checks need a browser tool.** Without Claude in Chrome, a Playwright MCP server, or
  similar in the session, G5 ends up `BLOCKED` and the report says "static review only".
  That's by design, but it means UI tasks can't reach `COMPLETE` in such sessions.
  To add one:
  - Playwright MCP (headless, works in CI and over SSH):
    `claude mcp add playwright -- npx @playwright/mcp@latest`
    (needs Node 18+; the first run downloads a browser, or run `npx playwright install chromium`).
  - Claude in Chrome (your real browser, with your logins): install the extension and
    start Claude Code with `claude --chrome`, or enable it in `/chrome`.
  The `ux-reviewer` inherits MCP tools from your session, so no plugin change is needed.
- **Runtime verification needs a way to run the thing.** The checker only *warns* when a
  non-tiny build has no `runtime`/`e2e` evidence: some changes (a library function,
  a migration you can't run locally) have no reasonable way to be driven. Add `verify`
  commands to the project config so the team knows how.
- **No tests, no G3 PASS.** Projects without automated tests (many Liquid themes, small
  scripts) get G3 `NOT_APPLICABLE` with `reason_code: no_test_setup` at best, and the report
  says so. The team may write ad-hoc checks (e.g. rendering a Liquid snippet with
  `liquidjs` in a scratch dir), which count as evidence but aren't a test suite.
- **The ledger checker checks consistency, not truth.** It refuses a `PASS` without a
  command and exit code, but it can't prove the command really ran. That rests on the
  Lead following the protocol, on reviewers re-running things, and on you reading the
  report. In the end-to-end runs the Lead did re-run claimed tests and opened screenshots
  itself, but a model can still make mistakes.
- **The ledger signature catches accidents, not forgery.** Version 3 ledgers carry an
  HMAC-SHA256 `mac` keyed with `~/.claude/etk/ledger.key` (or `$ETK_KEY_FILE`). Any code running
  as your user, including a test suite started by `exec`, can read that key and sign a forged
  ledger, and can edit the `ledger.key.runs` list beside it that catches a rewrite to version 2.
  So it stops casual and accidental edits, not a deliberate one. A lost or replaced key makes
  every version 3 run read `TAMPERED`: start a new run. Version 1 and 2 ledgers are unsigned
  (a warning says so) and lose the etk writes made while an `exec` ran.

## Learning and evals

- **`retro` is only as good as the ledgers.** It reads `.etk/runs/`, which is local and
  git-excluded. A fresh clone or another machine starts with no history. Categories are
  set by reviewers and can be inconsistent; the stats are a prompt for judgement, not a
  metric to optimise.
- **Hardening proposals aren't applied automatically.** A new lint rule or CI step is a
  project change. The team proposes; you decide.
- **Evals run on a patched copy.** In Claude Code 2.1.329 the eval sandbox makes the
  harness's own shell wrapper fail (`read-only file system: …/tmp/claude-<uid>/cwd-…`), which
  aborts any skill that has a `` !`…` `` injection line, from a plain terminal as well. Nothing
  in the docs mentions it. `evals/run.sh` works around it by evaluating a temporary copy where
  that line is a Bash instruction, so the evals don't exercise the injection itself; the e2e
  runner (`tests/e2e/run.py`) does. Worth reporting upstream (`/feedback`).
- **Evals cost money and are noisy.** Each case is a real model run plus an LLM judge
  (about $0.2–0.3 for a simple case, more for a build; `evals/BASELINE.md` has the numbers). Run them when you change a skill or agent, not on every
  commit. One run is a sample, not proof: use `--runs` for anything you rely on.
- **Model aliases depend on your plan.** `haiku`/`sonnet`/`opus` resolve to whatever your
  account maps them to. If a model isn't available the agent falls back per Claude Code's
  rules; set `models` in the project config to pin something else.

## Guard hook

- **It's a seatbelt, not a sandbox.** It parses commands and blocks the destructive things
  agents actually do (push, deploy, reset/stash/clean, `rm -rf` outside the project,
  writing or staging secret files, writes by reviewers). A deliberately obfuscated command, or code inside a
  test file that `npm test` then runs, can still get past it: a program name built at run time
  (`x=git; $x push`, `"$@"`, `$(echo push)`, `read`/`printf -v`, IFS splitting) or by brace
  expansion (`{git,} push`, `git pus{h,}`) is not resolved. Use your normal Claude Code
  permission settings and, for untrusted code, a container.
- **It doesn't stop a subagent reading secrets.** `Read` on `.env` and `cat .env` pass for every
  role, and a developer's `gh auth token` or `git credential fill` passes too (the read-only roles
  are held to a short list of git subcommands, which excludes `credential`). The only reads it blocks are the keys that sign the
  ledger and the profile (`~/.claude/etk/`, `$ETK_KEY_FILE`, any `binding.key`), also through
  `Grep` or `grep -r` over a folder that holds them. Secret files are judged by name (after
  resolving links and 8.3 names), except `.npmrc`, which counts only when it holds a token;
  `.env.example`-style names and key files under a test-fixture folder are allowed.
- **It is a best-effort tripwire built on a static shell parse, not a sandbox.** It reads the
  command text and guesses what the shell will do (which directory later segments run in,
  what a wrapper or option swallows, what `eval`, `trap` or a here-string will execute).
  Shells have more ways to surprise a static reader than any list covers, so expect the
  occasional bypass and the occasional false block. Where the parse is ambiguous the guard
  blocks rather than guesses, but it can't promise to catch everything. Real isolation
  needs OS-level controls: a container or VM, a read-only mount or separate user for the
  read-only roles, and credentials that can't push or deploy.
- **Unknown tools are blocked for engineering-team agents.** The hook sees every tool call.
  `Bash` and `Monitor` commands go through the same shell checks; file tools and `mcp__*`
  tools have their own rules; a short list of read-only tools (Read, Grep, Glob, WebFetch…)
  passes. Anything else is blocked for our agents. If Claude Code adds a harmless tool and
  an agent needs it, add it to `SAFE_TOOLS` in `hooks/guardlib/rules.py`. The main session only pays
  for a `sh` start per tool call; the wrapper exits before Python runs. A subagent call pays for the
  guard itself (see [What the guard costs](#what-the-guard-costs)), with the interpreter cached in
  `guard-python` in the plugin data dir; delete that file to force a fresh search. A cached
  interpreter must answer through a handshake from `guard.py` itself, which catches a stale or
  nonsense cache. It is not proof against code that deliberately plants a program imitating it.
- **Only some launchers are looked through.** The command behind `uv run`, `uvx`, `poetry run`,
  `pipenv run`, `pdm run`, `hatch run`, `rye run`, `pipx run`, `pixi run`, `conda`/`mamba run`,
  `npx`, `bunx`, `npm`/`pnpm`/`yarn`/`bun exec|dlx`, `bundle exec`, `dotenv`, `direnv exec` and
  `nix ... -c` is checked like any other. Their options are only partly known, so an unusual
  spelling (a value-taking option the guard has never seen) can still hide a command. Other launchers are not, and neither is code passed
  inline to an interpreter (`python -c`, `node -e`).
- **Profile and release records are protected by name, not by a secret.** Subagents can't
  write into the plugin data dir or `.etk/` (or `cd` into them), and can't run `profile set…`
  or any `etk run` subcommand that writes (they may run `check`, `render`, `status`, `latest`,
  `ready`, `preflight`, `stats`, and `etk.sh exec` or `etk.sh verify` where their role allows the command). They also can't change remotes, branch push
  targets, URL rewrites, proxy and TLS settings (`http.*`), submodule settings, hooks, filters, diff and merge drivers, credentials, includes,
  aliases, pagers, editors or signing programs through `git config`/`git remote`, or write
  `.git/config`, `.git/hooks/`, `.git/info/`, `~/.gitconfig` or `~/.config/git/`, because those
  decide where the Lead pushes or what git runs for it. The profile is looked up by the
  origin URL; its `auto` settings only count in the checkout and for the push URL it was
  confirmed with (keyed hashes, never stored as text, of the raw list of every push URL and fetch URL of `origin`, in order, never parsed, and of the git settings that decide where a push goes: `remote.origin.*` other than the URLs, refspecs and fetch housekeeping, `core.sshCommand`, `core.gitProxy`, `http.*`, `push.*`, `submodule.recurse` and `submodule.*.url`, but not `remote.origin.gh-resolved`, which `gh repo set-default` writes and which does not change where a push goes (it does choose the repository `gh pr create` targets, see Not covered); `release.push: auto` also needs a plain `git push` to go to `origin`). The hash key is a random per-data-dir secret (`binding.key`, mode 0600), which also keys the `confirmed_hash` that `profile confirm` stores; if it is lost or unusable a new one is made and every profile is stale until you confirm it again. Profiles confirmed before 0.9.0 are upgraded to the keyed form once, by the first profile or ledger command that has the key (a `confirm-keyed` marker in the data dir records it); after that an unkeyed hash confirms nothing. Code that can write the data dir before that first command could plant an unkeyed hash that gets upgraded. `--data` must be a folder directly in `<CLAUDE_CONFIG_DIR or ~/.claude>/plugins/data/` whose name contains `engineering-team`; a caller that controls `CLAUDE_CONFIG_DIR` can still point it elsewhere. The `team` Lead is instructed to run `etk run preflight --action push|pr --data DATA RUN` immediately before `git push` and `gh pr create`, and when it runs it fails, before anything is sent, if a profile-authorized push or PR no longer matches. Running it is a step the Lead follows: the guard does not enforce it and nothing records that it ran, so a Lead that skips it is caught only by the audit in `act`, after the push. `etk run act` repeats the check when it records the step, and that record is only an audit: it stores `binding_ok: false` (also with `--force-record`) and `run check` then fails the run. Known limits: `git remote get-url` does not see a push configured outside git (a wrapper or alias), and the check compares what `git` reports at that moment, not what the push command finally does. `submodule.*.url` is kept because `git submodule sync` copies it into the submodule's own remote, which a recursive push uses; the cost is one false "stale" the first time `git submodule update --init` or `sync` writes it, cured by `profile confirm`. Only the submodule URLs in the repository's git config are hashed, not `.gitmodules` or the submodule's own config. A `--data` dir inside the repository's work tree is refused by `profile`, `etk run authorize|preflight|act` (exit 2) and `discover` (profile shown as unknown), for git and svn working copies. The check is against the current work tree only: not the main worktree when run from a linked worktree, not the superproject from inside a submodule, and on a case-insensitive file system paths compare as typed. The settings text that is hashed is the matching `key=value` lines sorted and joined with newlines, so contrived configs (values containing newlines, repeated keys where the last one wins) can alias one another. If the binding key cannot be stored (a data dir that is unwritable or on a file system without hard links), the saving profile commands warn on stderr and the profile will be stale next time. Not covered: for a `pr`, the repository `gh pr create` targets (`remote.*.gh-resolved`, the `GH_REPO` variable); environment variables (`GIT_SSH_COMMAND`, `GIT_SSH`, `HTTPS_PROXY`), `~/.ssh/config`, `.git/hooks/pre-push` and `core.hooksPath`, `credential.*`, `remote.origin.push` and other refspecs (which refs go, not where), and a change made between `preflight` and the push. A copy of the scripts, or inline code that builds the
  path at runtime, gets past that, like any other guard gap. `run check` still requires
  every release action to match a permission that quotes your words, and the Lead,
  not a subagent, runs every outward step.
- **User-level tool files are off limits to subagents.** They can't write anything under `~/.claude`
  (settings, installed plugins including this hook's code, hooks), `~/.claude.json`, an interpreter
  name in a PATH folder under your home (`~/.local/bin/python*`), or the pyenv, uv, asdf and mise
  Python and shim folders, because those decide what runs for you and for
  the guard. Same limit as above: judged by the path the command names.
  Wildcards are expanded (at most 256 matches, two wildcard parts, no `**`); a deeper pattern
  is blocked only when its fixed part leads into those folders, so a symlink hidden inside a deep
  wildcard part gets through.
  For a hard limit, add the settings below to your own `~/.claude/settings.json` (a plugin can't
  ship them): the sandbox is enforced by the OS for Bash and its children, subagents included, and
  the deny rule covers the file tools as well. Check the key names against your Claude Code version.

  ```json
  {
    "sandbox": { "enabled": true,
      "filesystem": { "denyWrite": ["~/.claude", "~/.claude.json", "~/.pyenv", "~/.local/bin"] } },
    "permissions": { "deny": ["Edit(~/.claude/**)"] }
  }
  ```
- **Project settings are guarded, project hooks aren't.** Subagents can't write
  `.claude/settings.json`, `.claude/settings.local.json`, `.claude/engineering-team.json` or the
  plugin's own code, but scripts under `.claude/hooks/` are not guarded, and the plugin's code is
  protected only when the project isn't the plugin itself.
- **A slow check blocks.** Claude Code lets a tool call through when a hook times out, so the
  guard stops itself after 8 seconds (the hook's limit is 10) and blocks with a message.
- **`etk exec` keeps the command's hands off the ledger, not off the file.** The command
  `exec` runs is repository code (a test suite). On a version 3 ledger, `exec` keeps the etk
  writes made while it ran (they are signed) and discards, with a warning, any unsigned change;
  on older ledgers it restores everything but appended gate command records. Either way a test
  can't quietly add authorizations or flip a gate, but same-user code can read the signing key
  (see Verification) or write `.etk/runs/<id>/gates.json` after `exec` ends (a background
  process it leaves behind, a later build step); only OS-level isolation stops that.
- **A cd the guard can't follow hides where relative paths land.** `cd x; cmd` (or `||`) is
  judged both as if the `cd` worked and as if it failed, at most 8 times per command; after that,
  and for `cd $X`, later relative paths are treated as outside the project. `cd ~/…` and
  `cd $HOME/…` are expanded from the hook's own HOME, unless the command mentions `HOME` in any
  other way (`HOME=/x cd ~/…`, `export HOME=…`); then they can't be placed either and aren't
  attributed to the plugin data dir.
- **`etk.sh exec` and `etk.sh verify` are only as guarded as the guard's wrapper handling.**
  `exec <gate> --type t -- <cmd>` runs `<cmd>` itself, so for a guarded role the command text is
  only checked to the extent the guard looks through that wrapper. It refuses an empty command,
  and no skill pre-approves it in `allowed-tools`, so the main session is asked before it runs.
  `verify` is pre-approved in the `team` skill: it runs only a `commands.<name>` from a profile
  the developer confirmed for this checkout, split like a POSIX shell would but not run through
  one (write `["sh", "-c", "…"]` for pipes). Treat both like any other command runner.
- **MCP tools are judged by name only.** For the plugin's subagents the guard blocks MCP
  tools whose name contains a write-style word (`push`, `merge`, `create`, `delete`,
  `write`, `update`, `run`, `execute`, `start`, `stop`, `submit`, `replace`, `batch`, `resolve`
  and more; list in `MCP_WRITE_VERBS`, `hooks/guardlib/rules.py`), and lets browser tools
  (`mcp__claude-in-chrome__*`, Chrome DevTools, Playwright) and context7's two read tools
  through. A tool with a neutral name that changes things anyway still passes, and so does
  anything a browser tool does on a page (submitting a form on a deploy dashboard). Only
  permissions you set in Claude Code, or leaving the server out of the session, close that gap.
- **`git -c` is refused for the read-only roles and QA**, even for display-only keys like
  `git -c color.ui=never log`: a `-c` can also set aliases and pagers that run programs, and
  the guard can't tell them apart. Use `git log --no-color` or set the config in the repo.
  For every role, `-c` or `--config-env` with an alias, remote, hook or other guarded key is
  refused, and so is a git global option the guard doesn't know.
- **Known gaps in the guard** (found in review, not fixed):
  - `protected_paths` is matched against the paths a command names, so an operation on an
    ancestor (`rm -rf .`, moving a parent directory) isn't caught, and the match is
    case-sensitive except on Windows (`LICENSE` doesn't protect `license` on macOS).
  - A shell script created earlier in the command through a symlinked parent directory isn't
    recognised as "created in this run".
  - `cp`/`mv` into a directory (`cp .env somedir/`) isn't resolved to the file it creates, so
    the secret-file check misses it when the destination is only a directory.
  - `gh api` and npm option spellings beyond the common ones (abbreviated or unusual
    forms) can slip past the publish/merge checks.
  - `git submodule sync` isn't checked. Code that `awk -f` or `sed -f` reads from a file isn't
    seen. The sed `w` check can also match text after an `a`, `i` or `c` command, and awk regex
    literals are found by a heuristic.
  - An unknown program given a protected path is blocked even if it only reads it; known
    readers (`cat`, `grep`, …) are exempt.
  - Deploy and release scripts are recognised by name (`npm run deploy:prod`, `make release`),
    so `make release-notes` is blocked too.
- **It judges the filesystem as it is before the command runs.** A script created earlier
  in the same command line (`ln -s /dev/stdin x && bash x`) is blocked when the guard can
  see it being created. A script or link made by an earlier tool call, or by a program the
  command runs, is read as an ordinary file: the guard can't tell what it will do.
- **Agents mapped through the `agents` config aren't guarded.** The guard matches the
  `engineering-team:` agent prefix only. If you map a role to your own agent (for example
  `{"code-reviewer": "my-reviewer"}`), that agent runs without the guard's role limits, deploy
  rules and `protected_paths`. Give it matching tool restrictions and permission settings of
  your own.
- **It only covers the plugin's subagents.** The main session (the Lead) runs under your
  own permission settings. The Lead is told not to push, deploy, or discard work, and the
  skills say so, but no hook enforces it for the main session. A plugin shouldn't change
  how your other sessions behave.
- Needs `sh` and Python 3.12+. One shared finder (`scripts/find-python.sh`) serves
  `scripts/etk.sh`, the hook wrapper, `selftest.sh` and `evals/run.sh`. It tries, in order:
  `$ETK_PYTHON`; `python3`, `python3.13`, `python3.12`, `python` on `PATH`; the system paths
  `/usr/bin`, `/usr/local/bin` and `/opt/homebrew/bin`; then the version folders of pyenv, uv,
  asdf and mise under your home directory; on Windows, last, the `py` launcher and the
  python.org, pyenv-win and uv folders under your profile. Each candidate is run first, so a
  pyenv/asdf shim without its root, a deleted venv, the Microsoft Store stub or an old system
  Python is skipped, and a match under `WindowsApps` (the Store stub) is tried last. The project folder is
  never searched. `etk.sh` remembers the interpreter it found only in the plugin data dir
  (`$CLAUDE_PLUGIN_DATA/etk-python`, which subagents can't write); without that variable (as in
  plain Bash tool calls) it searches every time. A remembered path inside the current directory is
  ignored. The cached path runs next time without probing, so anyone else who can write that file
  chooses the interpreter; one older than 3.12 exits 86 and the search runs again. Without a suitable Python, calls from the plugin's subagents are blocked with
  "engineering-team needs Python 3.12+ for its guard; install it or disable the plugin" plus the
  install options (the guard fails closed); the main session is unaffected. The snapshot step
  fails visibly. Nothing is downloaded or installed for you, and there is no reduced mode without
  Python. conda and custom locations need `ETK_PYTHON` (see [install.md](install.md)).
- Inline-code detection for read-only roles (`node -e`, `python -c` writing files) is a
  pattern match on common write calls, not an interpreter. It catches mistakes, not intent.
  Blocking inline code outright wouldn't close the gap (a script in the temp dir runs the
  same code) and would take away reviewers' quickest way to check behaviour, so the
  boundary that holds is your permission settings or a container.

## Cost and time

From the end-to-end runs on small fixtures (see [validation.md](validation.md)): a small
fix took about 1 minute and $0.35. A medium feature with reviewer and QA took 6–7 minutes
and $1–2. A large three-stream task with two fix cycles took 12 minutes and about $4. Real
codebases cost more because there's more to read. Use `fix`/`build` for work that's worth
it, and plain prompts for trivial edits.

## Platform

- Built and tested on Claude Code 2.1.329, Linux. The unit and structure tests run in CI on
  Linux, macOS and Windows. The end-to-end scenarios have only been run on Linux. WSL behaves
  like Linux.
- On Windows everything runs in Git Bash, the shell Claude Code uses for hooks there. The
  guard reads paths the way Windows does: `\` is a separator, case doesn't matter, short names
  like `GIT~1` are resolved, and `.env.`, `.env::$DATA` and `.ENV` are all `.env`. Case and `\`
  are folded on Linux and macOS too, where that only blocks a little more. It blocks a
  subagent's PowerShell tool and `cmd`, `powershell`, `pwsh`, `wsl` and similar launchers in
  Bash, since it can't read what they run. Creating symlinks on Windows needs Developer Mode
  or an elevated shell, so the symlink tests skip without it.
- Parallel workstreams need git worktrees. Without git, parallel tasks run sequentially.
- Agent teams (experimental) aren't used. Everything runs on regular subagents.
- Headless runs (`claude -p`) work, but browser tools are usually not connected there.

## Scope

- The Lead releases, following your workflow profile and the permission you gave in this
  conversation. Subagents never push, merge or deploy; a worktree developer commits only on
  its own worktree branch, and only when the brief says so. The guard blocks a subagent's push,
  PR merge and deploy, but not a developer's `git commit` or local `git merge`: those limits are
  instructions. Merge and deploy always need your words, and production must be named.
  Bitbucket PRs are link-only (no CLI), and SVN gets commit only. ETK doesn't talk to issue
  trackers.
- The Lead decides the task size. It can be wrong in either direction. Tell it ("treat this
  as large", "no review needed") and it will follow you.
- Project memory (`docs/agent/`) is only as good as what gets written there. Agents are told
  to record facts and keep files short, but you should still read the diff of those files
  like any other change.

## What the guard costs

For an `engineering-team:*` subagent every tool call starts the guard once (`hooks.json`, timeout 10 s,
matcher `*`; it stops itself after 8 s and blocks). The main session and other plugins' agents pay only
for a `sh` start; `hooks/run-guard.sh` reads its input with shell builtins and exits before Python runs.
Commands over 64 KiB are refused without being parsed.

On Windows, process starts dominate. Measured 2026-12-07 on the dev machine (Git Bash, median of 11,
0.8.0 and 0.9.0 side by side in the same session, plugin data dir outside the project): a subagent
call `git status && ls src` took 230 ms with 0.8.0 and 185 ms with 0.9.0; the main session's early
exit took 75 ms and 55 ms. A bare `sh -c true` cost about 46 ms on that machine at the time, so most
of what is left is process starts. A plugin data dir inside the project disables the interpreter
cache by design, and a working directory Git Bash spells without a drive letter (`/tmp/...`) costs
one extra `cygpath` call. `etk.sh run status` took 490 ms with 0.8.0 and 345 ms with 0.9.0.
