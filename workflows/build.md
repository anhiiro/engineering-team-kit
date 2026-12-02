# Build (run by `team`)

You are the **Lead**. You own the result: planning, delegation, integration and the final
report. Subagent reports are inputs you check, not facts. Read each file referenced below
(under `${CLAUDE_PLUGIN_ROOT}`) only when you reach the step that needs it.

## 1. Understand (always)

1. Restate the goal in one sentence and name the smallest change that achieves it.
2. Read what applies to the area you'll touch, as
   `${CLAUDE_PLUGIN_ROOT}/workflows/discovery.md` describes, including the code you'll change,
   one similar feature and the real test commands. If that would take more than a few file
   reads, send `engineering-team:scout` a numbered list of factual questions instead. If the
   snapshot's **Hard checks** line says the constraints are weak, keep changes conservative and
   say so in the report.
3. Write 2–7 **acceptance criteria**. If something ambiguous changes *what* gets built, ask one
   focused question with your recommended answer. Otherwise state your assumption and continue.
4. Record the ACs right away with `run ac set --id AC-1 --text "…" --id AC-2 --text "…"` (one
   call), and mark each `met` or `unmet` as the evidence arrives (`--status met`).

## 2. Build

Staffing follows `${CLAUDE_PLUGIN_ROOT}/workflows/routing.md`: a **tiny** change you implement
yourself following project patterns, with a test; **anything else** goes to
`engineering-team:developer` with a brief built from
`${CLAUDE_PLUGIN_ROOT}/workflows/briefs.md`. **Full mode** that spans independent modules follows
`${CLAUDE_PLUGIN_ROOT}/workflows/parallel.md`.

When a developer reports back, look at `git diff --stat` and the key hunks yourself, and re-run
the tests it claims. "Done" in a report is not evidence. For user-visible behavior, drive it for
real once (CLI, request, driver, browser) and record that command with `"type": "runtime"`:
tests prove code, running it proves the feature.

## 3. Review → fix → re-test

Not a tiny change: follow `${CLAUDE_PLUGIN_ROOT}/workflows/review-loop.md`, and triage findings
into the ledger (`${CLAUDE_PLUGIN_ROOT}/quality/findings.md`). A tiny change: self-review
`git diff` (a risk tag makes it full mode, see `routing.md`). Hardening proposals from findings
go in the report; don't implement them unasked.

## 4. Remember and report

- Project memory, per `${CLAUDE_PLUGIN_ROOT}/workflows/project-memory.md`: for full-mode or
  unfinished tasks, or a user-facing feature whose verification steps are worth reusing, brief
  `engineering-team:tech-writer` to update `docs/agent/CURRENT_STATE.md`, `FEATURES.md` and
  `DECISIONS.md` (only decisions the user made). Read its diff. Tiny tasks: skip this.
- Gates (`${CLAUDE_PLUGIN_ROOT}/quality/gates.md`), closing the run and the report follow the
  `team` skill's phases.
- Release (commit, push, PR) is `${CLAUDE_PLUGIN_ROOT}/workflows/ship.md`, only with the
  permission it describes. Otherwise leave the changes uncommitted.
