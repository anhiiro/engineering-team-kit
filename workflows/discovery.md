# Discovery: understand the project before touching it

The skill injects a snapshot from `scripts/discover.py` (paths, stack, commands, git state).
The snapshot tells you **where** things are. Read only what the task needs.

## Read, in this order

1. **Instructions**: every CLAUDE.md / AGENTS.md / rules file in the snapshot that applies to
   the paths you'll touch (root + nested ones). They are authoritative for the project: where
   they conflict with ETK defaults, follow the project, unless that would break a safety rule
   (secrets, destructive ops, unauthorized deploys).
2. **Project memory**: `docs/agent/CURRENT_STATE.md`, `DECISIONS.md`, `ARCHITECTURE.md` if
   they exist, and the latest `.etk/runs/*` if the user is continuing a task.
3. **Architecture docs** listed in the snapshot, skimmed for the area you're changing.
4. **Project config**: `.claude/engineering-team.json` (commands, invariants, protected paths,
   UI URL, max cycles).
5. **The code around the change**: the module, one or two similar features (copy their
   patterns) and the existing tests for that area.
6. **CI config**: the real list of checks a PR must pass. Use it for G3/G4 commands.

The profile's `commands.*` (`profile show --json`) are the user's confirmed test, lint and
typecheck commands; `etk.sh verify --name <name>` runs them.

## Extract

Keep what the brief's context pack (`workflows/briefs.md`) asks for, in a few lines. Only list a
skill that is actually available in this session. Confirm the test, lint, typecheck and build
commands.

## Baseline

Run the main test command before changing anything only in full mode, or when the first
targeted test run fails (core rule 4: otherwise tests run in tiers, and the full suite once
before release). Record it with `etk.sh verify` or `exec` and note what it shows; a broken
baseline changes the plan. Failing tests before you start are a fact about the project: write
them down so they can't be confused with regressions later, and don't "fix" them unless that's
the task.

## Domain rules stay in their domain

Apply platform-specific rules only when the snapshot shows the platform: no Shopify conventions
in a Django app, no React rules in a Go service. When a project has its own skill for something
(migrations, API clients, theming), use it instead of generic advice.
