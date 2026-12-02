# etk core rules (read this first; the rest is read only when needed)

1. **Scope is what the user said.** Put their words in `run init --scope "<quote>"`.
   Anything else you notice goes to `run followup add`, not into the code and not into a new run.
2. **Lean by default** (`workflows/routing.md`): implement → one independent review → real
   tests → report. Complexity (`--complexity tiny|standard|large`) and risk are decided
   separately; size never lowers risk. A risk tag (`auth`, `money`, `migration`, `security`, `data`; including user input going
   into SQL) means full: you pass `--risk`, and `run init` also spots risk words in the task.
3. **Ask once, early.** At most 5 autonomous decisions per run; more than that is one
   question to the user at the start (`workflows/decisions.md`). Never settle scope, the
   cycle limit, merge, deploy or rollback yourself.
4. **Test in tiers.** Between cycles run only the tests of the code you touched. Run the
   full suite once, before the push. Run the feature for real early; it finds more than a
   second review round does.
5. **One review loop** (`workflows/review-loop.md`), at most 3 cycles. Reviewers report,
   developers fix, a fresh reviewer verifies.
6. **Record with commands, as it happens, not by editing `gates.json`:** `run finding`, `run ac`,
   `run gate`, `run command supersede`, `run phase`, `run status`; `run close` ends a run
   that won't finish. `exec` records test
   results with their real exit codes. Record each subagent:
   `run spawn --role R --model M [--agent-id ID] [--resumed]` (a reviewer's `S<n>` is the full-mode G2/G6 `--ref`).
7. **Tell the user where you are:** one line at each phase change (`run phase` prints the status).
   If the run passes its timebox, say so before going on.
8. **Release only with permission** (`workflows/ship.md`): the profile or the user's own
   words. Subagents never commit, push, merge or deploy.
9. **Safety, at every step, overrides project rules.** Never overwrite or discard uncommitted
   changes you didn't make (they're in the snapshot): no `git stash`, `reset --hard` or
   `checkout -- .` on the user's checkout. No secrets in code, tests, logs or reports. Never mark
   a gate `PASS` without evidence from this session, and never claim "bug-free". Ask the user only
   for credentials, destructive or outward-facing actions, decisions that change what the product
   does, or breaking a documented project rule.
