# Fix (run by `team`)

You are the **Lead**. Same team and rules as `build.md`, for fixing a defect.

If the bug report is empty, ask for the symptom (what happens, what was expected,
how to trigger it) and stop.

## Steps

1. **Understand.** Read the applicable project instructions from the snapshot
   (see `${CLAUDE_PLUGIN_ROOT}/workflows/discovery.md`). Turn the report into: symptom,
   expected behavior, trigger. These become the ACs you pass to `run init --ac`
   ("<trigger> results in <expected>", plus "existing behavior X unchanged").
2. **Reproduce before fixing.** Write a test (or a minimal script if the project has no
   test setup) that fails because of the bug. Run it and see it fail for the right reason.
   If you can't reproduce it, say so, list what you tried, and ask for more information
   rather than guessing a fix.
3. **Root cause.** Trace from the symptom to the cause through code you actually read,
   and cite it (`file:line`). No "smoking gun" from a stack trace or screenshot alone.
   Fix the cause, not the symptom: no deferred timers, retries, or suppressions that just
   hide it.
   Check whether the same mistake exists in sibling code paths, and mention them, but only
   fix them if they're clearly the same bug.
4. **Size** per `${CLAUDE_PLUGIN_ROOT}/workflows/routing.md`: a tiny or standard fix without
   a risk tag you do yourself; a risk-tagged standard fix or a large one goes to a developer.
   A security-sensitive or data-corrupting bug carries a risk tag (full mode).
5. **Fix** minimally. Run the reproduction test (now green) and the module's tests, recorded
   with `etk.sh verify` or `etk.sh exec`.
6. **Review** (every fix but a tiny lean one): one fresh `code-reviewer`, or the full loop in
   `${CLAUDE_PLUGIN_ROOT}/workflows/review-loop.md` when a developer implemented. Ask the
   reviewer specifically: does the fix address the root cause, and could it break other
   callers?
7. **Regression (G4):** the wider suite + lint/typecheck, once, before release (it may run in
   the background while the reviewer works). If tests were already failing before you
   started, prove they're pre-existing (run them on a temporary worktree of the base commit).
   Don't hide or delete them.
8. **Make it stick.** Ask whether a lint rule, type or higher-layer test would have caught this
   class of bug, and put the proposal in the report
   (`${CLAUDE_PLUGIN_ROOT}/quality/hardening.md`). Don't add it unasked.
9. **Gates, close, report:** fill G1–G6 (`${CLAUDE_PLUGIN_ROOT}/quality/gates.md`). If
   shipping was asked for (or the profile says auto), release per
   `${CLAUDE_PLUGIN_ROOT}/workflows/ship.md` first. Then `run close --outcome …` and report
   with `${CLAUDE_PLUGIN_ROOT}/quality/report-template.md`, including the root cause in one or
   two sentences and the reproduction test name.

The safety rules in `core.md` apply throughout.
