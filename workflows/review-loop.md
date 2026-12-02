# Review loop

```
implement ─► review ─► findings ─► fix ─► re-test ─► re-review ─► gates
                ▲                                         │
                └──────────── max N cycles (default 3) ◄──┘
```

One **cycle** = the developer addresses a batch of findings + the reviewer re-checks.
`run phase implement` after a review or test phase increments `cycles` by itself; don't edit it by hand.

## Steps

1. **Review.** Spawn a fresh `engineering-team:code-reviewer` (or the project's own
   reviewer agent) with the review brief from `workflows/briefs.md`, and record it (`run spawn`). Give it the base
   ref and the ACs, not the developer's report. In parallel, the extra reviewers
   `routing.md` calls for (security lens, `qa-engineer`, `ux-reviewer`).
2. **Triage (Lead).** Copy findings into the ledger. For each one:
   - Check it's real. Open the file and line. Drop anything that doesn't hold up and
     note why. Reviewers can be wrong too.
   - Merge duplicates across reviewers (keep the lowest ID, note the others).
   - Resolve conflicts: project rules > ACs > reviewer preference. Write the reason.
   - **Tie-breaker.** If the developer disputes a critical/high finding and the evidence
     doesn't settle it, spawn one more reviewer on a *different* model (pass `model`,
     e.g. `sonnet` if the reviewer ran on `opus`) with both arguments and the code.
     Different models have different blind spots. If it's still unclear, ask the user.
3. **Fix.** Send open critical/high/medium findings to a developer as one batch.
   Use a **fresh** developer with the original brief + the findings, because a long-lived
   agent carries its own blind spots forward. Small fixes: the Lead may fix directly.
   The developer returns, per finding: `fixed` (what changed + test) or `disputed`
   (evidence). A new finding in the same family as a fixed one: write a state matrix (states ×
   paths → expected) into this brief and the next reviewer's, who checks every cell.
4. **Re-test, in tiers.** Between cycles run only the tests of the code the fix touched,
   yourself or via QA. Run the full suite once, before the push. Don't take "tests
   pass" from a report: the command and exit code go in the ledger. If the feature can
   run for real (the app, a script, the endpoint), do it before the second review round:
   it catches what two reviewers reading the same code miss.
5. **Re-review.** A fresh reviewer gets the new diff plus the list of findings
   marked fixed. It marks each `verified` or re-opens it, and may add new findings
   (new IDs). Scope it to the changes + the findings (+ any state matrix), not a full re-review of everything.
6. **Exit** when no critical/high is open/unverified and mediums are fixed or
   accepted with a reason. Then fill the gates (full mode: G2/G6 `--ref S<n>`).
7. **Make it stick.** Collect the `hardening` proposals from medium+ findings and put
   them in the report ([hardening](../quality/hardening.md)). Don't implement them
   unasked: a new lint rule or CI step is a project change the user decides on.

## Bounds

- After `max_cycles` (default 3, overridable in project config) with blocking findings
  still open: stop. Set the outcome to `INCOMPLETE`, list what's still open and why it
  isn't converging, and recommend a next step. Don't keep looping.
- If the same finding re-opens twice, the brief or the design is probably wrong.
  The Lead looks at it directly before another cycle.
- Low findings never trigger a cycle on their own.

## Never

- Silently drop a critical/high finding.
- Mark something `verified` because the developer said it's fixed.
- Let the reviewer edit code. Reviewers report and developers fix. That's what
  keeps the review independent.
