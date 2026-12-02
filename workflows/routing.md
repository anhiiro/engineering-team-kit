# Routing: how much team does this task need?

Delegation has a real cost: every subagent re-reads files, and every handoff loses
detail. Decide two things separately, once, after discovery, and write both in the ledger
(`run init --complexity tiny|standard|large --risk <tags>`):

- **Complexity** decides who does the work: `tiny` the Lead alone, `standard` a developer,
  `large` file-disjoint workstreams.
- **Risk** decides how hard it is checked: no tag is **lean**, a tag is **full**.

Size never lowers risk: a one-line change to an auth check is tiny and full. Move up if the
work turns out bigger or riskier; never move down to skip a gate. The old names still work:
small and medium mean lean, large means full.

## Lean (default)

implement → one independent review → real tests → report.

- **Tiny change** (1–2 files, under ~50 lines, obvious, with a test): the Lead alone,
  self-review of the diff, no subagents. Only without a risk tag.
- **Anything else**: Lead writes the ACs and a brief, `developer` implements with tests, one
  fresh `code-reviewer` reads the diff, the review loop runs, tests run for real.
  `scout` first only if the area is unfamiliar. `qa-engineer` only when test design is
  hard (many edge cases, state machines, concurrency). `ux-reviewer` only if UI changed.
  `tech-writer` only if the diff touches docs the user asked for.

## Full

Only with a risk tag (`auth`, `money`, `migration`, `security`, `data`, including user input
going into SQL, shell or HTML) or when the user asks for it. Don't skip the tag because the
change is small. Everything in lean except the tiny-change shortcut: even a one-line diff gets
a fresh `code-reviewer`, plus a second one with `lens: security` in parallel, and every gate
G1–G6 with evidence. `check` rejects G2 evidence that begins "self-review" on a risk-tagged run: a backstop, not proof
that a reviewer ran. A task that crosses
several independent modules may also split into file-disjoint workstreams
(`workflows/parallel.md`). If it can't be split, run the rounds one after another.

## Models

| Agent | Default model | Why |
|---|---|---|
| `scout` | haiku | finding files, collecting commands, exporting run data |
| `qa-engineer` | sonnet | running suites, driving the app, comparing output |
| `developer` | inherit | you chose that model for this work |
| `ux-reviewer` | inherit | visual and usability judgement |
| `code-reviewer` | opus | finding real bugs needs the strongest reasoning |
| `tech-writer` | opus | docs must be accurate |

The project config (`"models": {"developer": "sonnet"}`) or the workflow profile
(`models.<role>`) can override any of these, the project config winning, and
the Lead then passes `model` when spawning. Where verification is expensive, spend there:
one real run of the feature beats another review round that reads the same code.

## Signals to escalate

- Requirements are ambiguous in a way that changes what gets built → one focused question
  (with a recommended answer), then continue.
- The change would break a documented project rule or invariant → stop and ask.
- Three remediation cycles didn't converge → stop and report (see review-loop).
- The run passes its timebox (`run status` says so) → tell the user where it stands.
