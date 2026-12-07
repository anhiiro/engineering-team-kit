# Review loop

implement → review → findings → fix → re-test → re-review → gates. One **cycle** = a batch of
findings fixed + a fresh reviewer re-checks. `run phase implement` after a review or test phase
increments `cycles` by itself.

**Lean mode** (`standard` without a risk tag, `routing.md`): the Lead implemented, so the Lead
also fixes. Steps 1, 2, 4 and 5 still apply; step 3 is "the Lead fixes the batch", and the
re-reviewer gets only the changed findings and their diff. The full loop below, with a developer
fixing, is for risk-tagged and `large` runs.

## Steps

1. **Review.** Spawn a fresh `engineering-team:code-reviewer` (or the project's own reviewer
   agent) with the review brief from `workflows/briefs.md`, and record it (`run spawn`). Give
   it the base ref and the ACs, not the developer's report. In parallel, the extra reviewers
   `routing.md` calls for (security lens, `qa-engineer`, `ux-reviewer`).
2. **Triage (Lead).** Copy findings into the ledger. For each one:
   - Check it's real: open the file and line. Drop what doesn't hold up and note why;
     reviewers can be wrong too.
   - Merge duplicates across reviewers (keep the lowest ID, note the others).
   - Resolve conflicts: project rules > ACs > reviewer preference. Write the reason.
   - **Tie-breaker.** If the implementer disputes a critical/high finding and the evidence
     doesn't settle it, spawn one more reviewer on a *different* model than the first (pass
     `model`, e.g. `sonnet` when the session runs Opus) with both arguments and the code. If
     it's still unclear, ask the user.
3. **Fix.** Send open critical/high/medium findings to a developer as one batch: a **fresh**
   one with the original brief + the findings, because a long-lived agent carries its own blind
   spots forward. Small fixes: the Lead may fix directly. The developer returns, per finding,
   `fixed` (what changed + test) or `disputed` (evidence). A new finding in the same family as
   a fixed one: write a state matrix (states × paths → expected) into this brief and the next
   reviewer's, who checks every cell.
4. **Re-test, in tiers.** Run only the tests of the code the fix touched, yourself or via QA,
   recorded with `etk.sh verify` or `exec`; a run recorded that way is not repeated, a
   developer's self-reported result is (once). The full suite once, before release; it may run
   in the background while the reviewer works. If the feature can run for real (app, script,
   endpoint), do it before the second review round: it catches what two reviewers reading the
   same code miss.
5. **Re-review.** A fresh reviewer gets the new diff plus the findings marked fixed. It marks
   each `verified` or re-opens it, and may add new findings (new IDs). Scope it to the changes
   + the findings (+ any state matrix), not a full re-review.
6. **Exit** when no critical/high is open or unverified and mediums are fixed or accepted with
   a reason. Then fill the gates (full mode: G2/G6 `--ref S<n>`).
7. **Make it stick.** Put the `hardening` proposals from medium+ findings in the report
   ([hardening](../quality/hardening.md)). Don't implement them unasked: a new lint rule or CI
   step is a project change the user decides on.

## Bounds

- After `max_cycles` (default 3, overridable in project config) with blocking findings still
  open: stop. Set the outcome to `INCOMPLETE`, list what's still open and why it isn't
  converging, and recommend a next step.
- If the same finding re-opens twice, the brief or the design is probably wrong: the Lead looks
  at it directly before another cycle.
- Low findings never trigger a cycle on their own.

## Never

- Silently drop a critical/high finding.
- Mark something `verified` because the developer said it's fixed.
- Let the reviewer edit code. Reviewers report and developers fix: that keeps the review
  independent.
