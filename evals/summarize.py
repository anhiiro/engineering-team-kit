#!/usr/bin/env python3
"""Print one table from eval result.json files: score, turns, cost, duration, failed graders.

    python3 evals/summarize.py [RESULT_DIR_OR_JSON ...]    # default: the newest evals/results/*

Only fields the runner records are shown. Token counts are not in result.json, so they are
not reported; the tool-call count comes from the run's trace when that file still exists
("n/a" otherwise). Several runs of one case are averaged.

The budget column compares the average tool calls with `max_tool_calls` from evals/budgets.json:
`ok`, `OVER <max>`, or `n/a` (no budget for the case, or no trace to count).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def load(arg: Path) -> dict:
    p = arg / "result.json" if arg.is_dir() else arg
    return json.loads(p.read_text(encoding="utf-8"))


def budgets() -> dict[str, int]:
    p = Path(__file__).resolve().parent / "budgets.json"
    if not p.is_file():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    return {k: int(v["max_tool_calls"]) for k, v in data.items()
            if isinstance(v, dict) and isinstance(v.get("max_tool_calls"), int)}


def budget_cell(calls: float | None, limit: int | None) -> str:
    if calls is None or limit is None:
        return "n/a"
    return "ok" if calls <= limit else f"OVER {limit}"


def tool_calls(trace: str | None) -> int | None:
    if not trace or not Path(trace).is_file():
        return None
    n = 0
    for line in Path(trace).read_text(encoding="utf-8", errors="replace").splitlines():
        if '"tool_use"' in line:
            n += line.count('"type":"tool_use"') + line.count('"type": "tool_use"')
    return n


def rows(result: dict):
    for case in result.get("cases", []):
        for arm, runs in (case.get("arms") or {}).items():
            if arm != "with":
                continue
            ok = [r for r in runs if not r.get("error")]
            if not ok:
                yield case["name"], 0, None, None, None, None, None, ["no completed run"]
                continue
            failed = sorted({g["name"] for r in ok for g in r.get("graders", [])
                             if g.get("scored") and not g.get("passed")})
            calls = [tool_calls(r.get("tracePath")) for r in ok]
            calls = [c for c in calls if c is not None]
            yield (case["name"], len(ok),
                   sum(r.get("score", 0) for r in ok) / len(ok),
                   sum(r.get("turns", 0) for r in ok) / len(ok),
                   sum(r.get("costUsd", 0) + r.get("judgeCostUsd", 0) for r in ok) / len(ok),
                   sum(r.get("durationSeconds", 0) for r in ok) / len(ok),
                   (sum(calls) / len(calls)) if calls else None, failed)


def main(argv: list[str]) -> int:
    args = [Path(a) for a in argv] or sorted(Path(__file__).resolve().parent.glob("results/*"))[-1:]
    if not args:
        print("no results", file=sys.stderr)
        return 1
    limits = budgets()
    print("| case | runs | score | turns | tool calls | budget | cost $ | seconds | failed graders |")
    print("|---|---|---|---|---|---|---|---|---|")
    for a in args:
        res = load(a)
        ver = (res.get("suite", {}).get("plugins") or [{}])[0].get("version", "?")
        print(f"<!-- {a} plugin {ver} claude {res.get('claudeVersion', '?')} -->")
        for name, n, score, turns, cost, secs, calls, failed in rows(res):
            f = lambda v, fmt: "n/a" if v is None else format(v, fmt)
            print(f"| {name} | {n} | {f(score, '.2f')} | {f(turns, '.0f')} | {f(calls, '.0f')} | "
                  f"{budget_cell(calls, limits.get(name))} | "
                  f"{f(cost, '.2f')} | {f(secs, '.0f')} | {', '.join(failed) or 'none'} |")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
