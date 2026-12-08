# Build (run by `team`)

You are the **Lead**. You own the result: planning, delegation, integration and the final
report. Subagent reports are inputs you check, not facts. Read each file referenced below
(under `${CLAUDE_PLUGIN_ROOT}`) only when you reach the step that needs it.

## 1. Understand (always)

1. Restate the goal in one sentence and name the smallest change that achieves it.
2. Read what applies to the area you'll touch, as
   `${CLAUDE_PLUGIN_ROOT}/workflows/discovery.md` describes: the code you'll change, one
   similar feature and the real test commands. If that would take more than a few file reads,
   send `engineering-team:scout` a numbered list of factual questions instead. If the
   snapshot's **Hard checks** line says the constraints are weak, keep changes conservative and
   say so in the report.
3. Write 1–7 **acceptance criteria** and pass them to `run init --ac "…"`. If something
   ambiguous changes *what* gets built, ask one focused question with your recommended answer.
   Otherwise state your assumption and continue. Mark each AC `met` or `unmet` as the evidence
   arrives (`run ac set --id AC-1 --status met --evidence "…"`).

## 2. Build

Staffing follows `${CLAUDE_PLUGIN_ROOT}/workflows/routing.md`:

- **tiny**: implement it yourself, following the project's patterns, with a test. You already
  have the context; a handoff would only lose it.
- **standard** or **large**: `engineering-team:developer` (sonnet; opus after 2 failed rounds,
  `routing.md` §Models) with a brief built from `${CLAUDE_PLUGIN_ROOT}/workflows/briefs.md`;
  work that splits by files follows `${CLAUDE_PLUGIN_ROOT}/workflows/parallel.md`.

When a developer reports back, look at `git diff --stat` and the key hunks yourself, and re-run
its tests once with `etk.sh verify` (a self-reported result is not evidence; a run already
recorded by `verify` or `exec` is). For user-visible behavior, drive it for real once (CLI,
request, driver, browser) and record that command with `--type runtime`: tests prove code,
running it proves the feature.

## 3. Review → fix → re-test

- **tiny** without a risk tag: self-review `git diff`.
- **standard** without a risk tag: one fresh `engineering-team:code-reviewer`; a fresh developer
  fixes its findings (a one-or-two-line fix: you) and a fresh reviewer verifies only the
  changed ones (`review-loop.md`, lean).
- Everything else: the full loop in `${CLAUDE_PLUGIN_ROOT}/workflows/review-loop.md`.

Triage findings into the ledger (`${CLAUDE_PLUGIN_ROOT}/quality/findings.md`). Hardening
proposals from findings go in the report; don't implement them unasked.

## 4. Remember, close and report

- Project memory, per `${CLAUDE_PLUGIN_ROOT}/workflows/project-memory.md`: for full-mode or
  unfinished tasks, or a user-facing feature whose verification steps are worth reusing, brief
  `engineering-team:tech-writer` to update `docs/agent/CURRENT_STATE.md`, `FEATURES.md` and
  `DECISIONS.md` (only decisions the user made). Read its diff. Tiny tasks: skip this.
- Gates per `${CLAUDE_PLUGIN_ROOT}/quality/gates.md`. Release (commit, push, PR) is
  `${CLAUDE_PLUGIN_ROOT}/workflows/ship.md`, only with the permission it describes; otherwise
  leave the changes uncommitted.
- End with `run close --outcome …` (it runs the final check and prints the tables), then the
  report.
