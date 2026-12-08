---
name: using-etk
description: What etk is and how to use it. Use when the user mentions etk, engineering-team, "the etk process", "etk conventions" or "quy trình / convention của etk", or asks which etk command or convention applies.
---

# etk (engineering-team) in one page

**etk** is this plugin (`engineering-team`, also written engineering-team-kit): a small AI team
with one Lead (the main session), independent reviewers, real test runs and a run ledger.
You never need all of it. Start from the table.

| The user wants | Use |
|---|---|
| to build, fix, review, test, improve a UI, ship or deploy | `/engineering-team:team [fix\|review\|test\|ui] <task>` |
| etk set up for this project (git host, branches, test commands, what may be pushed) | `/engineering-team:init` |
| lessons from past runs | `/engineering-team:retro` |
| a README audit or rewrite | `/engineering-team:readme` |
| "use etk's conventions / process" | read the files below, then follow them |

**The process, short** (`${CLAUDE_PLUGIN_ROOT}/workflows/core.md` is the whole rulebook, about one page):
lean by default (implement, one independent review, real tests, report); full only for auth, money,
DB migration, security or user data. Scope is the user's words; anything else becomes a followup.
Ask once, early. Test in tiers. Only the Lead pushes, merges or deploys, and only with permission.

**Conventions** (`${CLAUDE_PLUGIN_ROOT}/conventions/`; the project's own rules win over them):
`git.md` branches and commits · `naming.md` · `style.md` · `testing-errors.md` · `api.md` ·
`database.md` · `security.md` · `ui.md` · `versioning.md` · `docs-review.md`.
Read only the topic that matches the change.

**Commands** (`sh "${CLAUDE_PLUGIN_ROOT}/scripts/etk.sh" …`): `run init|phase|ac|finding|gate|status`;
`run close` ends a run and runs the final check; `verify G3 --name test --data DATA` runs and
records a confirmed profile command; `exec G3 --type test -- <cmd>` runs and records any other
command (asks permission).

**Sessions** (in any project, with or without a run): work in short sessions; nobody needs to ask
for a handoff. Each session keeps one checkpoint in `.etk/handoff/` (git-excluded), saved with
`handoff save` as the start note below shows; the Stop hook asks once if a turn changed files
without one. A new session gets the latest open checkpoint, checked against the repo.

If another installed process plugin also applies (superpowers, for example), etk's process
governs runs the user started with etk or `/engineering-team:team`; otherwise the user's choice
wins. If the request is a question about etk, answer from this page and the files above; don't
start a run.
