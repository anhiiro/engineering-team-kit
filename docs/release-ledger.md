# Ledger reference (release steps and records)

Commands, ledger fields and the rules `check`, `ready`, `preflight` and `act` enforce. The Lead's
procedure is in `workflows/ship.md`; the gate semantics are in `quality/gates.md`.

## Ledger files and gate fields

The ledger is `.etk/runs/<id>/gates.json`; `scripts/etk_run.py check` refuses an inconsistent one.
Without a path, commands use the run `init` last named in `.etk/current`, else the newest run this
session could have made: never a symlink or junction, a run name dated more than 10 minutes ahead,
or a ledger git tracks. If `.etk` or `.etk/runs` is a symlink, or git tracks anything under
`.etk/`, `init` and the no-path commands refuse (exit 2); with no run at all they exit 1. An
explicit path must be `.etk/runs/<id>` or `.etk/runs/<id>/gates.json` of this repository.

Each acceptance criterion is an object:
`{"id": "AC-1", "text": "…", "status": "open | partial | met | unmet", "evidence": "test `…`"}`.
`check` refuses `COMPLETE` unless every one is `met`. `init --ac "…"` (repeatable) adds them up front.

`check` warns about G3/G4 `PASS` commands that were not recorded by `exec` (a warning, so older
ledgers still validate). `exec` is deliberately not in any skill's `allowed-tools`: it runs
arbitrary commands, so pre-approving it would skip the permission prompt. Ledgers from before G7
may lack that gate.

### Signed ledgers (version 3)

`init` writes `"ledger_version": 3`. Every etk write adds `mac`, an HMAC-SHA256 over the ledger's
canonical JSON (sorted keys, no `mac`). The key is `$ETK_KEY_FILE` or `~/.claude/etk/ledger.key`:
32 random bytes, mode 0600, made by the first `init`, refused if it lies inside the repository.
`<key>.runs` beside it lists the runs created signed, so a copy rewritten as version 2 is caught.

- Writing commands, and `ready`, `preflight`, `act`, `close` and `exec`, refuse (exit 2) a ledger
  whose `mac` is missing or wrong. `check`, `render` and `status` print `TAMPERED` and exit 1.
  `stats` leaves such runs out.
- Version 1 and 2 ledgers still work for `check`, `render` and `status`, with a warning that they are
  unsigned. For a release step (`ready`, `preflight`, `act`, `close`) an unsigned ledger is accepted
  only if it existed, unchanged, when the key was made: `<key>.legacy`, signed with the key, lists
  those runs by path and content digest. A key made before that list existed has none, so every
  unsigned run is refused for release; start a new run.
- An `exec` started by the command under test (it inherits `ETK_EXEC_PARENT`) is recorded as
  `nested-exec` and is not test evidence.
- What this does and doesn't prove: [limitations.md](limitations.md#verification).

### Recording test runs

```sh
etk.sh exec G3 G4 --type test [--timeout 30m] [--via TEXT] [--run DIR] -- npm test
etk.sh verify G3 G4 --name test --data "${CLAUDE_PLUGIN_DATA}" [--type T] [--timeout D] [--run DIR]
```

- `exec` streams the output, closes stdin, and records `cmd`, `type`, `exit_code`, `last_line`,
  `at`, `duration_s`, `head`, `tree` (a fingerprint of the work tree, taken through a temporary
  index: untracked files count, ignored files and `.etk/` don't, clean filters apply) and
  `tree_after` when the command changed it. One run can be recorded in several gates.
- `--timeout` kills the command and its children, records exit 124 and `timed_out`; on POSIX the
  command then runs in its own session, so Ctrl+C doesn't reach it. An exit code above 255 is
  returned as 1 (the real one is recorded). A background process still holding the output is
  waited for 2 seconds at most.
- `verify` runs the profile's `commands.<name>` through `exec` with `--via profile:<name>`, only
  when the profile is confirmed and bound to this checkout; otherwise it prints the commands that
  fix it. A string is split like a POSIX shell would, not run through one (use
  `["sh", "-c", "…"]` for pipes). Only `etk.sh verify` runs it, not `etk.sh profile … verify`.
- `ready` and `preflight` refuse with "code changed since the tests ran" when the work tree
  matches neither `tree` nor `tree_after` of the newest passing, not superseded G3/G4 `exec`
  record. Records without `tree` (older ones, `command add`) aren't compared.

A G4 command entry with failures proven pre-existing, when no baseline is recorded:

```json
{"cmd": "npm test", "exit_code": 1,
 "pre_existing_failures": ["formats refunds (negative cents)"],
 "baseline_evidence": "same test fails on base commit abc123 in a temp worktree: exit 1, 1 failure"}
```

## What `COMPLETE` also requires of releases and decisions

No release action exited non-zero without a later successful retry (same action, target and
repository), and no L4 decision is `pending`. `check` also rejects an L4 decision that is `autonomous`, or
`approved` without the user's words in `answer_quote`.

In a version 2 or later ledger, each `pr`, `merge`, `tag` or `deploy` authorization from the user's words
(`prompt` or `answer`) also needs a successful (exit 0) action, or a skip record:

```sh
etk.sh run skip --action deploy --target staging --reason "the staging host is down today"
```

- With a target, the action or the skip must name that target; several targets each need their own.
  Without one, any successful action of that kind counts, and only a skip without `--target` does.
  Authorizations repeating a step are met together by a step taken after them: one granted after the
  last success is still owed (do it, or skip it with the reason).
- A condition ("deploy if tests pass") is not judged: if the step wasn't taken, skip it and say why.
- A `profile` authorization obliges nothing: `auto` is standing permission, not a request. Nor do
  `commit`, `push` and `rollback` authorizations.
- A report-only run (`review`, `test`) can't release, so there a skip is the only way.
- A skip covers authorizations granted up to then, never a later one. It grants nothing and doesn't
  settle a failed action. `run skip` refuses when no such step is outstanding.

## Release steps

`ready` (and so `preflight` and `act`) also refuses a G3 or G4 `PASS` resting on commands
added with `run command add`: a release needs each of those commands recorded by `exec` too.
A command that failed under `exec` is superseded by a later `exec` pass of the same command; a
different command needs `--quote` with the user's approval, unless the first never started
(exit 126 or 127).

```sh
etk.sh run phase release                         # intake|implement|review|test|release|deploy|report|done
etk.sh run ready                                 # exit 0 only when a release step may run now
etk.sh run authorize --action merge --source prompt --quote "merge it when green" [--target main] [--condition pass]
etk.sh run authorize --action push --action pr --source prompt --quote "push it and open a PR"   # one record per action
etk.sh run authorize --action push --source profile --data "${CLAUDE_PLUGIN_DATA}"
etk.sh run authorize --action push --source answer --quote "do all of it yourself" --quote-scope blanket
etk.sh run authorize --action push --source answer --question "Push main to origin?" --quote "ok" --target main
etk.sh run preflight --action push|pr --data "${CLAUDE_PLUGIN_DATA}"   # right before git push / gh pr create
etk.sh run act --action merge --target main --ref abc123 --url <pr> --command "gh pr merge 12" --exit 0
etk.sh run act --action commit --repo ../billing --ref abc123 --exit 0   # a commit in another repository
etk.sh run act --action deploy --target web-eu --production --data "${CLAUDE_PLUGIN_DATA}" --exit 0
etk.sh run decide --id D1 --level L4 --question "Drop the legacy table?" --options "yes|no" --recommended no \
                  [--status pending|approved|autonomous|superseded] [--answer-quote "no, keep it"]
etk.sh run decide --id D1 --status approved --answer-quote "no, keep it"   # update: level/question optional
etk.sh run close --outcome COMPLETE [--reason "why"] [--lesson "text" ...]   # final check, then the report tables
```

`init` prints the run directory on stdout and a "Next:" card of steps for the phase on stderr;
`phase` prints the card on stdout. `close` refuses an outcome the ledger doesn't support, keeps
`--lesson` texts for `run stats`, and prints what `render` prints. `status` and `render` show the
minutes spent per phase; `stats` adds medians per phase and per kind, the median `exec` time and
the latest lessons.

## Version 2 and 3 ledgers

The rules in this section apply to ledgers at `ledger_version` 2 or later; older ones pass or fail
`check` as before.

```sh
etk.sh run baseline record --ref <sha> --cmd "npm test" [--failed ID...] [--repo DIR]   # records, runs nothing
etk.sh run command baseline G4 --index N --failed ID... [--flaky ID --reason "why"] [--repo DIR] [--run DIR]
etk.sh run ac set --id AC-1 --entry-point "POST /orders"
etk.sh exec G3 --type runtime --weak -- ./deploy.sh --dry-run                  # also on `run command add`
etk.sh run gate set G2 G6 --status PASS --ref S1 --evidence "…"
```

- Baselines (`baselines`: a list of `ref`, `cmd`, `failed`, `at`, optional `repo`; older ledgers
  have a single `baseline`, read the same way). With any recorded, a G4 `PASS` with a non-zero
  command needs a baseline for the same command line and the same repository (`repo` on both, or on
  neither), and that command's `failed_ids` within its `failed` plus the command's `flaky` ids (with
  `flaky_reason`); `pre_existing_failures` no longer excuses it. `command baseline --repo DIR` says
  a command ran in another repository. All ids are self-reported: etk neither runs the base commit
  nor parses test output. Recording the same command and repository again replaces that baseline and
  warns about criteria already `met`.
- Weak records (`weak: true`) are dry runs, fakes or inner calls. A `--dry-run` command without `--weak`
  gets a warning. They don't count as runtime verification, and a G3 `PASS` needs a command that is
  neither weak nor appended by a command during `exec` (`nested-exec`). `entry_point` on a criterion is
  shown, not checked.
- In full mode a G2 or G6 `PASS` needs `--ref S<n>` naming a recorded spawn whose role contains
  "review". With risk `auth`, G6 (except on a `review` run) also needs a `runtime`/`e2e` command that exited 0, not weak and not
  nested. A ref only proves that a spawn record exists: not that the reviewer ran, read this diff or
  approved it. In a version 2 ledger a `spawn` recorded while an `exec` was running is discarded
  like other edits (the command could have forged it); record it again. Version 3 keeps it.
- `render` counts fixed medium findings that nothing has verified; they don't block.

Version 3 also requires:

- for G1 `PASS`, at least one acceptance criterion, each `met` with `evidence`;
- for G7 `PASS`, at least one recorded release action, on every kind of run (before, only `ship`);
- for runtime evidence, a command that exited 0 and is not superseded.

## Several repositories

One ledger per repository is the recommended way for a multi-repo release; per-gate state is shared
by the whole run. From one ledger, `--repo DIR` (on `act --action commit`, `baseline record` and
`command baseline`) resolves the ref in that git work tree and stores its top-level path as `repo`,
which `render` shows; anything that isn't a work tree is refused, and the ledger's own is not
stored. A commit there without `--target` records that repository's branch. Git runs offline, with
hooks and fsmonitor off. Push and PR have no `--repo`: their profile binding checks the current
work tree only.

## Records that are not release steps

```sh
etk.sh run finding import --file F.json --source-review reviewer --cycle 1   # all or nothing
etk.sh run spawn --role developer --model sonnet [--cycle 1] [--agent-id ID] [--resumed]   # last line: the id (S1)
etk.sh run decide --id D2 --level L2 --question "…" --source planner --tag security|behavior
etk.sh run note add --text "resumed after a crash"
```

An imported entry with an existing `id` changes only its `status` and `resolution`, validated as
`finding update` is; a different value in any other field is refused.
`finding add|update|import` refuses a placeholder ("see review") as `location`, `expected`,
`actual` or `remediation`, and a `--parent-finding` that names no other finding; it only warns about
a location path that doesn't exist or a `--cycle` past the ledger's `cycles`. `spawns` entries are
(`id`, `role`, `model`, `cycle`, `resumed`, `agent_id`, `at`); `phase_history` entries carry `cycle`.
A `developer` spawn counts the earlier cycles that had a developer (not `--resumed`) as failed
rounds: from 2 on, a non-opus model prints `ESCALATE: …` above the id; opus before that prints
`NOTE: …`.
`status`, `render` and `check` read the cycle limit as `max_cycles` raised by approved extensions.

`act --action commit --exit 0` needs a `--ref` that `git rev-parse` resolves to a commit here, or
in `--repo DIR` (the full hash is stored). `act --action pr --exit 0` needs `--url` and `--base`. `--force-record` records
a past event without them. These rules, like the finding rules, apply at write time only.

Each takes an optional trailing run path (or `--run DIR`). New ledger fields: `phase`, `phase_history`,
`authorizations` (`action`, `target`, `source`, `quote`, `condition`, `granted_at`, optional `quote_scope`, `question`),
`actions` (`action`, `target`, `ref`, `url`, `command`, `exit`, `production`, `at`,
`gates_ok`, for push/pr `binding_ok`, and optional `repo`), `skipped` (`action`, `target`, `reason`,
`at`), `decisions` (upserted by `id`) and `profile_hash` (sha256 of the profile file a
`--source profile` authorization was checked against). Actions:
`commit|push|pr|merge|tag|deploy|rollback`. Sources: `prompt` / `answer` (the user's verbatim
words in `quote`) or `profile` (the workflow profile; only for commit, push, pr).
`authorize --source profile` needs `--data DIR` and checks the profile: `release.<action>`
must be `auto` (a PR needs `release.integrate: pr` and `release.push: auto`), and the
profile must be confirmed with no change since: its `confirmed_hash`, an HMAC of the settings keyed
with the data dir's `binding.key`, must match. A profile confirmed before 0.9.0 needs `profile
confirm` again. `auto` values from a profile set up in another checkout or for another push URL
don't count until the developer runs `profile confirm` here. `--data` must be a folder directly in
`<CLAUDE_CONFIG_DIR or ~/.claude>/plugins/data/` whose name contains `engineering-team`, outside the
repository (git or svn work tree); anything else is refused (exit 2) by `authorize`, `preflight`,
`act` and every `profile` command whenever it is given, also for an action authorized by the
user's own words.

A `prompt` or `answer` authorization for `push`, `pr`, `merge`, `tag`, `deploy` or `rollback` is
refused unless the quote names the action (`push`/`đẩy`, `PR`/`pull request`/`merge
request`, `merge`/`gộp`, `tag`, `deploy`/`triển khai`, `rollback`/`revert`/`hoàn tác`; `release`,
`phát hành` and `ship` count for all of them; a few close forms too; `commit` names no push) or the `--target`. A general
permission that names neither needs `--quote-scope blanket`, stored as `quote_scope` and shown by
`render`. This is a word match, not a reading of the sentence: a negated or unrelated use of a word
passes it.

With `--source answer`, `--question` stores what was asked, `render` shows it, and a short answer
("ok", "có") is accepted when the question names the action or target. With a question, the quote must either name the step without
negating it or be a plain yes (`ok`, `okay`, `oke`, `yes`, `y`, `yep`, `sure`, `go ahead`, `do it`,
`proceed`, `approved`, `có`, `co`, `ừ`, `uh`, `được`, `duoc`, `đồng ý`, `dong y`, `làm đi`, `lam di`,
`ok luôn`, `dạ`, `vâng`, `oki`, `okie`, `yeah`, `yup`, `go`, `sounds good`, `lgtm`, `làm luôn (đi)`,
`triển khai đi` and their unaccented forms, alone or followed by punctuation, `nhé`, `nha`, `ạ`,
`please`, `em`, `anh`, `chị`, `bạn`); anything else ("wait", "để sau",
"ok but not main") is refused.

A `--target` that is only a prefix (`origin/`, `refs/heads/`) or blank is refused for every source
and action, and so is one holding a comma, semicolon or whitespace (record one authorization per
target) unless it is spelled exactly as a deploy target name in the profile given with `--data`. It applies when the record is written; `check` doesn't judge stored quotes, and the
production deploy rule below is unchanged by it.

`run preflight --action push|pr --data DIR [RUN]` runs right before `git push` / `gh pr
create`: it exits 0 only when `ready` holds, a push/pr authorization is recorded, and a
profile-authorized one still matches the checkout, the origin and push URLs (the profile hashes
every push URL of `origin`) and the git settings that decide where a push goes, including that a
plain push goes to `origin`. Otherwise it exits 1 and lists why, before anything is sent. Tests run
repo code between authorization and push, which is why the check runs again right before the push.
`--data` is needed when the profile authorized the step. Nothing enforces or records that it
ran. `act --action push|pr` repeats the binding check and stores `binding_ok` on the action
(also with `--force-record`); a push/pr whose authorization comes from the profile needs
`--data` on `act` (an authorization by the user's own words does not). `check` rejects an
action with `binding_ok: false`.

`preflight --action push` also exits 1 when the task or `--scope` text asks for a pull request or
for no merge or push ("don't merge", "no push to main", "không push thẳng lên master"), and the push
would go to the default branch: the checked-out branch, or the target of the latest push
authorization. The default branch is what `origin/HEAD` and the profile's `branches.default` (with
`--data`) name, else `main` or `master`.

- A verb that asks for a PR ("open a PR", "tạo PR") counts only where it addresses the agent: at the
  start of a clause, after a comma, "and", "then", "rồi" and the like, or after a request such as "can
  you", "I need you to", "you should", "giúp mình", "bạn". "As/via a PR" counts too. A mention after
  "where", "when", "if", "khi" or "nếu" in the same clause is taken as a description, except "when
  you…", "if you…" and "when done/finished".
- A ban that lasts only until a condition ("don't push until tests pass") is not a ban.
- "Fix X, push to main, then open a PR for the docs" does ask for a PR, so it stops until an
  authorization says the words allow pushing `main`, as below.

To go on, push a feature branch, or record words that allow the push, with `--target <branch>` and
without `--quote-scope`: the part of the request that names both the push and the branch without
negating them (`--source prompt`), or the user's answer to your question (`--source answer --question "…"`), where
the answer names the branch or the push without negating it, or is a plain yes to a question naming
the branch. A quote that
itself asks for a PR or for no merge or push never clears the stop, so quote "push to main", not the
whole sentence that also asks for a PR. This is a word match; only `preflight` checks it, not `act`
or `check`.

`run ready [RUN]` exits 0 only when the release preconditions hold: every gate except G7 is
PASS or a justified NOT_APPLICABLE, every AC is met, no open or disputed finding of medium
severity or above, and no high/critical one left unverified. Otherwise it exits 1 and lists
what is missing. `run check` is different: it only says the ledger is consistent, and an
in-progress run with G3 FAIL is consistent. `act` computes `gates_ok` the same way and refuses
(exit 2, nothing recorded) a commit/push/pr/merge/tag/deploy while `ready` would fail, unless
`--force-record` is given to record a step that already happened (stored with `gates_ok:
false`). Only build, fix, improve-ui and ship runs may push, open a PR, merge, tag or
deploy: on a review or test run `ready` fails and `act` refuses those actions.
`act --action deploy|rollback` needs `--data`: it looks the target up in the profile's
`deploy.targets` and records `production: true` when the profile says so; the profile can
add the flag, not remove it.

`check` rejects:
- an action with no authorization for the same action and target (an authorization without
  a target covers any target; one granted after the action covers nothing);
- a commit/push/pr/merge/tag/deploy with `gates_ok: false`: released before the gates passed
  (rollback is exempt);
- a push/pr/merge/tag/deploy recorded on a review or test run;
- a merge/tag/deploy/rollback authorized only by the profile;
- a source-profile authorization without `profile_hash` (written by hand, not by `authorize`);
- a production deploy or rollback without an authorization for exactly that target, or whose quote
  names neither the target nor production/prod/live as whole words (`-`/`_` count as part of
  a word, so "web" isn't "web-staging"; a negated clause like "don't touch prod" doesn't count).
