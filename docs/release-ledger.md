# Release ledger reference (G7)

Commands, ledger fields and the rules `check`, `ready`, `preflight` and `act` enforce. The Lead's
procedure is in `workflows/ship.md`; the gate semantics are in `quality/gates.md`.

`ready` (and so `preflight` and `act`) also refuses a G3 or G4 `PASS` resting on commands
added with `run command add`: a release needs each of those commands recorded by `exec` too.
A command that failed under `exec` is superseded by a later `exec` pass of the same command; a
different command needs `--quote` with the user's approval, unless the first never started
(exit 126 or 127).

```sh
etk.sh run phase release                         # intake|implement|review|test|release|deploy|report|done
etk.sh run ready                                 # exit 0 only when a release step may run now
etk.sh run authorize --action merge --source prompt --quote "merge it when green" [--target main] [--condition pass]
etk.sh run authorize --action push --source profile --data "${CLAUDE_PLUGIN_DATA}"
etk.sh run preflight --action push|pr --data "${CLAUDE_PLUGIN_DATA}"   # right before git push / gh pr create
etk.sh run act --action merge --target main --ref abc123 --url <pr> --command "gh pr merge 12" --exit 0
etk.sh run act --action deploy --target web-eu --production --data "${CLAUDE_PLUGIN_DATA}" --exit 0
etk.sh run decide --id D1 --level L4 --question "Drop the legacy table?" --options "yes|no" --recommended no \
                  [--status pending|approved|autonomous|superseded] [--answer-quote "no, keep it"]
etk.sh run decide --id D1 --status approved --answer-quote "no, keep it"   # update: level/question optional
```

## Version 2 ledgers

`init` writes `"ledger_version": 2`. The rules in this section apply only to such ledgers; older ones
pass or fail `check` as before.

```sh
etk.sh run baseline record --ref <sha> --cmd "npm test" [--failed ID...]       # records, runs nothing
etk.sh run command baseline G4 --index N --failed ID... [--flaky ID --reason "why"] [--run DIR]
etk.sh run ac set --id AC-1 --entry-point "POST /orders"
etk.sh exec G3 --type runtime --weak -- ./deploy.sh --dry-run                  # also on `run command add`
etk.sh run gate set G2 G6 --status PASS --ref S1 --evidence "…"
etk.sh run ready --post-approve-edit docs-only                                 # also preflight, act on a gated step
```

- Baseline (`baseline`: `ref`, `cmd`, `failed`, `at`). With one recorded, a G4 `PASS` with a non-zero
  command needs that command's `failed_ids` within the baseline's `failed` plus its `flaky` ids (with
  `flaky_reason`), and the same command line; `pre_existing_failures` no longer excuses it. All ids
  are self-reported: etk neither runs the base commit nor parses test output. Recording the baseline
  again warns about criteria already `met`.
- Weak records (`weak: true`) are dry runs, fakes or inner calls. A `--dry-run` command without `--weak`
  gets a warning. They don't count as runtime verification, and a G3 `PASS` needs a command that is
  neither weak nor appended by a command during `exec` (`nested-exec`). `entry_point` on a criterion is
  shown, not checked.
- In full mode a G2 or G6 `PASS` needs `--ref S<n>` naming a recorded spawn whose role contains
  "review". With risk `auth`, G6 (except on a `review` run) also needs a `runtime`/`e2e` command that exited 0, not weak and not
  nested. A ref only proves that a spawn record exists: not that the reviewer ran, read this diff or
  approved it. A `spawn` recorded while an `exec` was running is discarded like other edits (the
  command could have forged it); record it again.
- `gate set G2 --status PASS` stores `reviewed`: HEAD and the work tree state (git blob id and mode) of
  every file whose content differs from it, untracked included, `.etk` and ignored files excluded.
  `ready`, `preflight` and every `act` of a gated step with `--exit 0` (commit, push, pr, merge, tag,
  deploy) compare again and refuse when a reviewed file differs on disk, or when another tracked,
  staged or committed file differs from that base commit. So committing the reviewed content is not a
  change; a rebase or merge that brings in other files is. An untracked file made after the pass counts
  only once it is staged or committed. Staged and committed versions of reviewed files must have the
  reviewed mode and bytes; where git converts line ends (`core.autocrlf`, `text`, `eol`, `crlf`) the
  reviewed bytes as they are or with CRLF as LF. Changing `core.autocrlf` or a reviewed path's
  conversion attributes after the pass is drift. Without `core.filemode`, only the exec bit read from
  disk is ignored.
- Limit: paths with a `filter` (LFS and the like), `ident` or `working-tree-encoding` attribute are
  not content-verified: only the file on disk and the staged or committed mode are compared. `gate set
  G2` and `act --action commit` warn and name them.
- etk reads files itself, without filters, hooks or fsmonitor, and only those whose size, mtime or
  ctime differ from the index, are not in it, or are as new as the index. A file that can't be read is
  recorded as unreadable; once git holds that path it blocks the release. A submodule is the commit
  the index points it at. Not seen: ignored files, a submodule's checkout, intermediate commits.
- `--post-approve-edit docs-only` accepts drift only when every such path is a regular file (or a
  deletion) that is a root `README*`, `CHANGELOG*`, `LICENSE*` or `CONTRIBUTING*` (no suffix, `.md`,
  `.markdown`, `.txt`, `.rst`, `.adoc`), or Markdown under `docs/` with no `skills`, `agents`, `agent`,
  `workflows`, `commands`, `prompts`, `quality`, `conventions`, `templates`, `.claude`, `.github`,
  `.cursor` or `.windsurf` directory in its path; never `CLAUDE*.md`, `AGENTS.md`, `SKILL.md` or
  `GEMINI.md`. The list can't be configured. On `act` it is stored (`post_approve_edit`,
  `reviewed.docs_edits`), so later steps accept the same content.
- `render` counts fixed medium findings that nothing has verified; they don't block.

## Records that are not release steps

```sh
etk.sh run finding import --file F.json --source-review reviewer --cycle 1   # all or nothing
etk.sh run spawn --role developer --model sonnet [--cycle 1] [--agent-id ID] [--resumed]
etk.sh run decide --id D2 --level L2 --question "…" --source planner --tag security|behavior
etk.sh run note add --text "resumed after a crash"
```

An imported entry with an existing `id` changes only its `status` and `resolution`, validated as
`finding update` is; a different value in any other field is refused.
`finding add|update|import` refuses a placeholder ("see review") as `location`, `expected`,
`actual` or `remediation`, and a `--parent-finding` that names no other finding; it only warns about
a location path that doesn't exist or a `--cycle` past the ledger's `cycles`. `spawns` entries are
(`id`, `role`, `model`, `cycle`, `resumed`, `agent_id`, `at`); `phase_history` entries carry `cycle`.
`status`, `render` and `check` read the cycle limit as `max_cycles` raised by approved extensions.

`act --action commit --exit 0` needs a `--ref` that `git rev-parse` resolves to a commit here (the
full hash is stored). `act --action pr --exit 0` needs `--url` and `--base`. `--force-record` records
a past event without them. These rules, like the finding rules, apply at write time only.

Each takes an optional trailing run path (or `--run DIR`). New ledger fields: `phase`, `phase_history`,
`authorizations` (`action`, `target`, `source`, `quote`, `condition`, `granted_at`),
`actions` (`action`, `target`, `ref`, `url`, `command`, `exit`, `production`, `at`,
`gates_ok`, and for push/pr `binding_ok`), `decisions` (upserted by `id`) and `profile_hash` (sha256 of the profile file a
`--source profile` authorization was checked against). Actions:
`commit|push|pr|merge|tag|deploy|rollback`. Sources: `prompt` / `answer` (the user's verbatim
words in `quote`) or `profile` (the workflow profile; only for commit, push, pr).
`authorize --source profile` needs `--data DIR` and checks the profile: `release.<action>`
must be `auto` (a PR needs `release.integrate: pr` and `release.push: auto`), and the
profile must be confirmed with no change since (`confirmed_at >= updated_at`). `auto`
values from a profile set up in another checkout or for another push URL don't count until
the developer runs `profile confirm` here. A `--data` that is not a plugin data dir, or is inside the
repository (git or svn work tree), is refused (exit 2) by `authorize`, `preflight`, `act` and every
`profile` command whenever it is given, also for an action authorized by the user's own words.

`run preflight --action push|pr --data DIR [RUN]` runs right before `git push` / `gh pr
create`: it exits 0 only when `ready` holds, a push/pr authorization is recorded, and a
profile-authorized one still matches the checkout, the origin and push URLs and the git settings
that decide where a push goes. Otherwise it exits 1 and lists why, before anything is sent.
`--data` is needed when the profile authorized the step. Nothing enforces or records that it
ran. `act --action push|pr` repeats the binding check and stores `binding_ok` on the action
(also with `--force-record`); a push/pr whose authorization comes from the profile needs
`--data` on `act` (an authorization by the user's own words does not). `check` rejects an
action with `binding_ok: false`.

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
