# Ship: commit, push, integrate, deploy

Read this when a run reaches release: under the `team` skill, or after a build/fix whose
workflow profile says `release.commit: auto`. Only the Lead does any of this.

Below, `etk` is short for `sh "${CLAUDE_PLUGIN_ROOT}/scripts/etk.sh"`: write that out in full
in each command (no shell variable, `cd` or `&&` chain, or the skill's pre-approval doesn't
apply). `DATA` is the path on the skill's "Plugin data dir" line. What `ready`, `preflight`,
`authorize`, `act` and `check` accept or reject: [docs/release-ledger.md](../docs/release-ledger.md).

## 0. Is it a pass?

Release only when all of these hold. If any fails, stop before the first outward step, report
what is missing, and ask.

- `etk run ready` exits 0 before the commit; `run check` alone is not enough. `preflight` checks
  readiness again and `act` refuses a release step without it. Both refuse when the code
  changed after the passing test run: re-run the tests (`etk verify` or `etk exec`).
  `act --force-record` is only for recording a step that already happened (stored with
  `gates_ok: false`, and `check` then fails the run).
- G3/G4 were recorded through `etk verify` or `etk exec`, not typed by hand.
- A user-visible change was driven for real once (a `runtime` command or a G5 PASS).
- If `release.wait_ci` is set, CI on the pushed commit is green before merging or deploying.

## 1. Permission

Each outward action needs a reason to happen, recorded before it runs:

```bash
etk run authorize --action push --action pr --source profile --data DATA
etk run authorize --action deploy --target staging --source prompt \
  --quote "<the user's exact words>" --condition pass
```

| Action | Allowed source |
|---|---|
| commit, push, pr | the profile says `auto` (`--source profile --data …`; a PR needs `integrate: pr` plus `push: auto`), or the user's words |
| merge, tag, deploy, rollback | the user's words only: this prompt (`prompt`) or an answer to your question (`answer`) |

- One call may authorize several actions from the same source; still one authorization per
  target.
- A deploy host the user names that `deploy.targets` doesn't list, or contradicts: ask once, and
  add it there with its `production` value (`profile set`, then `profile confirm`:
  `workflows/profile.md`) before authorizing. Never record it as another target.
- Quote the user verbatim. "once review finds nothing and tests pass, deploy to staging" is
  permission to deploy staging, on the condition that the run passes.
- Except for commit, the quote must name the action or the target. When you ask, name both in
  the question and record it (`--source answer --question "…"`), so "ok" is enough. If a
  general permission really covers it, add `--quote-scope blanket`; otherwise ask.
- A bare "deploy" means the single non-production target. Production needs the user to name
  it, and its own authorization with `--target <that target>`.
- If `profile show --brief` says "profile from a different checkout/remote; re-confirm", its
  `auto` values don't count: re-confirm as in `workflows/profile.md` §Stale profile, or ask for
  each step.
- Permission lasts for this run. Never copy it into the profile or a config file.
- Permission from an earlier conversation must be shown to the user and confirmed again.
- A missing permission for an L4 action is one question at the exception gate
  (`workflows/decisions.md`). Until the user answers, do everything else.

## 2. Commit

- Stage by name only the files this run changed. Compare against the snapshot's "Uncommitted
  changes" and never stage the user's own edits. Never `git add -A` or `git add .`.
- One commit per logical change, in the project's commit convention, else Conventional Commits
  `type(scope): description`. No AI co-author trailers.
- Feature or gitflow model: create the branch from `branches.base` with `branches.name_pattern`
  before the first commit. If the user has uncommitted work on that base, ask before switching.
- Hooks must pass. Never `--no-verify`: fix the cause and commit again.
- Record each commit: `etk run act --action commit --ref <sha> --exit 0`. For a multi-repo
  release use one ledger per repository (recommended); from one ledger, add `--repo DIR` for a
  commit or `run baseline record` in another repository.

## 3. Push and integrate

- Immediately before `git push` and before `gh pr create` / `glab mr create`, run
  `etk run preflight --action push|pr --data DATA`. It must exit 0. If it fails, do not push:
  show the reason, and ask for permission in the user's words or have the profile confirmed
  again. This step is on you: the guard does not enforce it, nothing records that it ran, and
  the check at `act` time comes too late to stop a push.
- Push only the current branch, to `origin`, the remote the profile binds:
  `git push -u origin <branch>`. Never `--force`. If the branch has no upstream, or you would
  push to a protected or default branch while the model isn't trunk, ask first (L4).
- `integrate: pr`:
  - GitHub: `gh pr create --base <base> --title … --body …` (add `--draft`, reviewers and
    labels if the profile sets them).
  - GitLab: `glab mr create` with the same fields.
  - Bitbucket, or no signed-in CLI: the project's own PR script, if it has one, run under
    normal permissions between `preflight --action pr` and `act` (record its `--url` and
    `--base`); otherwise print the compare URL for the user to open.
- `integrate: merge`: only with merge permission, using `merge.method`, after CI if `wait_ci`
  is set. Delete the branch only if `merge.delete_branch` is set.
- Tag only when a deploy target is `ci-on-tag` or the user asked. Pick the version per SemVer
  from the change. A tag needs its own permission in the user's words
  (`authorize --action tag`): for a `ci-on-tag` target, the deploy permission counts only if
  it also says release or tag. Otherwise ask at the planning gate.
- Record each step with
  `etk run act --action push|pr|merge|tag --target … --ref … --url … --exit <code>`; add
  `--data DATA` for push and pr (an audit of the binding after the fact). An opened PR needs
  `--url` (the compare URL if the user opens it) and `--base`.

## 4. Deploy

- Skip if the profile has `deploy.none` or no targets, and say so.
- Run the target's `command` with `etk exec G7 --type runtime -- <command>`, then its `verify`
  step the same way.
- Record it with
  `etk run act --action deploy --target <name> [--production] --data DATA --exit <code>`.
  With `--data`, a target the profile marks `production` is recorded as production.
- On failure: stop, report, and show the rollback command. Run the rollback only if rollback
  was authorized too, and record it with
  `etk run act --action rollback --target <name> --data DATA --exit <code>`. A production
  rollback needs the same permission as a production deploy: for that target, naming it or
  production.

## 5. Close

Record failed release attempts too, with their real `--exit <code>`. Each pr, merge, tag or deploy
the user authorized needs a successful `act`, or, if deliberately not done,
`etk run skip --action <step> [--target <its target>] --reason "<why>"`.

Set G7 (PASS, FAIL, or NOT_APPLICABLE with the reason), end the run with
`etk run close --outcome …` (it runs the final check and prints the tables), and report with
`quality/report-template.md`. Its "Left for you" section lists only the steps not done, and why:
no permission, failed CI, skipped deploy.
