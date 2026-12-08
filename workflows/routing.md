# Routing: how much team does this task need?

Delegation has a real cost: every subagent re-reads files, and every handoff loses detail.
Decide two things separately, once, after discovery, and write both in the ledger
(`run init --complexity tiny|standard|large --risk <tags>`):

- **Complexity** decides who implements: `tiny` the Lead (it already has the context);
  `standard` one `developer`; `large` file-disjoint `developer` workstreams.
- **Risk** decides how hard it is checked: no tag is **lean**, a tag is **full**.

Size never lowers risk: a one-line change to an auth check is tiny and full. Move up if the work
turns out bigger or riskier; never move down to skip a gate. `large` is a complexity only, not a
mode. Ledgers from before 0.9 may carry the old mode names: `small` and `medium` read as lean,
`large` as full.

## Lean (default)

implement → one independent review → real tests → report.

- **Tiny** (1–2 files, under ~50 lines, obvious, with a test): the Lead alone, self-review of
  the diff, no subagents.
- **Standard**: the Lead writes the ACs and a brief, ONE `developer` implements with tests,
  and ONE fresh `code-reviewer` reviews the diff. Fix cycles stay lean: the Lead may fix a
  one-or-two-line finding directly, else a fresh `developer` gets the findings as one batch;
  a fresh reviewer verifies only the changed findings.
- **Large**: the Lead writes the ACs and a brief, `developer` subagents implement
  (`workflows/parallel.md` when the work splits by files), and the full review loop runs.
- Extras, only when they pay: `scout` first if the area is unfamiliar; `qa-engineer` when test
  design is hard (many edge cases, state machines, concurrency); `ux-reviewer` if UI changed;
  `tech-writer` if the diff touches docs the user asked for.

## Full

Only with a risk tag (`auth`, `money`, `migration`, `security`, `data`, including user input
going into SQL, shell or HTML) or when the user asks for it. Don't skip the tag because the
change is small.

- No self-review: even a one-line diff gets a fresh `code-reviewer`, plus a second one with
  `lens: security` in parallel. A tiny change is still implemented by the Lead.
- `standard` and `large` go to `developer` subagents and the full review loop
  (`workflows/review-loop.md`).
- Every gate G1–G6 with evidence. `check` rejects G2 evidence that begins "self-review" on a
  risk-tagged run: a backstop, not proof that a reviewer ran.
- Work that crosses independent modules may split into file-disjoint workstreams
  (`workflows/parallel.md`); if it can't be split, run the rounds one after another.

## Models

Code is written on sonnet and reviewed on opus. Defaults, from the agent files:

| Role | Model |
|---|---|
| `developer` | sonnet (opus after 2 failed rounds) |
| `code-reviewer` | opus |
| `qa-engineer`, `ux-reviewer`, `tech-writer` | sonnet |
| `scout` | haiku |

A developer round **fails** when its tests or its review send the work back: `run phase implement`
after review or test, which starts a new cycle. After 2 failed developer rounds in a run, spawn the
next developer with `model: "opus"`; never earlier. `run spawn` prints the reminder.

The project config (`"models": {"developer": "opus"}`) or the workflow profile
(`models.<role>`) can override any of these, the project config winning, and the Lead then
passes `model` when spawning. Where verification is expensive, spend there: one real run of the
feature beats another review round that reads the same code.
