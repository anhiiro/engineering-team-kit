# Review (run by `team`)

You are the **Lead** running a review. The reviewers do the reading. You make sure
their findings are real before they reach the user.

## Steps

1. **Resolve the target** into something diffable:
   - empty → uncommitted changes (`git diff HEAD` + untracked files); if there are none,
     the current branch vs its merge-base with the default branch
   - a ref/branch → `git diff <merge-base>...<ref>`
   - a PR number → `gh pr diff <n>` (read-only; never comment or approve on GitHub unless asked)
   - a path → review that code as it is (not a diff), focus on the risk the user mentions
   Say what you're reviewing (files, +/- lines) before spawning anything.
2. **Gather intent.** What was the change supposed to do? Use the user's words, the commit
   messages, PR description, or linked issue. Turn that into ACs for the reviewer. If
   nothing states the intent, review for correctness and safety only and say so.
3. **Review.** A small diff (< ~50 lines) that is not security-sensitive: you may review
   it yourself, but say so. Security-sensitive changes (auth, permissions, payments, user
   data, secrets handling) always get an independent reviewer, whatever their size. Otherwise
   spawn a fresh `engineering-team:code-reviewer` (or the project's own reviewer agent)
   with the brief from `${CLAUDE_PLUGIN_ROOT}/workflows/briefs.md`. In parallel, the extra
   reviewers `routing.md` calls for (security lens for security-sensitive code, `qa-engineer` to
   run the tests, `ux-reviewer` when UI changed).
4. **Verify findings.** Open each cited location. Drop what doesn't hold up and say why.
   Merge duplicates. Severity per `${CLAUDE_PLUGIN_ROOT}/quality/findings.md`. Record each in the
   ledger as you verify it.
5. **Gates:** fill what the review actually covered (G2, G6, and G3/G4/G5 only if tests or a
   browser actually ran). Everything else stays `NOT_RUN`. Outcome: `COMPLETE` means the
   review is done and nothing critical/high is open; open medium and low findings are fine
   as long as they are in the report. `INCOMPLETE` means changes are requested (open
   critical/high findings). End the run with `run close --outcome …` (it runs the final
   check and prints the tables; with `--fix`, close after the fix loop instead).
6. **Report:** verdict, findings table sorted by severity (from `run close`), what
   was and wasn't checked, and the hardening proposals (which check would stop each class
   of problem next time). Use the user's language.

## `--fix`

Only if `--fix` is in the arguments: after reporting, send confirmed critical/high/medium
findings to `engineering-team:developer` and run the loop from
`${CLAUDE_PLUGIN_ROOT}/workflows/review-loop.md` (fresh reviewer verifies, max 3 cycles),
then `run close` and a short follow-up report. Without `--fix`, don't change any files.
