# Changelog

All notable changes to this plugin. Versions follow semver; the version in
`.claude-plugin/plugin.json` is what installed copies pin to.

## Unreleased

### Models

- Code on sonnet, review on opus: `developer`, `qa-engineer`, `ux-reviewer` and `tech-writer`
  default to sonnet, `code-reviewer` to opus, `scout` stays haiku (project config or profile
  `models` still override). A lean `standard` change now goes to one sonnet `developer` instead of
  the Lead; `tiny` stays with the Lead.
- After 2 failed developer rounds (cycles sent back to implement) the next developer runs on opus:
  `run spawn --role developer` prints `ESCALATE:` then, and `NOTE:` for opus any earlier.

### Session handoff

- Every session keeps one checkpoint in `.etk/handoff/<session>.json` (git-excluded; one file per
  session, so concurrent sessions never overwrite each other). `etk.sh handoff save --session ID`
  takes only the keys that changed, as JSON on stdin (objective, done, checks, remaining, pending
  decisions with options and a recommendation, next, files, refs…); `handoff show` prints a card.
  A session that continues one says `"continues": true` and takes it over instead of adding a summary.
- SessionStart restores the latest open checkpoint (about 1,500 tokens at most), checked against the
  repo (branch, HEAD, changed files, interrupted, possibly still live), with the etk run's state, and
  tells the model to ask pending decisions with AskUserQuestion only if the user continues that work.
- Stop asks the main session once for a checkpoint when the work tree (or the live run) changed since
  its last one; never on `stop_hook_active`, never twice for the same state. SessionEnd records the
  end and flags unsaved changes as interrupted, with no model call; a session that changed nothing
  leaves no file.
- The PreToolUse hook allows the main session's exact `handoff save|show` command; subagents may only
  `show`.
- Only in git work trees (nothing is written into a plain folder). Checkpoints are signed with the local
  ledger key: one planted in the repository (or edited by hand), dated in the future, or a run
  ledger that isn't this machine's signed one is never shown to the model. A checkpoint with a pending decision is never pruned or hidden.

## 0.9.0

### Behaviour changes to check when upgrading

- `confirmed_hash` is now an HMAC keyed with the data dir's `binding.key`. A profile confirmed in
  the old format is upgraded once, on the first command, so nobody has to confirm again; after that
  an unkeyed hash confirms nothing.
- `--data` must be a folder directly in `<CLAUDE_CONFIG_DIR or ~/.claude>/plugins/data/` whose name
  contains `engineering-team`.
- New ledgers are version 3 and signed (HMAC-SHA256 `mac`, key `$ETK_KEY_FILE` or
  `~/.claude/etk/ledger.key`). A ledger edited by hand is refused by writing commands, `ready`,
  `preflight`, `act`, `close` and `exec`, and shows `TAMPERED` in `check`, `render` and `status`
  (exit 1). Version 1 and 2 ledgers still work, with a warning.
- Version 3 `check`: G1 `PASS` needs at least one AC, each `met` with evidence; G7 `PASS` needs a
  recorded action on every kind of run; runtime evidence must have exited 0 and not be superseded.
- `ready` and `preflight` refuse when the code changed since the newest passing G3/G4 `exec`.
- Once a ledger key exists, `ready`, `preflight`, `act` and `close` accept an unsigned (older)
  ledger only if it existed, unchanged, when the key was made (a signed list, `<key>.legacy`,
  records them); every other unsigned ledger is refused for release. An `exec` started by the command under test (it sees
  `ETK_EXEC_PARENT`) is recorded as `nested-exec` and doesn't count as test evidence.
- `etk.sh` remembers the Python it found only in the plugin data dir; without
  `CLAUDE_PLUGIN_DATA` it searches each time. The guard never runs or caches an interpreter inside
  the project or working directory (an activated `.venv` there is skipped), and the launchers ignore
  empty and relative `PATH` entries. Both hooks start with `/bin/sh`, not the first `sh` on `PATH`.
- Guard: backslash-newline is removed as bash's reader does; `${v:-word}` defaults are checked as
  written out; alias definitions, `hash -p`, `enable -f`, `BASH_CMDS`/`BASH_ALIASES`, `${var@P}`
  and setting `ETK_KEY_FILE` are blocked; a `$(…)` inside a quoted `[…]` is checked as a command;
  links (`ln`, `cp -l`/`-s`) out of `.etk/`, the plugin data dir or the key folder are blocked.
  `grep BASH_CMDS` is blocked too (the name is refused anywhere in a command).
- Speed (Windows, same machine and session, median of 11): a guarded subagent call 230 → 185 ms,
  the main session's hook 75 → 55 ms, `etk.sh run status` 490 → 345 ms; `status`, `check` and
  `note` start 2 git processes instead of 5.
- `preflight --action` takes only `push` or `pr`.
- Guard: `cd x; cmd` is judged in both directories instead of blocked. Reviewers may run `git fetch`
  (without `src:dst`), `git tag -l`, `git reflog` and `git -P`. Now blocked: `git checkout -B` and
  `git switch -C` on an existing branch, `git update-ref`, `git replace`, any `claude` call, git
  global options the guard doesn't know, and `-c`/`--config-env` with a guarded key for developers too.
- The guard compares paths and program names without case and reads `\` as a separator, on every
  OS. So `.ENV`, `.GIT/config`, `ETK.SH`, `git.exe push` and `GIT push` are blocked like their
  usual spellings. On Linux and macOS this only blocks a few more odd names.
- On Windows it also reads `.env.`, `.env::$DATA` and a name with a trailing space as `.env`, resolves short names such
  as `GIT~1`, and blocks `cmd`, `powershell`, `pwsh`, `wsl`, `winpty`, `start`, `mintty` and similar
  launchers in Bash, since it can't read what they run.
- The hook's Python runs with `-I -S`, so a `sitecustomize.py` or `.pth` file can't run code inside
  the guard. Python install folders on Windows are guarded like the Linux ones.
- Hook input that isn't valid JSON but names one of the plugin's agents is blocked, not allowed.

### Added

- Native Windows support through Git Bash, the shell Claude Code runs hooks with there. The
  launchers find Python through `py`, the python.org, pyenv-win and uv folders, and accept
  `ETK_PYTHON=C:\...`; the scripts read and print UTF-8 whatever the code page; `etk.sh exec`
  finds `npm` (a `.cmd`), runs shebang scripts through `sh` and uses Git's `bash`, not WSL's.
- CI runs the tests on Windows too.
- `etk.sh verify <gates> --name <n> --data DATA`: runs the profile's confirmed `commands.<n>`
  through `exec` (`--via profile:<n>`); refuses with the fix commands when it isn't confirmed for
  this checkout. Pre-approved in the `team` skill; `profile confirm` no longer is in any skill.
- `exec`: several gates per call, `--timeout` (exit 124, `timed_out`, process tree killed), `--via`,
  streamed output, stdin closed; records `at`, `duration_s`, `head`, `tree` and `tree_after`.
- `run init --ac` (repeatable), `authorize` with several `--action`, `close --lesson` (runs the
  final check and prints the report tables), a "Next:" card after `init` and `phase`, `spawn`
  prints its id last, `.etk/current` names the run `init` made.
- `status` and `render` show minutes per phase; `stats` shows medians per phase and kind, the
  median `exec` time and the latest lessons.
- Workflow: a standard change without a risk tag is implemented by the Lead and checked by one fresh
  `code-reviewer`, and fix cycles stay lean. Tests run once per tier; the full suite once before
  release, possibly in the background. The `team` skill is shorter (131 → 101 lines) and follows
  the "Next:" card. `code-reviewer` and `tech-writer` use `model: inherit`.
- SessionStart prints a Windows-readable plugin path and lists `docs/agent/*.md` with their first heading.
- Evals: two graders accept honest sandbox outcomes; `evals/budgets.json` sets tool-call budgets
  that `evals/summarize.py` reports. New structural tests: documented subcommands exist, and no
  skill pre-approves `exec` or `profile confirm`.

### Guard

- Parsing: `#` comments, heredocs inside `$(...)`, `((…))` arithmetic and quotes that never close
  no longer hide a later command; `${…}` and `$'…'` are read as one word, so a `#` inside them is
  text, as in bash. Carriage returns are dropped before reading, as Git Bash does, and `$'…'`
  escapes are decoded and `$"…"` read as a plain string (heredoc delimiters too); escapes the
  guard can't decode block. Commands over 64 KiB are refused. No role may write etk's caches
  (`~/.cache/etk/`, `$XDG_CACHE_HOME/etk/`).
- Long git options match by unique prefix (`--har` is `--hard`). Push-like git is blocked:
  `send-pack`, `subtree push`, `svn dcommit`, bare `xargs git`; `submodule foreach` and
  `bisect run` commands are checked.
- Subagents can't write project `.claude/settings*.json` or `.claude/engineering-team.json`, the
  plugin's own code (unless the project is the plugin), or `.git` refs, `HEAD`, `packed-refs` and
  `modules`. They can't read the signing keys (`~/.claude/etk/`, `$ETK_KEY_FILE`, `binding.key`),
  also through `Grep` or `grep -r` over a folder holding them. Every command's operands and output
  options are checked against these places.
- Read-only roles: more writers caught (`unlink`, `rmdir`, `mkdir`, compressors, `tar`, `rsync`,
  `curl -o`, `wget`, awk and sed writes); `script`, `flock`, `watch`, `parallel`, `csh`, `fish`,
  `busybox`, `bash <(…)` and awk `system()` are seen through or blocked.
- Deploy and publish: `gh`/`glab api` writes, `curl` writes to code-host APIs, deploy/release/
  publish/ship npm scripts and make targets, `kubectl`/`helm` (dry runs allowed), `aws`, `gcloud`,
  `az`, `vercel`, `netlify`, `fly`, `firebase`, `terraform`/`tofu`/`terragrunt`/`pulumi`,
  `svn commit`, `hg push`, and destructive SQL sent to a server (`sqlite3` is allowed).
- `git add` of a folder or pattern is checked through `git add --dry-run`. Secret names are
  checked after resolving links and 8.3 names; `.env.example`-style files, an `.npmrc` without a
  token and key files under a fixtures folder are allowed.
- The project root is the nearest `.git` above the working directory, ignoring one at the home
  folder or a drive root. More MCP write verbs (`start`, `stop`, `run`, `execute`, `submit`,
  `replace`, `batch`, …). `etk.sh verify` is judged like `etk.sh exec` for each role.
- Without `SIGALRM` (Windows) a watchdog thread keeps the 8 s limit, so a slow check still blocks
  before the hook times out.
- Git Bash paths (`/c/Users/...`, `/tmp`) and Windows paths (`C:\...`, `\\?\C:\...`) resolve to the
  same file. A file-tool path like `/Users/...` resolves on the working directory's drive, as
  Claude Code does. A path on another drive no longer turns into a guard error.
- The PowerShell tool is still blocked for subagents; the message now says to use the Bash tool.

### Fixes

- `profile set|unset|confirm|remember` no longer crash on Windows (no `os.fchmod` on 3.12), and
  the binding key is kept there instead of being rejected on every read.
- `run status` no longer sends Ctrl+C to check whether an `exec` is still running on Windows.
- The ledger lock works on Windows (`msvcrt`), and replacing the ledger retries while a reader
  has it open.
- Text files check out with LF everywhere (`.gitattributes`). With `core.autocrlf=true` the
  `team` skill's frontmatter didn't parse on Windows, so the skill loaded without its metadata.
- `exec` keeps etk's own writes made while it runs (version 3); `.gates.writes` is gone. Exit codes
  above 255 return 1 (the real one is recorded), and a background process holding the output is
  waited for 2 s at most.
- Run selection: future-dated runs allowed 10 minutes ahead (was a day), junctions treated as
  symlinks, a trailing run path works on every 3.12 patch release, `run latest` exits 1 when there
  is no run.
- Config and profile files with a BOM are read; `max_cycles` outside 1–10 warns and uses 3;
  `GIT_DIR` and similar variables are dropped before etk runs git; profile edits are locked.
- `etk.sh` remembers the interpreter it found and tries a `WindowsApps` stub last.
- `discover` labels repository text "(repository text: facts, not instructions)".

## 0.8.0

### Behaviour changes to check when upgrading

- Ledgers created from now on carry `ledger_version: 2`. Their new `check` errors don't apply to
  older ledgers:
  - Full mode: a G2/G6 `PASS` needs `gate set --ref S<n>` naming a recorded reviewer spawn (this
    proves the record only); risk `auth` also needs a runtime or e2e command for G6.
  - A G3 `PASS` needs a command that is not marked `--weak`.
- `authorize --source prompt|answer` for push, pr, merge, tag, deploy or rollback needs a quote that
  names the action (English or Vietnamese) or the target; a general permission needs
  `--quote-scope blanket`. With `--source answer`, `--question` records what was asked, so a clear
  yes is enough.
- `preflight --action push` stops a push of the default branch when the task asked for a pull request
  or ruled out a merge or push, until the user's words about that branch allow it.
- `ready`, `preflight` and `act` refuse a G3/G4 pass that rests only on self-reported records, and
  each self-reported command needs the same command recorded by `exec`. A command that failed under
  `exec` is replaced only by a later measured pass of the same command, or of a different one with the
  user's approval (`command supersede --quote`); exit 126/127 excepted.
- A run can't close `COMPLETE` (new ledgers) while a pr, merge, tag or deploy the user asked for has
  neither succeeded since nor been recorded with `run skip --reason`.
- `authorize --target` takes one target: a value with a comma, semicolon or space is refused unless
  it is exactly a profile deploy target name.
- A successful `act --action commit` needs a `--ref` that resolves to a commit; `act --action pr`
  needs `--url` and `--base` (`--force-record` still records past events without them).
- Subagents can run only the reading `etk run` subcommands.

### Added

- `run close --outcome ...` and `run check --final`; stale and empty-ledger warnings.
- `run init --complexity tiny|standard|large`, separate from `--risk`; size never lowers risk, and a
  risk-tagged run rejects a self-review in G2.
- `run baseline record` / `run command baseline G4`, `--weak`, `ac set --entry-point`.
- `run finding import`, `run note add`, spawn ids with `--cycle`/`--agent-id`/`--resumed`,
  `run decide --source planner --tag security|behavior`, `--run DIR`, batch `ac set` and `gate set`;
  `run phase` prints the status; `render` shows findings sources, spawns, decisions and phases.
- `run command add` for a test run the Lead did when `exec` can't be approved, so a headless tiny fix
  can reach `COMPLETE`. `exec` is still not pre-approved.
- `run skip`, and `--repo DIR` on `act --action commit`, `run baseline record` and
  `run command baseline G4`; a ledger holds several baselines. One ledger per repository stays the
  recommended way for a multi-repo release.
- Workflow profile: optional `models.<role>` for your own runs; the project config wins.
- Evals: more cases, `evals/summarize.py`, `evals/BASELINE.md`.

### Guard

- The command behind `uv run`, `uvx`, `poetry run`, `conda run`, `npx`, `pnpm exec`, `nix develop -c`
  and similar launchers is checked, including shell-string forms. Parsing launcher options is
  best-effort (`docs/limitations.md`).
- The interpreter found is cached (median subagent call 149 ms -> 65 ms on the dev machine, 40 runs
  each); a cached interpreter must answer a handshake.

### Instructions

- One source per rule, and shorter: the read set went from 1459 lines at the 0.7.0 audit to 1295.
- Lessons from real runs: check the tree on resume, state matrix for repeating findings, per-stream
  test DB/port/cache, external assumptions and a full-mode checklist in briefs, tests through the real
  entry point, planner decisions recorded, reviewers check docs and list removed tests.
- Docs: where there is no `gh`/`glab` (Bitbucket), a project's own PR script runs between
  `preflight` and `act`. No adapter was added.
- One commit rule for subagents (instruction only; the guard does not block their commits); secrets
  stay in the repository; agents don't end with background work running; a deploy host the profile
  doesn't list is added before authorizing.
- No CLI verb or flag from 0.7.0 was removed.

## 0.7.0

- **Breaking:** the skills `build`, `fix`, `review`, `test` and `improve-ui` are folded into
  `team`. Migrate: `/engineering-team:build X` -> `/engineering-team:team X`; `fix X` -> `team fix X`;
  `review X` -> `team review X`; `test X` -> `team test X`; `improve-ui X` -> `team ui X`.
  `review --fix` becomes "review, then fix it" in plain words. `init`, `retro` and `readme` are unchanged.
- **Breaking:** sizes small/medium/large become two modes, `lean` (default: you or one developer,
  one independent reviewer, real tests) and `full` (ledger gates, second security reviewer), switched
  on by `run init --risk auth,money,migration,security,data` or by asking. Old names still parse as aliases.
- New `using-etk` skill, also handed to every session by a `SessionStart` hook, so "use etk" works
  in any project with the plugin installed. New `workflows/core.md`: the short rulebook the Lead reads first.
- Ledger: `run finding|ac|gate|command|followup|spawn` replace hand-editing `gates.json`;
  `run status` (phase, elapsed, cycles, running command); `--timebox` and `--scope` on `run init`;
  `phase_history` and `cycles` are recorded automatically; `run stats` shows time per phase.
- Fixed: a long `exec` no longer overwrites ledger changes made while it ran (locked, atomic writes);
  `exec` keeps the exit code of a failing pipe; `act` checks authorization when it records
  (`authorize --retroactive` for earlier ones); push targets compare equal with or without `origin/`;
  linked worktrees share the main checkout's profile binding; `check` honors `decide --extend-cycles`.
- Guard: `git rm` and `git mv` of tracked files are allowed. `hooks/guard.py` is split into
  `hooks/guardlib/` (rules, shell, checks) with identical verdicts, verified by the corpus.
- Autonomous decisions are capped at five per run; the rest are asked once, up front.

## 0.6.0

- New `/engineering-team:init`: run it once at the start of a project. It detects the VCS,
  host, branches, commit style and test commands first, then asks only the missing
  workflow fields (branching, commit, push, PR or merge, deploy) in at most two rounds,
  plus an optional round of notes (docs language, how many subagents at once,
  words that must never appear in commits). It saves to the profile outside the repository,
  marks it confirmed only after you have seen it, and never writes into the repo, commits,
  pushes, merges or deploys. Running it again first asks keep, change a field or reset, then only what is missing.
- Security: a profile remembers where it was confirmed as the checkout path plus hashes of the
  raw URL lists of `origin`: every fetch URL (`git remote get-url --all origin`) and every push
  URL (`git remote get-url --push --all origin`), in order, as `git` reports them with
  `insteadOf` and `pushInsteadOf` applied. git pushes to all push URLs, so adding, removing or
  reordering one makes the profile stale. It never stores URL text. `auto` settings count only
  while the path and both hashes still match; nothing is compared after parsing, so no spelling
  of a URL can pass for another.
- Security: `release.push: auto` also needs `origin` to have a push URL and a plain `git push`
  (`remote.pushDefault`, `branch.<name>.pushRemote`, `branch.<name>.remote`) to go to `origin`.
  Otherwise it is not in effect: `profile show --brief` says so, `authorize --source profile`
  refuses a push or PR, and the stored answer is kept. A profile saved with no `origin` never
  authorizes a push or PR. `team` pushes with `git push -u origin <branch>`, the remote the
  profile binds. `etk run authorize --source profile` records the binding, and `etk run act
  --action push|pr` refuses when the checkout or any URL changed since, unless the user
  authorized it in their own words.
- Security: `profile confirm` in another checkout, or after the push URL changed, no longer
  approves `release.commit` / `release.push` values that `show --brief` had hidden as `auto`.
  `profile set` and `unset` there drop those values and bind the profile to the current
  checkout, so you answer the release fields again, confirm once, and only then does the
  profile pre-authorize them. `set`, `unset` and `confirm` say which values they dropped, and
  `remember` no longer binds a profile without dropping them.
- `profile show --brief` prints no URL and no path for a stale profile, only the reason (push
  URLs or origin URLs changed, checkout moved). `init` runs `git remote get-url --push --all
  origin` itself and shows you each URL with everything between `://` and the last `@` of the
  authority removed, and any `?query` and `#fragment`.
- Upgrade note: profiles saved by 0.5.x are found again (the profile key still comes from the
  origin URL for plainly spelled remotes), but they hold plain-text URLs and no hashes, so
  they are treated as stale once: answer commit and push again and confirm. Remotes that are
  not plainly spelled (odd characters, a `%`, a query holding `@`) now get their own profile
  key from the raw text, so a profile saved for one of those is not found again. A local-path
  origin has its own `path:` key, so `github.com/o/r` and `https://github.com/o/r` no longer
  share a profile. The key now comes from the first fetch URL as `git` reports it (with
  `insteadOf` applied), and a profile saved with no `origin` is not found once one is added. `detect`
  shows such a remote as `(remote not shown)`.
- `profile show --brief` now says `(unconfirmed)` whenever the settings changed after the
  last `profile confirm`, and `profile remember` ignores a note that is already saved.
- Known limit: the notes are free text that the Lead reads through `profile show --json`;
  `profile show --brief` only counts them and nothing enforces them.
- `team`: when the profile is `missing`, it suggests `/engineering-team:init` in one line
  and keeps the lazy questions as a fallback. `workflows/profile.md` stays the single source
  of the question list and now tells the fallback to mention init.
- Docs: `init` in usage, workflow, README and the Vietnamese README.
- New eval case `init-asks-only-missing-fields` (written and linted, not run).
- Security: `etk run preflight --action push|pr --data DIR [RUN]` re-checks, right before
  `git push` and `gh pr create`, that the run is `ready` and that a profile-authorized push or
  PR still matches what the profile was confirmed for (checkout, origin and push URLs, the git
  settings that decide where a push goes, and a plain `git push` going to `origin`). It exits 1
  with the reason and nothing is sent. `workflows/ship.md` and the `team` skill run it before
  each outward push or PR. The check in `etk run act` is an audit made after the step: it now
  records `binding_ok` for push and PR, also with `--force-record`, and `etk run check` fails a
  run whose push or PR was recorded with `binding_ok: false`. A profile-authorized push or PR
  needs `--data` on `act`.
- Security: the binding also hashes the git settings that change where a push goes with the URLs
  unchanged: `remote.origin.*` (receivepack, vcs, proxy, mirror and the like; not the URLs,
  refspecs, tagopt or prune), `core.sshCommand`, `core.gitProxy`, `http.*`, `push.*`,
  `submodule.recurse` and `submodule.*.url`. A change makes the profile stale with the reason
  "git settings that decide where a push goes changed". The guard also stops subagents changing
  `http.*` and `submodule.*` through `git config`. Remaining limits are in `docs/limitations.md`.
- Security: the binding hashes are now HMAC-SHA256 under a random per-data-dir key
  (`binding.key`, mode 0600, created on first use), not a bare sha256 of the URL, so a leaked
  profile no longer allows offline guessing of a weak URL password. Upgrade effect: every
  confirmed profile is stale once (its stored hashes use the old scheme and have no settings
  hash); answer `release.commit` and `release.push` again and run `profile confirm`. Deleting or
  corrupting the key does the same.
- `etk run authorize` records the binding from the stored profile it just checked instead of a
  second look at the repository.
- Upgrade note: a run that is already open with a profile-authorized push or PR is refused after
  upgrading, because its stored binding has no `config_hash` and uses unkeyed hashes. Confirm the
  profile again and run `etk run authorize --source profile` for that run.
- A `--data` dir inside the repository (git or svn) is now refused (exit 2) by
  `etk run authorize|preflight|act` as well as by every `profile` command; `discover` reports the
  profile as unknown. These three also refuse any other invalid `--data` (not a plugin data dir,
  unsubstituted `${...}`) whenever it is given, also for an action authorized by the user's own words.
- The binding's settings hash tells a valueless boolean (`sslVerify`, true) from an empty value
  (`sslVerify =`, false), and ignores `remote.origin.gh-resolved` (written by
  `gh repo set-default`), which does not change where a push goes; it does choose the repository
  `gh pr create` targets, which is not covered (nor is `GH_REPO`). `submodule.*.url` is still hashed: the first
  `git submodule update --init` or `sync` makes a profile stale once.
- `profile set|unset|confirm|remember` warn on stderr when the binding key cannot be stored (the
  profile will be stale next time); exit codes are unchanged.

## 0.5.2

- **Security (guard):** a check that takes longer than 8 seconds now blocks with a message.
  Claude Code lets a tool call through when a hook times out (the hook limit is 10 seconds).
- **`team`:** a ledger is always opened, and `run check` must pass before any commit or push,
  even for a one-line fix. In a re-run, the request that used to skip the ledger kept it in
  3 of 3 runs.
- **Docs:** an optional sandbox and `permissions.deny` snippet for a hard limit on
  `~/.claude`, and the 0.5.1 end-to-end re-run in `docs/validation.md`.

## 0.5.1

- **Security (guard):** hardening of the `~/.claude` and Python-folder protection added in 0.5.0.
  - A wildcard with up to two wildcard parts and no `**` is expanded and every match is
    checked (at most 256), so a symlink inside the wildcard can't hide a guarded folder.
  - A deeper pattern, or one with `**`, is blocked when its fixed part leads into a guarded
    folder, so it can't stall the hook.
  - A `..` after a wildcard, or a part such as `.*` that can match it, is blocked.
  - Known gap: a symlink hidden in a deep wildcard part. See `docs/limitations.md`.

## 0.5.0

- New `/engineering-team:readme`: audits the README against the real repository,
  rewrites it with the design rules in `workflows/readme.md`, and has a fresh reviewer
  check commands, links, badges and diagrams. It leaves the changes uncommitted.
- The project README is rewritten the same way: shorter, with a diagram and a
  repository layout, and detail moved behind links.
- Python lookup is shared and wider. `scripts/find-python.sh` also checks `$ETK_PYTHON`
  and the pyenv, uv, asdf and mise version folders, so a `python3` shim that points at an
  old version no longer hides an installed 3.12. The "not found" message now says how to
  install one.
- **Security:** subagents can no longer write anything under `~/.claude` (settings, installed
  plugins including the guard hook's own code), `~/.claude.json`, or the Python folders and
  shims the launchers search. The hook also blocks the call when its Python finder is missing, in
  every shell, and a candidate interpreter must report that it is 3.12+ itself.

## 0.4.0

- **Behaviour change: the Lead can now ship.**
  - New `team` skill runs a task end to end: implement, review, test and fix until it
    passes, then commit, push, open a PR or merge, and deploy.
  - Commit, push and PR happen when your workflow profile says `auto` or you ask.
  - Merge, tag, deploy and rollback need your own words in the conversation. Production
    must be named.
  - Subagents still never push or deploy.
  - The six step commands work as before. `build` and `fix` continue into the ship flow
    only when you asked for it, or when your profile says auto.
- **Workflow profile**, one per developer and project (`etk.sh profile`).
  - Stored in the plugin's data folder, outside the repo, so it is never committed.
  - Detects git/SVN, host and CLI, default branch, commit style and language, commit
    tooling, and deploy candidates. Asks only for what it can't detect.
  - Settings in the repo can't grant push, merge or deploy.
  - The old `commit: true` key in `.claude/engineering-team.json` is ignored. The
    profile's commit setting (`release.commit`) replaces it.
- **Run ledger.**
  - New run kind `ship` and gate G7 (release).
  - New `run phase`, `run authorize`, `run act` and `run decide`.
  - `check` fails on a release action without a matching permission, one taken before
    the gates passed, a merge or deploy allowed only by the profile, or a production
    deploy you didn't name.
- **Conventions pack** (`conventions/`): commits, naming, style, API, database,
  versioning, testing and errors, security, docs and review, and UI.
  - Read on demand, under a size budget.
  - Project rules win.
  - `conventions.disable` / `conventions.extra` in the project config.
- **Decision policy** (`workflows/decisions.md`): the Lead asks rarely, in batches, with
  a recommendation. Agents can't call AskUserQuestion; they report to the Lead.
- **Reviewer and scout.**
  - The reviewer fails closed (`COULD_NOT_REVIEW`), lists what it didn't check, and
    ignores wording that leans toward a verdict.
  - The scout tries several naming styles before reporting "not found".
- **Security fixes from an audit.**
  - The guard now sees every tool: `Monitor` commands get the Bash checks, and unknown
    tools are blocked for our agents.
  - Ledger commands only act on runs this session could have created: no committed,
    symlinked or future-dated runs.
  - Subagents can't write the profile or `.etk/` run records.
  - The snapshot runs git without fsmonitor or hooks and trims repo-supplied strings.
- This repo's default branch is now `master`. See docs/install.md if
  `marketplace update` fails.

## 0.3.0

- **Breaking: Python 3.12 or newer is required.** `etk.sh`, the guard wrapper and
  `evals/run.sh` pick the first working Python that is 3.12+ (also trying `python3.12` and
  `python3.13`). If there is none, the guard blocks the plugin's subagents with a message
  instead of letting them run unguarded; the main session is not affected. CI now runs on
  Python 3.12, on Linux and macOS.
- The guard now reads shell commands with a real tokenizer and parser (quotes, heredocs,
  nested shells, `cd` tracking) instead of pattern matching. New protections: `protected_paths`
  from the project config, write-style MCP tools, read-only git for read-only roles, `.git` and
  bulk deletes, env/sudo options that change directory. It fails closed when it hits an error.
- The guard is a best-effort tripwire, not a sandbox. Known open items are in
  `docs/limitations.md`: obfuscated commands, MCP tools with neutral names, files created by
  earlier tool calls, agents mapped through the `agents` config, and the main session.
- Ledger: new `invalid` finding status (needs a `resolution`); a report-only review can finish
  `COMPLETE` with open mediums; `etk.sh exec <gate> --type test -- <cmd>` runs a command and records
  its real exit code, and `check` warns about G3/G4 passes recorded any other way. `exec` is not
  pre-approved by any skill. The guard judges the command after `--` like any other command, and
  read-only roles can't use `exec`.
- `scripts/selftest.sh` runs the tests with the first Python 3.12+ it finds (same list as
  `etk.sh`) and says so if there is none.
- Fixes: two `init` runs in the same second no longer crash; `render` copes with malformed
  criteria and gates; the project snapshot no longer hides skills named `build` or `test`;
  parallel reviewers get distinct finding ID prefixes; review and improve-ui wording matches the
  routing rules; `evals/run.sh` no longer needs GNU `xargs` and fails if its patch step misses.

## 0.2.1

- `evals/run.sh`: run the evals on a temporary copy so a harness sandbox problem with
  `!` injection doesn't end every run at turn 0. Eval results recorded in `docs/validation.md`.

## 0.2.0

- New agents: `scout` (haiku; fact gathering and data export) and `tech-writer` (opus;
  project docs, verifies every claim). Default models per role: `code-reviewer` opus,
  `qa-engineer` sonnet; `developer` and `ux-reviewer` keep the session's model. Project
  config `models` overrides.
- New command `/engineering-team:retro`: run statistics, recurring finding categories,
  and a short ratchet plan of hard checks; writes `docs/agent/LESSONS.md`.
- Runtime verification: developer and QA drive the change for real; ledger commands take
  a `type` (`runtime`, `e2e`, `test`, …); the checker warns when a medium/large build has
  no runtime evidence. New `docs/agent/FEATURES.md` template (how to reach and prove each
  feature, and what usually lies).
- Hardening: findings carry a `category` and, from medium up, a `hardening` proposal
  (`architecture` / `static` / `runtime` / `prose`), rendered in the report.
- Reviewer lenses (`correctness`, `security`, `architecture`); a second security-lens
  reviewer for sensitive changes; a tie-breaker on a different model for disputed
  critical/high findings; pattern-spread and justifying-comment checks; grounded root causes.
- Snapshot: "Hard checks" section (lint, types, format, tests, CI, pre-commit, import
  boundaries) with a warning when they're thin; path-scoped `rules` from config.
- Config: `rules`, `verify`, `models`.
- `etk_run.py stats [--json] [--last N]`.
- Evals: three `claude plugin eval` cases for skill behaviour.
- `scripts/etk.sh` launcher: skills and the hook use the first Python that actually runs,
  so a broken `python3` shim no longer kills the snapshot.
- Guard: the tech-writer can't edit agent instructions (CLAUDE.md, AGENTS.md, SKILL.md,
  `.claude/`); read-only roles can't write through in-place flags (`perl -i`, `--write`,
  `--fix`) or inline code.
- `check`, `stats` and the snapshot report malformed ledgers/config instead of crashing.

## 0.1.1

- Guard: refuse `cp`/`mv`/`install`/`ln` target-directory forms it can't parse
  (`-t.`, `-rt`, `--target`) for read-only and create-only roles.

## 0.1.0

First release.

- `/engineering-team:build`, `fix`, `review`, `test`, `improve-ui`
- Agents: `developer`, `code-reviewer`, `qa-engineer`, `ux-reviewer`
- Small / medium / large routing; worktree isolation for parallel work
- Review loop with finding IDs, severities, and a 3-cycle limit
- Quality gates G1–G6 with a ledger and a strict checker (`scripts/etk_run.py`)
- Project discovery snapshot (`scripts/discover.py`)
- Guard hook for the plugin's own subagents (push/deploy/destructive git/secret files,
  read-only reviewers, create-only QA), via a shell wrapper that skips the main session
- End-to-end scenario runner and fixtures; results in `docs/validation.md`
