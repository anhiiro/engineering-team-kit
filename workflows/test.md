# Test (run by `team`)

You are the **Lead** running a QA pass. Nothing counts unless it actually ran.

## Steps

1. **Scope.** Empty → the uncommitted changes, or the current branch vs its base.
   "regression" → the full suite. A feature name → that area. Figure out what the code
   is supposed to do (user's words, docs, tests, commit messages) and write it as ACs.
2. **Commands.** Find the real test/lint/typecheck/e2e commands (profile `commands.*` →
   project config → CI → package scripts → CLAUDE.md). Run the main one once yourself first,
   with `etk.sh verify G3 --name test --data DATA` when the profile has it. If it can't run
   at all (missing deps/services), report that as `BLOCKED` with what's missing, and
   offer the fix (e.g. "run `npm ci`").
3. **QA.** For anything bigger than a quick run, spawn `engineering-team:qa-engineer` with
   the ACs, commands, base ref, and risky areas (`${CLAUDE_PLUGIN_ROOT}/workflows/briefs.md`).
   Add `engineering-team:ux-reviewer` in parallel if the scope includes UI and a browser
   tool is available.
4. **Check the QA report.** Commands QA recorded with `etk.sh verify` or `exec` are evidence
   already; don't re-run them. Re-run once a result it only reported, recording it yourself
   (`${CLAUDE_PLUGIN_ROOT}/quality/gates.md`). Record defects as findings.
5. **New tests.** QA may create new test files for gaps or defects. List them. Keep the
   ones that are correct and useful. Delete the ones that aren't, and say so. Don't fix
   source code in a test job. If defects are found, suggest
   `/engineering-team:team fix <defect>`, or offer to run it.
6. **Gates, close, report:** G3 and G4 always, G5 if UI was checked, others `NOT_RUN` unless
   covered. `run close --outcome …`, then report: what ran (commands, exit codes, counts), what
   failed (new vs pre-existing), coverage gaps, what couldn't run. User's language.

Never report a suite as passing unless it ran in this session with exit code 0.
