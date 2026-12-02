# Ship: commit, push, integrate, deploy

Read this file when a run reaches release. That happens in two cases: the `team` skill
drives the run, or a build/fix run finishes and the workflow profile says
`release.commit: auto`. Only the Lead does any of this. Subagents never commit, push,
merge or deploy.

Below, `etk` is short for `sh "${CLAUDE_PLUGIN_ROOT}/scripts/etk.sh"`: write that out in
full in each command (no shell variable, `cd` or `&&` chain, or the skill's pre-approval
doesn't apply). `DATA` is
the plugin data path from the skill's "Plugin data dir" line.

## 0. Is it a pass?

Release only when all of these hold. If any fails, stop before the first outward step,
report what is missing, and ask.

- Run `etk run ready` before the commit; it must exit 0 (every gate except G7 passes, every AC
  is met, no blocking finding open, and G3/G4 rest on `exec`, not only self-reported runs).
  Later steps check it again: `preflight` (push, PR) includes it, and `act` enforces it. `run check` alone is not enough: an in-progress
  run with G3/G4 FAIL is a consistent ledger. `run act` refuses a release step while `ready`
  fails; use `--force-record` only to record a step that already happened (it is stored with
  `gates_ok: false`, and `check` then fails the run). Details:
  [docs/release-ledger.md](../docs/release-ledger.md).
- G3/G4 were recorded through `etk exec`, not typed by hand.
- A user-visible change was driven for real once (a `runtime` command or a G5 PASS).
- `release.wait_ci` is set: CI on the pushed commit is green before merging or deploying.

## 1. Permission

Each outward action needs a reason to happen, recorded before it runs:

```bash
etk run authorize --action push --source profile --data DATA
etk run authorize --action deploy --target staging --source prompt \
  --quote "<the user's exact words>" --condition pass
```

| Action | Allowed source |
|---|---|
| commit, push, pr | the profile says `auto` (`--source profile --data …`; checked against the profile, and a PR needs `integrate: pr` plus `push: auto`), or the user's words |
| merge, tag, deploy, rollback | the user's words only: this prompt (`prompt`) or an answer to your question (`answer`) |

- Quote the user verbatim. "once review finds nothing and tests pass, deploy to staging" is
  permission to deploy staging, on the condition that the run passes.
- Except for commit, the quote must name the action or the target. When you ask, name both in
  the question and record it (`--source answer --question "…"`), so "ok" is enough. If a general
  permission really covers it, add `--quote-scope blanket`; otherwise ask.
- A bare "deploy" means the single non-production target. Production needs the user
  to name it, and its own authorization with `--target <that target>`.
- If `profile show --brief` says "profile from a different checkout/remote; re-confirm",
  its `auto` values don't count and `profile confirm` does not bring them back. Show the
  user why it is stale (the second line of the brief) and every push URL from
  `git remote get-url --push --all origin`, each cleaned for quoting (drop everything between
  `://` and the last `@` of the authority, and any `?query` and `#fragment`), have them answer release.commit and release.push
  again with `profile set`, then run `profile confirm` once after they agree. Or ask for
  each step.
- Permission lasts for this run. Never copy it into the profile or a config file.
- Permission from an earlier conversation must be shown to the user and confirmed
  again before you rely on it.
- Missing permission for an L4 action means one question at the exception gate
  (`workflows/decisions.md`). Until the user answers, do everything else.

## 2. Commit

- Stage by name only the files this run changed. Compare against the snapshot's
  "Uncommitted changes" and never stage the user's own edits. Never `git add -A` or
  `git add .`.
- Make one commit per logical change. Use the project's commit convention; if there is
  none, use Conventional Commits `type(scope): description`. No AI co-author trailers.
- Feature or gitflow model: create the branch from `branches.base` with
  `branches.name_pattern` before the first commit. If the user has uncommitted work on
  that base, ask before switching.
- Hooks must pass. Never `--no-verify`. If a hook fails, fix the cause and commit again.
- Record each commit: `etk run act --action commit --ref <sha> --exit 0`.

## 3. Push and integrate

- Immediately before `git push` and before `gh pr create` / `glab mr create`, run
  `etk run preflight --action push|pr --data DATA`. It must exit 0 (it includes `ready`,
  and for a profile-authorized push or PR it re-checks the checkout, the origin and push URLs,
  the git settings that decide where a push goes, and that a plain push goes to `origin`; it
  also stops a default-branch push when the task asked for a PR or no merge).
  Tests run repo code between authorization and push, so the check at `act` time comes too late
  to stop a push. If it fails, do not push: show the reason, and ask for permission in the user's
  words or have the profile confirmed again. This is a step you run: the guard does not
  enforce it and nothing records that it ran.
- Push only the current branch, to `origin`, the remote the profile binds, because the profile
  hashes every push URL of `origin`: `git push -u origin <branch>`. Never
  `--force`. If the branch has no upstream, or you would push to a protected or
  default branch while the model isn't trunk, ask first (L4).
- `integrate: pr`:
  - GitHub: `gh pr create --base <base> --title … --body …` (add `--draft`,
    reviewers and labels if the profile sets them).
  - GitLab: `glab mr create` with the same fields.
  - Bitbucket, or no signed-in CLI: the project's own PR script, if it has one, run under
    normal permissions between `preflight --action pr` and `act` (record its `--url` and
    `--base`); otherwise print the compare URL for the user to open.
- `integrate: merge`: only with merge permission, using `merge.method`, after CI if
  `wait_ci` is set. Delete the branch only if `merge.delete_branch` is set.
- Tag only when a deploy target is `ci-on-tag` or the user asked. Pick the version
  per SemVer from the change. A tag needs its own permission in the user's words
  (`authorize --action tag`): for a `ci-on-tag` target, the deploy permission counts
  only if it also says release or tag. Otherwise ask at the planning gate.
- Record each step with `etk run act --action push|pr|merge|tag --target … --ref …
  --url … --exit <code>`; add `--data DATA` for push and pr, which re-checks the binding
  as an audit after the fact. An opened PR needs `--url` (the compare URL if the user opens it)
  and `--base`.

## 4. Deploy

- Skip if the profile has `deploy.none` or no targets, and say so.
- Run the target's `command` with
  `etk exec G7 --type runtime -- <command>`. Then run its `verify` step the
  same way.
- Record it with `etk run act --action deploy --target <name> [--production]
  --data DATA --exit <code>`. With `--data`, a target the profile
  marks `production` is recorded as production even without the flag.
- On failure: stop, report, and show the rollback command. Run the rollback only if
  rollback was authorized too, and record it with `etk run act --action rollback
  --target <name> --data DATA --exit <code>`. A production rollback needs the same
  permission as a production deploy: for that target, naming it or production.

## 5. Close

Set G7 (PASS, FAIL, or NOT_APPLICABLE with the reason) and run `etk run check`.
Then report with `quality/report-template.md`. The "Left for you" section lists only
the steps not done, and why: no permission, failed CI, skipped deploy.
