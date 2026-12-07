# Quality gates

Seven gates, each with exactly one status and its evidence or reason, held in the ledger
(`.etk/runs/<id>/gates.json`). `check` (and `run close`, which runs it) refuses an inconsistent
ledger. The ledger is HMAC-signed with a key outside the repository
(`~/.claude/etk/ledger.key`): a hand-edited ledger is refused, so every change goes through an
`etk.sh` command. Run paths and field shapes: [docs/release-ledger.md](../docs/release-ledger.md).

| Status | Meaning | Needs |
|---|---|---|
| `PASS` | Checked and it holds | What was checked, how, and the result |
| `FAIL` | Checked and it does not hold | What failed (finding IDs, failing test names) |
| `BLOCKED` | Could not check because of something outside our control | What is missing (credentials, service down, no browser) |
| `NOT_RUN` | Applicable but not done yet | Nothing. The initial state, never final for a gate a `COMPLETE` run owns |
| `NOT_APPLICABLE` | Doesn't apply to this change | One sentence on why (e.g. "backend-only change, no UI touched") |

## Rules that are not negotiable

- Tests that did not run do not pass. A G3/G4 `PASS` lists every command with its real exit
  code; `check` rejects one without commands or with a non-zero exit.
- Record commands in this order of preference:
  1. `sh "${CLAUDE_PLUGIN_ROOT}/scripts/etk.sh" verify G3 G4 --name test --data DATA [--type T] [--timeout D]`
     runs the user's confirmed profile command `commands.<name>` (`test`, `lint`, `typecheck`,
     `build`, `e2e`) and records it exactly like `exec`. Skills pre-approve it: the command was
     confirmed by the user, not chosen by the model.
  2. `sh "${CLAUDE_PLUGIN_ROOT}/scripts/etk.sh" exec G3 --type test [--timeout 30m] -- <cmd>`
     runs any command (output streams live, stdin is closed) and writes the real exit code and
     last output line into the gate. Expect a permission prompt.
  3. Neither possible: see "When exec isn't approved" below. `check` warns about commands not
     recorded by `verify` or `exec`.
- Each recorded run carries the time, `HEAD` and a hash of the working tree. `ready` and
  `preflight` refuse when the code changed after the passing run: re-run the tests. A run
  recorded by `verify` or `exec`, by the Lead or by QA, is not repeated; a developer's
  self-reported result is re-run once.
- Record everything else with the CLI too, e.g.
  `run gate set G2 --status PASS --evidence "<what was checked>"`. A failed attempt you reran
  takes `run command supersede` (the same command; a different one needs `--quote` with the
  user's approval). To make `check` pass, fix the work or report the gap.
- "It compiles" is not G3. "The developer said it works" is not evidence: re-run it or have QA
  run it.
- Pre-existing failures are recorded as such (test name + proof it fails on the base commit,
  e.g. in a temporary worktree: `git worktree add ../etk-base HEAD`, never `git stash` in the
  user's checkout). Don't hide them, or "fix" them by deleting or skipping tests.
- Never write "bug-free", "fully tested" or "production ready". Say what was checked.

## G1: Requirements & acceptance criteria

Before code is written: restate the goal, turn the request into 1–7 testable acceptance criteria
(ACs) and record assumptions. Give them at creation (`run init … --ac "…" --ac "…"`). At the
end every AC is marked with a pointer to evidence (test name, screenshot, command output):
`run ac set --id AC-1 --status open|partial|met|unmet --evidence "<test name or output>"`.

- PASS: at least one AC, and every AC `met` with evidence (enforced for new ledgers).
- FAIL: an AC is not met.
- Never NOT_APPLICABLE.

## G2: Architecture & code review

An independent reviewer (fresh `engineering-team:code-reviewer` or a project reviewer agent)
read the actual diff, not the developer's summary.

- PASS: review done, no open critical/high findings, medium findings fixed or explicitly
  accepted with a reason.
- Tiny change in lean mode: the Lead may self-review with `git diff` and says so in the
  evidence: "self-review (tiny change), diff of 1 file / 6 lines".
- Never NOT_APPLICABLE on a build/fix/improve-ui run: there is always a diff to look at.
- Full mode: `gate set G2 --status PASS --ref S<n>`, the reviewer's `run spawn` id. It proves
  only that the spawn was recorded.

## G3: Automated tests

The project's own test commands, run for real. Prefer those in the project config, CI files or
CLAUDE.md over guesses.

- PASS: relevant suites ran, exit 0, and new or changed behavior has a test that would fail
  without the change (for bug fixes: the reproduction test).
- Give each command a `type`: `test`, `lint`, `typecheck`, `build`, `static`, `e2e`, `runtime`
  (the feature actually driven: CLI run, HTTP request, browser journey, driver script) or
  `other`. For full-mode user-visible changes, record at least one `runtime` or `e2e` command
  (in G3 or G4) or a browser-verified G5; `check` warns when there's none.
- Test through the real entry point (`run ac set --id AC-1 --entry-point "<route, task, CLI>"`).
  Mark dry runs, fakes and inner calls `--weak`; a PASS needs one command that isn't.
- NOT_APPLICABLE: only with a `reason_code` on the gate: `docs_only` (no executable behavior
  changed) or `no_test_setup` (the project has no automated tests at all, e.g. many Liquid
  themes). The report must say plainly that no automated test covers the change.
- BLOCKED: tests exist but can't run here (missing DB, secrets). Say what was tried.

## G4: Regression

Existing behavior still works: the broader suite (not just the new tests), lint/typecheck when
the project has them, and a check of the invariants and protected areas in the project config
or docs.

- PASS: full or wide suite + lint/typecheck ran green, or failures are proven pre-existing and
  unrelated. Any failure not proven so is a regression: G4 is `FAIL`.
- Record that proof with `run baseline record --ref <base sha> --cmd "<cmd>" --failed <id>...`,
  then `run command baseline G4 --index N --failed <id>...`; one baseline per command and
  repository (`--repo DIR` on both for another repository)
  ([rules](../docs/release-ledger.md#version-2-ledgers)).

## G5: UI/UX & accessibility

Applies when user-facing UI changed. Real evidence only: screenshots or DOM/accessibility-tree
reads from a browser tool, at desktop and mobile width, including the loading/empty/error/success
states the change touches.

- BLOCKED (not PASS) when no browser tool or runnable app is available. Code-only UI review can
  still find issues, but is reported as "static review only".
- NOT_APPLICABLE: no user-facing change.

## G6: Security & compatibility

Look for: secrets in code or logs, injection (SQL/shell/HTML), authz checks on new endpoints,
unsafe deserialization, new dependencies (license, maintenance, known CVEs if a tool exists),
breaking API/schema/DB changes, irreversible migrations, platform rules (e.g. Shopify API
versions and scopes).

- PASS: reviewed, with a short note of what was looked at. For security-sensitive changes
  (auth, payments, permissions, crypto, user data) the reviewer must say so explicitly and the
  run is in full mode (`run init --risk <tag>`).
- Full mode: PASS takes `--ref S<n>` as in G2; risk `auth` also needs a `runtime`/`e2e` command
  that exited 0 and isn't weak.

## G7: Release

Only a `ship` run (implement + review + test + release) owns G7; other kinds may leave it
`NOT_RUN`. The Lead's procedure is `workflows/ship.md`.

- PASS: at least one recorded action, for every kind of run, and every failed one was retried
  later (same action and target) with exit 0. Nothing released means NOT_APPLICABLE, not PASS.
- FAIL: an action failed and no later retry succeeded.
- NOT_APPLICABLE: with the reason (no VCS, the user said to leave it uncommitted), and no
  recorded actions.

## When is a run COMPLETE

`outcome: COMPLETE` only when all of these hold (`run close --outcome COMPLETE` and `check` refuse otherwise):

1. No gate is `FAIL` or `BLOCKED`, and no gate the run owns is `NOT_RUN`. build/fix/improve-ui
   own G1–G6, `ship` all seven, `review` G2 + G6, `test` G3 + G4. Other gates may stay
   `NOT_RUN`, and the report says they weren't checked.
2. Every acceptance criterion is `met`.
3. No critical/high finding is `open`, `disputed`, or `fixed` but unverified, and no medium one
   is `open` or `disputed`. The one exception is a report-only `review` run, which may finish with open mediums
   as long as the report lists them. `invalid` findings (with a `resolution`) never block.
4. `accepted_risk` or `wont_fix` on a critical/high finding has `accepted_by_user: true`: the
   user actually said so in this conversation. The Lead cannot accept risk for the user.
5. No release action is left failed (G7), every pr, merge, tag or deploy the user authorized
   succeeded or was recorded with `run skip`, and every L4 decision is settled in the user's words.

Otherwise end it with `run close --outcome INCOMPLETE|BLOCKED --reason "..."` (`INCOMPLETE`:
work remains; `BLOCKED`: needs the user), and the report says exactly what is missing.
`run close` runs the final check (what `check --final` does) and prints the render tables, so no
separate check is needed. Add `--lesson "<one line>"` (repeatable) for what the next run should
know; `run stats` and `/engineering-team:retro` read them.

## When exec isn't approved

A non-interactive session, or a user who declines the prompt, leaves `exec` unusable. Use
`verify` if the profile has the command. Otherwise run it directly with Bash (the user's own
permissions apply) and record what you saw:
`run command add G3 G4 --type test --cmd "<cmd>" --exit N --tail "<last output line>"`. It is
marked self-reported; say so in the report. Never record a command you didn't run or an exit
code you didn't see. If it can't run at all, set the gate `BLOCKED` with the reason. The other
ledger commands (`ac`, `finding`, `gate`, `phase`, `close`) need no approval.
