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

Each takes an optional trailing run path. New ledger fields: `phase`, `phase_history`,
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
