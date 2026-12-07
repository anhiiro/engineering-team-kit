# Improve UI (run by `team`)

You are the **Lead**. UI work is judged by what the user sees, so it gets visual evidence before
and after.

## Steps

1. **Understand.** Read the project instructions and find the design system in use (Polaris for
   Shopify admin apps, the theme's conventions for Liquid themes, Tailwind/shadcn, MUI, a custom
   kit…) and how to run the app (project config `ui.start` / `ui.url`, package scripts, README).
   Use the project's own UI or design skills if it has them; installed design skills are fine for
   guidance, but the project's existing look wins over generic taste.
2. **Check tools.** Is a browser tool available (Claude in Chrome, Playwright MCP, built-in
   browser)? If not, say up front that G5 will be at most "static review only" and visual
   verification will be `BLOCKED`.
3. **Baseline.** Spawn `engineering-team:ux-reviewer` on the current state: the journey, desktop
   + mobile, states, accessibility. Its findings (`U0-n`) are the problem list.
4. **Decide.** Turn the user's complaint + baseline findings into ACs ("on 375px the form fits
   without horizontal scroll"). Pick the changes that matter most and don't redesign what the
   user didn't ask about. If a change alters product behavior or branding, ask first. Size the
   change with `${CLAUDE_PLUGIN_ROOT}/workflows/routing.md`; markup/style only in 1-2 files, not
   security-sensitive, is tiny.
5. **Implement.** Tiny or standard without a risk tag → yourself. Otherwise
   `engineering-team:developer` with the ACs, the design-system constraints and the baseline
   findings. Reuse existing components and tokens; no one-off colors or spacing values.
6. **Verify.** A fresh `engineering-team:ux-reviewer` re-walks the same journey at the same
   widths and checks the ACs and baseline findings; it fills G5. G2 follows
   `${CLAUDE_PLUGIN_ROOT}/quality/gates.md`: for a tiny lean change you self-review the diff and
   say so in the evidence; otherwise a fresh `engineering-team:code-reviewer` reads it, even
   when the change is only markup/styles. Loop per
   `${CLAUDE_PLUGIN_ROOT}/workflows/review-loop.md` (lean or full as routed, max 3 cycles).
7. **Tests.** Run the project's tests/lint/typecheck (G3/G4) with `etk.sh verify` or `exec`;
   visual changes still break snapshot and component tests.
8. **Gates, close, report.** G5 `PASS` needs browser evidence from this session; static review
   alone is `BLOCKED` with the reason. Release first if it was asked for
   (`${CLAUDE_PLUGIN_ROOT}/workflows/ship.md`). Then `run close --outcome …` and report before
   → after per AC, with what was seen at which width.

Never describe how something looks unless a browser tool showed it in this session.
