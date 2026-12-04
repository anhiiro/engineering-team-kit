#!/usr/bin/env python3
"""Run ledger for ETK: create a run, check its gates, render the report.

    etk_run.py init "<task>" [--complexity tiny|standard|large] [--mode lean|full] [--risk auth,money,migration,security,data] [--kind build|fix|review|test|improve-ui|ship]
    etk_run.py check [--final] [RUN_DIR|gates.json]   # exit 1 if the ledger is inconsistent; --final also if still IN_PROGRESS
    etk_run.py close --outcome COMPLETE|INCOMPLETE|BLOCKED [--reason "why"] [RUN]   # set the final outcome
    etk_run.py render [RUN_DIR|gates.json]    # markdown summary for the final report
    etk_run.py stats [--json] [--last N]      # aggregate all runs: categories, ratchet candidates, trust
    etk_run.py latest                         # print the newest run dir
    etk_run.py exec G3 --type test [--weak] [--run RUN_DIR] -- <cmd>   # run <cmd>, record its real exit code
                                              # --weak: dry run, fake or inner call, not the real entry point
    etk_run.py phase <name> [RUN]             # move the run to a phase (intake ... done)
    etk_run.py ready [RUN]                    # exit 0 only if a release step may run now (else lists why)
    etk_run.py preflight --action push|pr [--data DIR] [RUN]   # run right before `git push` / `gh pr create`
                      # stops a default-branch push when the task or scope asked for a PR or no merge/push,
                      # unless an authorization with --target <branch> has the user's words allowing it
    etk_run.py authorize --action A --source S --quote "Q" [--question "asked"] [--target T] [--condition C]
                   [--data DIR] [RUN]
                      # a prompt/answer quote (not for commit), or the question it answers, names the action or
                      # target, else --quote-scope blanket
    etk_run.py act --action A [--target T] [--ref R] [--url U] [--command C] --exit N [--production]
                   [--repo DIR] [--data DIR] [--force-record] [RUN]   # --data is required for deploy/rollback;
                                              # --repo: a commit made in another repository
    etk_run.py skip --action pr|merge|tag|deploy [--target T] --reason "why" [RUN]
                      # an authorized step deliberately not done; COMPLETE needs it done or skipped
    etk_run.py decide --id ID [--level L0..L4 --question Q] [--options "a|b"] [--recommended R]
                      [--status S] [--answer-quote Q] [--changes scope|cycles] [--extend-cycles N]
                      [--source planner] [--tag security|behavior] [RUN]
    etk_run.py status [RUN]                   # phase, minutes spent, open findings, the command running now
    etk_run.py finding add|update|resolve --id F1 --severity S --location L --evidence E --expected X
                      --actual A --remediation R [--status S --resolution T --cycle N --source-review R1] [RUN]
    etk_run.py finding import --file F.json --source-review ROLE --cycle N [RUN]   # all or nothing
    etk_run.py ac set --id AC-1 [--text T] [--id AC-2 --text T2 ...] [--entry-point E] [--status open|partial|met|unmet] [RUN]
    etk_run.py gate set G2 [G5 G6 ...] --status PASS --evidence "what was checked" [--reason-code C] [--ref R] [RUN]
                                              # full mode: G2/G6 PASS need --ref S<n>, a recorded reviewer spawn
    etk_run.py command add G3 [G4] --type test --cmd "npm test" --exit 0 --tail "last output line" [--weak] [RUN]
                                              # a test run the Lead did directly (when `exec` isn't approved)
    etk_run.py command supersede G3 --index N --reason "why this record no longer counts" [RUN]
    etk_run.py baseline record --ref SHA --cmd "npm test" [--failed ID...] [--repo DIR] [RUN]   # runs nothing
    etk_run.py command baseline G4 --index N --failed ID... [--flaky ID --reason "why"] [--repo DIR] [--run RUN]
    etk_run.py spawn --role R --model M [--cycle N] [--agent-id ID] [--resumed] [RUN]
    etk_run.py note add --text "what happened" [RUN]
    etk_run.py followup add --text "work outside the agreed scope, for the user to decide" [RUN]
    etk_run.py init ... [--timebox 45m] [--scope "the user's words"]   # soft time limit; scope lock

Wherever a run directory is positional, `--run DIR` means the same.
Without a path, the newest run under `.etk/runs/` is used. Runs that git tracks, symlinks
and future-dated run names are never picked, and explicit paths must lie inside `.etk/runs/`.

The ledger (`.etk/runs/<id>/gates.json`) is the single source of truth for
gate status and findings. `check` is deliberately strict: it is the thing that
stops "all tests pass" from being claimed when nothing ran.

Standard library only.
"""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: msvcrt locks a byte of the lock file instead
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
import etk_profile  # noqa: E402  (same directory)

GATES = {
    "G1": "Requirements & acceptance criteria",
    "G2": "Architecture & code review",
    "G3": "Automated tests",
    "G4": "Regression",
    "G5": "UI/UX & accessibility",
    "G6": "Security & compatibility",
    "G7": "Release",
}
STATUSES = {"PASS", "FAIL", "BLOCKED", "NOT_RUN", "NOT_APPLICABLE"}
SEVERITIES = ["critical", "high", "medium", "low", "nit"]
FINDING_STATUSES = {"open", "fixed", "verified", "disputed", "accepted_risk", "wont_fix", "invalid"}
BLOCKING = {"critical", "high"}
OUTCOMES = {"COMPLETE", "INCOMPLETE", "BLOCKED", "IN_PROGRESS"}
STALE_MINUTES = 24 * 60  # an IN_PROGRESS run idle this long is reported as stale by `status`
# Gates that can only be NOT_APPLICABLE with a real reason, never skipped silently.
ALWAYS_APPLICABLE = {"G1"}
# Gates whose PASS must be backed by commands that actually ran.
COMMAND_BACKED = {"G3", "G4"}
# Gates that must be settled (not NOT_RUN) before a run of this kind is COMPLETE.
# review/test runs only own part of the picture; the rest may stay NOT_RUN.
CORE_GATES = set(GATES) - {"G7"}  # G7 (release) is owned only by ship runs
REQUIRED_BY_KIND = {
    "build": CORE_GATES,
    "fix": CORE_GATES,
    "improve-ui": CORE_GATES,
    "review": {"G2", "G6"},
    "test": {"G3", "G4"},
    # The orchestrated run: implement + review + test + release.
    "ship": set(GATES),
}
NEEDS_AC = {"build", "fix", "improve-ui", "ship"}
AC_MET = {"met", "pass"}
# The only honest reasons a code-changing run has no automated tests for the change.
G3_NA_REASONS = {"docs_only", "no_test_setup"}
FINDING_FIELDS = ["id", "severity", "location", "evidence", "expected", "actual", "remediation", "status"]
MIN_EVIDENCE = 12
LEDGER_VERSION = 2  # checks added after version 1 apply only to ledgers that say they are at least this
COMMAND_TYPES = {"test", "lint", "typecheck", "build", "runtime", "e2e", "static", "other"}
HARDENING_LAYERS = {"architecture", "static", "runtime", "test", "prose", "none"}
RUNTIME_TYPES = {"runtime", "e2e"}
REVIEWER_GATES = {"G2", "G6"}  # in full mode a version 2 PASS names the reviewer that was spawned
NEEDS_RUNTIME = {"build", "fix", "improve-ui", "ship"}
# Release bookkeeping (phase, authorizations, actions, decisions). Old ledgers have none of it.
PHASES = ["intake", "plan", "implement", "review", "test", "release", "deploy", "report", "done"]
RELEASE_ACTIONS = ["commit", "push", "pr", "merge", "tag", "deploy", "rollback"]
AUTH_SOURCES = {"prompt", "answer", "profile"}
PROFILE_OK = {"commit", "push", "pr"}            # a workflow profile may pre-authorize only these
NEEDS_USER_WORDS = {"merge", "tag", "deploy", "rollback"}  # need the user's own words (prompt/answer)
GATED_ACTIONS = {"commit", "push", "pr", "merge", "tag", "deploy"}  # not before the gates pass
OUTWARD_ACTIONS = GATED_ACTIONS - {"commit"}  # leave the machine: only from runs that build something (NEEDS_AC)
OWED_ACTIONS = ("pr", "merge", "tag", "deploy")  # asked for in the user's words: done or skipped before COMPLETE
# Whole words, where `-` and `_` count as part of a word: "prod" doesn't match "prod-eu" or "nonprod".
PROD_WORDS = re.compile(r"(?<![\w-])(production|prod|live)(?![\w-])", re.I)
# A negation earlier in the same clause ("don't deploy to prod", "không deploy live").
NEGATION = re.compile(r"(?<![\w-])(don['’]?t|do not|never|not|no|không|đừng)(?![\w-])", re.I)
# Words that name a release action in a user's quote, English or Vietnamese. Generous on purpose: a miss
# costs the user another question. `-`/`_` separate words here, so "auto-merge" names a merge.
ANY_RELEASE = r"releas(?:e|es|ed|ing)|ship(?:s|ped|ping)?|phát hành|phat hanh"
ACTION_WORDS = {action: re.compile(r"(?<![^\W_])(?:" + words + "|" + ANY_RELEASE + r")(?![^\W_])") for action, words in {
    "push": r"push(?:es|ed|ing)?|đẩy|day len|đưa lên|dua len|up lên|up len",
    "commit": r"commit(?:s|ted|ting)?",  # for an answer to a question; a commit quote needn't name it
    "pr": r"prs?|mrs?|(?:pull|merge)[ -]requests?",
    "merge": r"merg(?:e|es|ed|ing)|gộp|gop",
    "tag": r"tag(?:s|ged|ging)?|(?:gắn|đánh) thẻ",
    "deploy": r"(?:re)?deploy(?:s|ed|ing|ment)?|roll(?:s|ed|ing)?(?: (?:it|this|that))?[ -]?out|triển khai|trien khai",
    "rollback": r"roll(?:s|ed|ing)?(?: (?:it|this|that))?[ -]?back|revert(?:s|ed|ing)?|hoàn tác|hoan tac|khôi phục|khoi phuc|quay lui",
}.items()}
# The only answers a question can turn into permission: a plain yes, with punctuation or a polite particle.
YES = (r"(?:ok luôn|okay|oke|ok|yes|yep|y|sure|go ahead|do it|proceed|approved|có|co|ừ|uh|được|duoc|đồng ý|dong y|"
       r"làm đi|lam di|làm luôn(?: đi)?|lam luon(?: di)?|triển khai đi|trien khai di|dạ|da|vâng|vang|oki|okie|"
       r"yeah|yup|go|sounds good|lgtm)")
# A particle or a form of address may follow the yes ("ok em", "dạ anh"), not open the answer.
AFFIRMATIVE = re.compile(rf"{YES}(?:[\s.,!…]+(?:{YES}|nhé|nha|ạ|please|em|anh|chị|chi|bạn))*[\s.,!…]*")
# A task that asks for a pull request. Narrow: a verb that asks for one, or "as/via a PR", not any mention.
PR_ASK = re.compile(r"(?<![\w-])(?:(?P<verb>(?:open|create|raise|make|submit|send)(?: me| us)?(?: an?| the)?"
                    r"(?: new| draft)?(?: github| bitbucket)?|tạo|mở|tao|lên)|(?:as|via|through) an?|qua)"
                    r"(?: một| 1)? (?:pr|mr|(?:pull|merge)[ -]request)(?![\w-])"
                    r"(?! (?:template|button|page|form|bot|comment|description|title|list|view|check|workflow|endpoint|"
                    r"api|command|flow|feature|label|webhook|integration|script))")
# What may come before such a verb when it is the agent being told: not "the bot should" or "a button to".
TO_THE_AGENT = re.compile(r"(?:(?:^|\n)\s*(?:[-*] )?|[.;,:!?(–—>] *| - |"
                          r"(?<!\w)(?:and|then|also|please|pls|but|just|finally|và|rồi|thì|hãy|nhớ|xong|sau đó) +|"
                          r"(?<!\w)(?:(?:can|could|would) you|you (?:to|should|can|must)|giúp mình|cho mình|bạn|"
                          r"(?:when|once|after) (?:you(?: are|['’]re) )?(?:done|finished)) +)\Z")
# Earlier in the clause, these make it a description of a bug or a behaviour; "when you…" and "when done" don't.
DESCRIBES = re.compile(r"(?<!\w)(?:where|(?:when|if|khi|nếu)(?! (?:you|bạn|done|finished|xong)(?!\w)))(?!\w)")
# "don't push until tests pass" orders the steps; it forbids nothing.
UNTIL = r"(?:until|till|unless|before|khi chưa|trước khi|cho đến khi|đến khi)(?!\w)"
# Where a clause ends: punctuation, or a "then" ("no errors -> deploy prod", "không lỗi thì deploy prod").
CLAUSE_END = re.compile(r"[.;,!?\n]|->|→|=>|(?<![\w-])(?:then|thì)(?![\w-])", re.I)
# How far ahead `latest` accepts a run name (clock skew); discover.previous_run uses the same.
FUTURE_SLACK = dt.timedelta(days=1)
DECISION_LEVELS = {"L0", "L1", "L2", "L3", "L4"}
DECISION_STATUSES = {"pending", "approved", "autonomous", "superseded"}
MIN_QUOTE = 3
# lean: implement, one independent review (the Lead alone for a tiny change), real tests, report.
# full: ledger gates, a second security reviewer, QA/UX where they apply. Needs a risk tag or the user's say-so.
MODES = ["lean", "full"]
COMPLEXITIES = ["tiny", "standard", "large"]  # who does the work; independent of risk (which decides how hard it is checked)
MODE_ALIASES = {"small": "lean", "medium": "lean", "large": "full"}  # the old names still work
RISKS = ["auth", "money", "migration", "security", "data"]
RISK_WORDS = {
    "auth": re.compile(r"\b(auth\w*|login|log in|password\w*|oauth|sso|session|permission\w*|role|acl|csrf|jwt|token\w*)\b", re.I),
    "money": re.compile(r"\b(payment\w*|billing|invoice\w*|refund\w*|checkout|charge\w*|price|pricing|stripe|subscription\w*)\b", re.I),
    "migration": re.compile(r"\b(migration\w*|alter table|schema change|drop (table|column))\b", re.I),
    "security": re.compile(r"\b(security|vulnerab\w*|injection|xss|secret\w*|encrypt\w*|crypto\w*|cve)\b", re.I),
}
MAX_AUTONOMOUS = 5  # more guesses than this should have been one question to the user
RUN_NAME = re.compile(r"^(\d{8}-\d{6})-")
# Evidence that says nothing: "see review", "ok", "n/a", "done"... (short and without a command or a path).
PLACEHOLDER = re.compile(r"((see|xem)\b[^/:]{0,25}|n/?a|tbd|todo|ok|okay|done|pass(ed)?( all)?|same as above|"
                         r"looks? good|lgtm|verified|reviewed|all good|fine|\.+|-+)", re.I)
MAX_NOTE = 2000
TIMEBOX_WARN = 1.5  # past this many timeboxes `check` says so loudly
# A finding field that points somewhere else instead of saying it.
FIELD_PLACEHOLDER = re.compile(PLACEHOLDER.pattern + r"|(see|xem)\b[^/:]{0,40}\b(review|report)\b[^/:]{0,25}", re.I)
FINDING_TEXT = ("location", "expected", "actual", "remediation")
# What `finding import` accepts per entry: the reviewer's format. `accepted_by_user` is never a reviewer's to say.
IMPORT_KEYS = ("id", "severity", "category", "location", "evidence", "expected", "actual", "remediation", "status",
               "resolution", "parent_finding", "hardening")


# A git call that may not reach out: no lazy fetch of a partial clone's objects, so no ssh or remote helper.
OFFLINE = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
# Inherited variables that would make git read another repository than the directory it runs in.
GIT_LOCATION_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE")


LEDGER_DOC = Path(__file__).resolve().parent.parent / "docs" / "release-ledger.md"


def git_root() -> Path:
    try:
        out = subprocess.run([*etk_profile.GIT, "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        if out.returncode == 0:
            return Path(out.stdout.strip())
    except OSError:
        pass
    return Path.cwd()


def git_in(repo: str, *args: str) -> str | None:
    """stdout of a read-only, offline git call in `repo` (the ledger's repository when empty), or None."""
    env = {**os.environ, **OFFLINE}
    for name in GIT_LOCATION_ENV if repo else ():
        env.pop(name, None)
    try:
        out = subprocess.run([*etk_profile.GIT, "--no-pager", *args], cwd=repo or git_root(), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=5, env=env)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return out.stdout.rstrip("\n") if out.returncode == 0 else None


def repo_arg(raw: str | None) -> str:
    """The work tree `--repo` names, as its real top-level path; "" for none or the ledger's own."""
    if raw is None:
        return ""
    out = git_in(os.path.realpath(raw), "rev-parse", "--is-inside-work-tree", "--show-toplevel") \
        if raw.strip() and os.path.isdir(raw) else None
    inside, _, top = (out or "").partition("\n")
    if inside != "true" or not top:
        refuse(f"--repo {raw!r} is not a git work tree")
    top = os.path.realpath(top)
    return "" if top == os.path.realpath(git_root()) else top


def runs_dir() -> Path:
    return git_root() / ".etk" / "runs"


def refuse(msg: str):
    print(f"etk_run: {msg}", file=sys.stderr)
    sys.exit(2)


def tracked_under_etk(root: Path) -> set[str]:
    """Paths under .etk/ that git tracks. A committed ledger is someone else's claim, not this session's."""
    try:
        out = subprocess.run([*etk_profile.GIT, "ls-files", "-z", "--", ".etk"],
                             cwd=root, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return set()
    if out.returncode != 0:
        return set()
    return {x for x in out.stdout.decode("utf-8", "surrogateescape").split("\0") if x}


def symlink_problem(root: Path) -> str | None:
    for d in (root / ".etk", root / ".etk" / "runs"):
        if d.is_symlink():
            return f"{d} is a symlink; run ledgers must live in a real directory inside the repository"
        if d.exists() and not d.is_dir():
            return f"{d} is not a directory"
    return None


def runs_area_problem(root: Path) -> str | None:
    """Why `.etk/runs` can't be trusted to hold this session's ledgers, or None."""
    problem = symlink_problem(root)
    if problem:
        return problem
    tracked = sorted(tracked_under_etk(root))
    if tracked:
        return (f"git tracks {len(tracked)} file(s) under .etk/ (e.g. {tracked[0]}); run ledgers must stay "
                "local. Untrack them (`git rm -r --cached .etk`) and retry")
    return None


def is_tracked(path: Path, root: Path, tracked: set[str]) -> bool:
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return False
    return any(t == rel or t.startswith(rel + "/") for t in tracked)


def exclude_from_git(root: Path) -> None:
    """Keep run files out of `git status` without touching the tracked .gitignore."""
    try:
        out = subprocess.run([*etk_profile.GIT, "rev-parse", "--git-common-dir"], cwd=root,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
    except OSError:
        return
    if out.returncode != 0:  # not a git repo
        return
    common = Path(out.stdout.strip())
    excl = (common if common.is_absolute() else root / common) / "info" / "exclude"
    try:
        excl.parent.mkdir(parents=True, exist_ok=True)
        text = excl.read_text(encoding="utf-8") if excl.exists() else ""
        if ".etk/" not in text.split():
            excl.write_text(text + ("" if text.endswith("\n") or not text else "\n") + ".etk/\n", encoding="utf-8")
    except OSError:
        pass


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40] or "task"


def project_config(root: Path) -> dict:
    try:
        cfg = json.loads((root / ".claude" / "engineering-team.json").read_text(encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_timebox(raw: str) -> int:
    m = re.fullmatch(r"\s*(\d+)\s*(m|min|h|hr)?\s*", raw or "", re.I)
    if not m or int(m.group(1)) < 1:
        refuse(f"--timebox {raw!r}: use minutes or hours, like 45m, 2h or 90")
    n = int(m.group(1))
    return n * 60 if (m.group(2) or "m").lower() in {"h", "hr"} else n


def cmd_init(a) -> int:
    root = git_root()
    problem = runs_area_problem(root)
    if problem:
        refuse(f"init refused: {problem}")
    if a.max_cycles is None:
        a.max_cycles = project_config(root).get("max_cycles", 3)
    risks = [x.strip().lower() for x in (a.risk or "").split(",") if x.strip()]
    if risks == ["none"]:
        risks = []
    elif a.risk is None:  # a backstop: the task's own words already say it is security-sensitive
        risks = [tag for tag, words in RISK_WORDS.items() if words.search(a.task)]
        if risks:
            print(f"[etk] risk tags from the task text: {', '.join(risks)} -> full mode "
                  "(`--risk none` if that is wrong)", file=sys.stderr)
    unknown = [x for x in risks if x not in RISKS]
    if unknown:
        refuse(f"--risk {', '.join(unknown)}: use any of {', '.join(RISKS)}, or none")
    mode = MODE_ALIASES.get(a.mode, a.mode)
    if risks and mode == "lean":
        mode = "full"  # security-sensitive work gets the full gates; nobody has to remember to ask
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run = runs_dir() / f"{stamp}-{slug(a.task)}"
    runs_dir().mkdir(parents=True, exist_ok=True)
    for n in range(2, 100):
        try:
            run.mkdir()
            break
        except FileExistsError:
            run = runs_dir() / f"{stamp}-{slug(a.task)}-{n}"
    else:
        sys.exit(f"could not create a run directory under {runs_dir()}")
    exclude_from_git(root)
    ledger = {
        "ledger_version": LEDGER_VERSION,
        "task": a.task,
        "kind": a.kind,
        "mode": mode,
        "risk": risks,
        **({"complexity": a.complexity} if a.complexity else {}),
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "acceptance_criteria": [],
        "gates": {g: {"status": "NOT_RUN", "evidence": "", "commands": []} for g in GATES},
        "findings": [],
        "cycles": 0,
        "max_cycles": a.max_cycles,
        "outcome": "IN_PROGRESS",
        "notes": [],
        "phase": "intake",
        "phase_history": [{"phase": "intake", "at": now_iso(), "cycle": 0}],
        "authorizations": [],
        "actions": [],
        "decisions": [],
        "profile_hash": None,
        "in_scope": [x.strip() for x in (a.scope or []) if x.strip()],
        "followups": [],
        "last_seen": now_iso(),
    }
    if a.timebox:
        ledger["timebox_minutes"] = parse_timebox(a.timebox)
    (run / "gates.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(run)
    return 0


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def resolve(path: str | None) -> Path:
    root = git_root()
    if not path:
        problem = runs_area_problem(root)
        if problem:
            refuse(f"cannot pick the newest run: {problem}")
        latest = latest_run()
        if not latest:
            sys.exit("no ETK run found; run `etk_run.py init` first")
        return latest / "gates.json"
    p = Path(path)
    p = p / "gates.json" if p.is_dir() else p
    problem = symlink_problem(root)
    if problem:
        refuse(problem)
    rd = (root / ".etk" / "runs").resolve()
    real = p.resolve()
    if not real.is_relative_to(rd) or len(real.relative_to(rd).parts) < 2:  # <run>/gates.json at least
        refuse(f"{path} is not inside this repository's run directory {rd}")
    if is_tracked(real, root, tracked_under_etk(root)):
        refuse(f"{path} is tracked by git; a committed ledger is not this session's run")
    return p


def latest_run() -> Path | None:
    """Newest run this session could have created: a real, untracked, not future-dated run dir."""
    d = runs_dir()
    if not d.is_dir() or d.is_symlink():
        return None
    root = git_root()
    tracked = tracked_under_etk(root)
    limit = dt.datetime.now() + FUTURE_SLACK
    runs = []
    for x in d.iterdir():
        m = RUN_NAME.match(x.name)
        g = x / "gates.json"
        if not m or x.is_symlink() or not x.is_dir() or g.is_symlink() or not g.is_file():
            continue
        try:
            if dt.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S") > limit:
                continue
        except ValueError:
            continue
        if is_tracked(x, root, tracked):
            continue
        runs.append(x)
    return max(runs, default=None)


def warn_other_live_runs() -> None:
    """Release commands pick the newest run. With a second run still active, say which one was picked."""
    newest = latest_run()
    if newest is None:
        return
    live = []
    for g in runs_dir().glob("*/gates.json"):
        if g.parent == newest or g.is_symlink() or g.parent.is_symlink():
            continue
        try:
            led = json.loads(g.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(led, dict) and led.get("outcome") == "IN_PROGRESS":
            seen = minutes(_ts(led.get("last_seen")))
            if seen is not None and seen < STALE_MINUTES:
                live.append(g.parent.name)
    if live:
        print(f"[etk] using the newest run {newest.name}, but {', '.join(sorted(live))} is also active: "
              "pass the run directory if you meant that one", file=sys.stderr)


def is_v2(ledger: dict) -> bool:
    v = ledger.get("ledger_version")
    return type(v) is int and v >= 2


def baseline_applies(ledger: dict, gate: str) -> bool:
    return gate == "G4" and is_v2(ledger) and ("baseline" in ledger or "baselines" in ledger)


def baselines(ledger: dict) -> list:
    """Every recorded baseline: the `baselines` list, and the single `baseline` of ledgers written before it."""
    many = ledger.get("baselines", [])
    return ([ledger["baseline"]] if "baseline" in ledger else []) + (many if isinstance(many, list) else [many])


def command_words(cmd) -> list[str]:
    """A command line as its words, so `exec`'s quoting and a typed one compare equal."""
    try:
        return shlex.split(str(cmd or ""))
    except ValueError:
        return str(cmd or "").split()


def id_list(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def well_formed_baseline(base) -> bool:
    return isinstance(base, dict) and isinstance(base.get("cmd"), str) and id_list(base.get("failed")) \
        and isinstance(base.get("repo", ""), str)


def baseline_key(base: dict) -> tuple:
    return command_words(base["cmd"]), base.get("repo", "")


def baseline_problem(ledger: dict, c: dict) -> str | None:
    """Why no baseline excuses this failed command, or None when its own does: the one recorded for the same
    command line in the same repository (no `repo` on both means the ledger's)."""
    found = baselines(ledger)
    if not found or not all(map(well_formed_baseline, found)):
        return "the recorded baseline is malformed; record it again"
    failed, flaky = c.get("failed_ids"), c.get("flaky") or []
    if not failed or not id_list(failed) or not id_list(flaky):
        return "no failing ids are attached to it (`run command baseline G4 --index N --failed ID...`)"
    same = [b for b in found if command_words(b["cmd"]) == command_words(c.get("cmd"))]
    if not same:
        return "the baseline was taken with another command line, " + ", ".join(f"`{b['cmd']}`" for b in found)
    base = next((b for b in same if b.get("repo", "") == c.get("repo", "")), None)
    if base is None:
        where = ", ".join(b.get("repo") or "this repository" for b in same)
        return (f"the baseline for that command line is for {where}; say where this command ran "
                "(`run command baseline G4 --index N --failed ID... [--repo DIR]`) or record a baseline there")
    excused = set(base["failed"]) | set(flaky if str(c.get("flaky_reason") or "").strip() else [])
    new = [x for x in failed if x not in excused]
    if new:
        return f"failing outside the baseline: {', '.join(new[:5])}" + (f" (+{len(new) - 5})" if len(new) > 5 else "")
    return None


def is_solid(c) -> bool:
    """A live record that can carry a version 2 gate: not weak, and not appended by a command `exec` was running."""
    return isinstance(c, dict) and not is_superseded(c) and not c.get("weak") and c.get("recorded_by") != "nested-exec"


NO_SOLID_TEST = ("G3: PASS needs at least one command that is not weak (or appended during another `exec`): "
                 "run the real entry point and record it without --weak")


def warn_dry_run(cmd: str, weak: bool) -> None:
    if not weak and "--dry-run" in cmd:
        print("[etk] warning: a --dry-run command does not exercise the real thing; record it with --weak",
              file=sys.stderr)


def reviewed_gate_problem(ledger: dict, gate: str, ref) -> str | None:
    """Why this version 2 full-mode run may not pass G2 or G6 with `ref`, or None. A ref proves only that a
    spawn was recorded, not that the reviewer ran or what it concluded."""
    mode = str(ledger.get("mode"))
    if gate not in REVIEWER_GATES or not is_v2(ledger) or MODE_ALIASES.get(mode, mode) != "full":
        return None
    spawns = ledger.get("spawns") if isinstance(ledger.get("spawns"), list) else []
    spawn = next((x for x in spawns if isinstance(x, dict) and ref and x.get("id") == ref), None)
    if spawn is None or "review" not in str(spawn.get("role")).lower():
        got = "no --ref" if not ref else f"{ref} is no recorded spawn" if spawn is None \
            else f"{ref} is a {spawn.get('role')}, not a reviewer"
        return (f"{gate}: PASS in full mode needs `gate set {gate} --ref S<n>` naming a recorded reviewer spawn "
                f"({got}); record it with `run spawn`, again if an `exec` was running")
    # a review job changes no code, so there is nothing new to drive for real
    if gate == "G6" and ledger.get("kind") != "review" and "auth" in (ledger.get("risk") or []):
        gates = ledger.get("gates") if isinstance(ledger.get("gates"), dict) else {}
        if not any(is_solid(c) and c.get("exit_code") == 0 and c.get("type") in RUNTIME_TYPES
                   for g in gates.values() if isinstance(g, dict) for c in g.get("commands") or []):
            return ("G6: PASS on an auth change needs a runtime or e2e command that exited 0 and is not weak "
                    "(`etk.sh exec G6 --type runtime -- <cmd>`)")
    return None


def has_runtime_evidence(ledger: dict) -> bool:
    gates = ledger.get("gates")
    for gate in gates.values() if isinstance(gates, dict) else []:
        cmds = gate.get("commands") if isinstance(gate, dict) else None
        for c in cmds if isinstance(cmds, list) else []:
            if isinstance(c, dict) and isinstance(c.get("type"), str) and c["type"] in RUNTIME_TYPES \
                    and not c.get("weak"):
                return True
    return False


def runtime_verified(ledger: dict) -> bool:
    """What the runtime warning accepts: a runtime/e2e command, or a G5 that passed in a browser."""
    g5 = (ledger.get("gates") or {}).get("G5") if isinstance(ledger.get("gates"), dict) else None
    return has_runtime_evidence(ledger) or (isinstance(g5, dict) and g5.get("status") == "PASS")


def needs_runtime(ledger: dict) -> bool:
    return isinstance(ledger.get("kind"), str) and ledger["kind"] in NEEDS_RUNTIME \
        and isinstance(ledger.get("mode"), str) and ledger["mode"] in {"full", "medium", "large"}


def validate(ledger: dict, skip: frozenset = frozenset()) -> tuple[list[str], list[str]]:
    """`skip` names gates to leave out entirely (used to ask "would the gates allow a release?")."""
    try:
        return _validate(ledger, skip)
    except (TypeError, AttributeError, KeyError, ValueError) as exc:
        return [f"ledger has a malformed field ({type(exc).__name__}: {exc}); compare it with {LEDGER_DOC}"], []


def effective_max_cycles(ledger: dict):
    """max_cycles, raised by any extension the user approved."""
    cap = ledger.get("max_cycles", 3)
    for d in ledger.get("decisions", []) if isinstance(ledger.get("decisions"), list) else []:
        if isinstance(d, dict) and d.get("status") == "approved" and type(d.get("extends_max_cycles")) is int:
            cap = max(cap, d["extends_max_cycles"]) if isinstance(cap, int) else cap
    return cap


def _validate(ledger: dict, skip: frozenset = frozenset()) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    gates = ledger.get("gates") or {}
    outcome = ledger.get("outcome")
    if outcome not in OUTCOMES:
        errors.append(f"outcome must be one of {sorted(OUTCOMES)}, got {outcome!r}")

    if "ledger_version" in ledger and type(ledger["ledger_version"]) is not int:
        errors.append(f"ledger_version must be an integer, got {ledger['ledger_version']!r}")
    kind = ledger.get("kind", "build")
    if kind not in REQUIRED_BY_KIND:
        errors.append(f"kind must be one of {sorted(REQUIRED_BY_KIND)}, got {kind!r}")
    required = REQUIRED_BY_KIND.get(kind, CORE_GATES)
    acs = ledger.get("acceptance_criteria") or []
    if not isinstance(acs, list):
        errors.append("acceptance_criteria must be a list")
        acs = []
    if not acs:
        (errors if outcome == "COMPLETE" and kind in NEEDS_AC else warnings).append("acceptance_criteria is empty")
    for n, ac in enumerate(acs, 1):
        status = str(ac.get("status", "")).lower() if isinstance(ac, dict) else ""
        if outcome == "COMPLETE" and kind in NEEDS_AC and status not in AC_MET:
            label = ac.get("id", f"#{n}") if isinstance(ac, dict) else f"#{n}"
            errors.append(f"COMPLETE but acceptance criterion {label} is not marked met (status {status or 'missing'!r})")
    if not isinstance(gates, dict):
        errors.append("gates must be an object")
        gates = {}

    for g in GATES:
        gate = gates.get(g)
        if g in skip or (g == "G7" and g not in gates and g not in required):
            continue  # G7 arrived later: ledgers from before it (and non-release runs) may lack it
        if not isinstance(gate, dict):
            errors.append(f"{g}: missing")
            continue
        if not isinstance(gate.get("commands") or [], list):
            errors.append(f"{g}: commands must be a list")
            continue
        for c in gate.get("commands") or []:
            if isinstance(c, dict) and "type" in c and (not isinstance(c["type"], str) or c["type"] not in COMMAND_TYPES):
                errors.append(f"{g}: command `{c.get('cmd')}` type must be one of {sorted(COMMAND_TYPES)}, got {c['type']!r}")
        st = gate.get("status")
        ev = (gate.get("evidence") or "").strip()
        if st not in STATUSES:
            errors.append(f"{g}: invalid status {st!r}")
            continue
        if st != "NOT_RUN" and len(ev) < MIN_EVIDENCE:
            errors.append(f"{g}: status {st} needs evidence or a justification (got {ev!r})")
        if (g == "G2" and st == "PASS" and "complexity" in ledger and ledger.get("risk")
                and re.match(r"self[- ]?review", ev, re.I)):
            errors.append(f"G2: self-review is not enough for a run with risk tags ({', '.join(map(str, ledger['risk']))}): "
                          "an independent code-reviewer must read the diff, whatever its size")
        if st == "NOT_APPLICABLE" and (g in ALWAYS_APPLICABLE or (g == "G2" and kind in NEEDS_AC)):
            errors.append(f"{g}: cannot be NOT_APPLICABLE" + (f" for a {kind} run" if g == "G2" else ""))
        if st == "NOT_APPLICABLE" and g == "G3" and kind in NEEDS_AC and gate.get("reason_code") not in G3_NA_REASONS:
            errors.append(f"G3: NOT_APPLICABLE on a {kind} run needs reason_code {sorted(G3_NA_REASONS)}; "
                          "if tests exist but can't run, that's BLOCKED")
        if st == "PASS":
            why = reviewed_gate_problem(ledger, g, gate.get("ref"))
            if why:
                errors.append(why)
        if st == "PASS" and g in COMMAND_BACKED:
            cmds = [c for c in (gate.get("commands") or []) if not is_superseded(c)]
            hidden = [c for c in (gate.get("commands") or []) if is_superseded(c) and c.get("exit_code") != 0]
            if hidden:
                warnings.append(f"{g}: {len(hidden)} failing command(s) were superseded; reasons: "
                                + "; ".join(str(c.get("superseded_reason", ""))[:60] for c in hidden))
            if not cmds:
                errors.append(f"{g}: PASS without any recorded command — tests that did not run cannot pass")
            elif g == "G3" and is_v2(ledger) and not any(map(is_solid, cmds)):
                errors.append(NO_SOLID_TEST)
            for c in cmds:
                if isinstance(c, dict) and c.get("cmd") and c.get("recorded_by") != "exec":
                    warnings.append(f"{g}: `{c.get('cmd')}` was not recorded by `etk_run.py exec`; "
                                    "its exit code is self-reported")
                if not isinstance(c, dict) or not c.get("cmd"):
                    errors.append(f"{g}: each command needs a 'cmd'")
                elif type(c.get("exit_code")) is not int:
                    errors.append(f"{g}: `{c.get('cmd')}` exit_code must be an integer, got {c.get('exit_code')!r}")
                elif c.get("exit_code") != 0 and baseline_applies(ledger, g):
                    why = baseline_problem(ledger, c)
                    if why:
                        errors.append(f"{g}: PASS but `{c.get('cmd')}` has exit_code {c.get('exit_code')}: {why}")
                    else:
                        warnings.append(f"{g}: `{c.get('cmd')}` exit {c.get('exit_code')} accepted against the "
                                        "baseline; its failing ids are self-reported")
                elif c.get("exit_code") != 0:
                    # G4 only: a red suite can still mean "no regression" if every failure is
                    # proven to fail on the base commit too. Both lists must be spelled out.
                    proven = (g == "G4" and c.get("pre_existing_failures")
                              and len(str(c.get("baseline_evidence", "")).strip()) >= MIN_EVIDENCE)
                    if not proven:
                        errors.append(f"{g}: PASS but `{c.get('cmd')}` has exit_code {c.get('exit_code')!r}"
                                      + (" (for G4, list pre_existing_failures + baseline_evidence)" if g == "G4" else ""))

    ids = set()
    findings = ledger.get("findings") or []
    if not isinstance(findings, list):
        errors.append("findings must be a list")
        findings = []
    bad = [f for f in findings if not isinstance(f, dict)]
    if bad:
        errors.append(f"findings must be objects, got {bad[:2]!r}")
    findings = [f for f in findings if isinstance(f, dict)]
    for f in findings:
        fid = f.get("id", "?")
        missing = [k for k in FINDING_FIELDS if not str(f.get(k, "")).strip()]
        if missing:
            errors.append(f"finding {fid}: missing {', '.join(missing)}")
        if fid in ids:
            errors.append(f"finding {fid}: duplicate id")
        ids.add(fid)
        if f.get("severity") not in SEVERITIES:
            errors.append(f"finding {fid}: severity must be one of {SEVERITIES}")
        if f.get("status") not in FINDING_STATUSES:
            errors.append(f"finding {fid}: status must be one of {sorted(FINDING_STATUSES)}")
        if "category" in f and not isinstance(f["category"], str):
            errors.append(f"finding {fid}: category must be a string")
        if "hardening" in f:
            h = f["hardening"]
            if not isinstance(h, dict) or not isinstance(h.get("layer"), str) or h["layer"] not in HARDENING_LAYERS:
                errors.append(f"finding {fid}: hardening.layer must be one of {sorted(HARDENING_LAYERS)}")
            elif not isinstance(h.get("proposal"), str) or not h["proposal"].strip():
                errors.append(f"finding {fid}: hardening.proposal must be a non-empty string")
        if f.get("status") in {"disputed", "accepted_risk", "wont_fix", "invalid"} \
                and not str(f.get("resolution") or f.get("reason") or "").strip():  # `reason` is an alias
            errors.append(f"finding {fid}: status {f.get('status')} needs a 'resolution' explaining why")

    tb = ledger.get("timebox_minutes")
    created = _ts(ledger.get("created"))
    if type(tb) is int and tb > 0 and created and outcome == "IN_PROGRESS":
        spent = (dt.datetime.now() - created).total_seconds() / 60
        if spent > tb * TIMEBOX_WARN:
            warnings.append(f"run is {round(spent)} min old, past {TIMEBOX_WARN}x its {tb} min timebox: "
                            "tell the user where it stands before going on")
        elif spent > tb:
            warnings.append(f"run is {round(spent)} min old, past its {tb} min timebox")
    late = ledger.get("phase") in ("review", "test", "release", "deploy", "report", "done")
    gate_states = [g.get("status") for g in (ledger.get("gates") or {}).values() if isinstance(g, dict)] \
        if isinstance(ledger.get("gates"), dict) else []
    if late and gate_states and all(st == "NOT_RUN" for st in gate_states):
        warnings.append(f"phase is {ledger.get('phase')} but every gate is NOT_RUN: the ledger is behind the work; "
                        "record ACs, findings and gates as they happen (`run ac set`, `run finding add`, `run gate set`)")
    guesses = [d for d in (ledger.get("decisions") if isinstance(ledger.get("decisions"), list) else [])
               if isinstance(d, dict) and d.get("status") == "autonomous"]
    if len(guesses) > MAX_AUTONOMOUS:
        warnings.append(f"{len(guesses)} autonomous decisions (more than {MAX_AUTONOMOUS}): the user should have "
                        "been asked once, up front, instead")
    for d in ledger.get("decisions", []) if isinstance(ledger.get("decisions"), list) else []:
        if isinstance(d, dict) and d.get("changes") and d.get("status") == "autonomous":
            errors.append(f"decision {d.get('id')} changes the {d.get('changes')} but is autonomous: "
                          "the user decides scope and cycle limits")
    cycles, max_cycles = ledger.get("cycles", 0), effective_max_cycles(ledger)
    if isinstance(cycles, int) and isinstance(max_cycles, int) and cycles > max_cycles:
        warnings.append(f"{cycles} remediation cycles exceeds max_cycles={max_cycles}; this should have been escalated")

    if outcome == "COMPLETE" and needs_runtime(ledger) and not runtime_verified(ledger):
        warnings.append("no runtime verification recorded (tests prove code; running it proves the feature) — "
                        "add a command with type runtime/e2e if the change is user-visible")

    validate_release(ledger, kind, outcome, gates, skip, errors)
    for au in ledger.get("authorizations", []) if isinstance(ledger.get("authorizations"), list) else []:
        if isinstance(au, dict) and au.get("retroactive") is True:
            warnings.append(f"authorization for {au.get('action')} was recorded after the step it covers "
                            "(--retroactive); its quote is the user's earlier words, not checked")

    if outcome == "COMPLETE":
        for g in GATES:
            if g in skip:
                continue
            gate = gates.get(g)
            st = gate.get("status") if isinstance(gate, dict) else None
            if st in {"FAIL", "BLOCKED"} or (st == "NOT_RUN" and g in required):
                errors.append(f"COMPLETE but {g} is {st}")
        for f in findings:
            # A report-only review ends with its mediums listed as open; fix/build runs must settle them.
            if f.get("severity") == "medium" and f.get("status") in {"open", "disputed"} and kind != "review":
                errors.append(f"COMPLETE but medium finding {f.get('id')} is {f.get('status')} (fix it or record why not)")
            if f.get("severity") in BLOCKING:
                if f.get("status") in {"open", "disputed"}:
                    errors.append(f"COMPLETE but {f.get('severity')} finding {f.get('id')} is {f.get('status')}")
                elif f.get("status") == "fixed":
                    errors.append(f"COMPLETE but {f.get('severity')} finding {f.get('id')} is fixed and not independently verified")
                elif f.get("status") in {"accepted_risk", "wont_fix"} and f.get("accepted_by_user") is not True:
                    errors.append(f"COMPLETE but {f.get('severity')} finding {f.get('id')} is {f.get('status')} "
                                  "without accepted_by_user: true (only the user can accept that)")
    return errors, warnings


def _list_of_dicts(ledger: dict, key: str, errors: list[str]) -> list[dict]:
    items = ledger.get(key)
    if items is None:
        return []
    if not isinstance(items, list):
        errors.append(f"{key} must be a list")
        return []
    bad = [x for x in items if not isinstance(x, dict)]
    if bad:
        errors.append(f"{key} must be objects, got {bad[:2]!r}")
    return [x for x in items if isinstance(x, dict)]


def _ts(v) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None
    return t.replace(tzinfo=None) if t else None


def _text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def word(name: str) -> re.Pattern:
    """`name` as a whole word; `-`/`_` are word characters, so "web" doesn't match "web-staging"."""
    return re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", re.I)


def fold(text: str) -> str:
    """For matching words: Vietnamese typed composed (NFC) and decomposed (NFD) compare equal."""
    return unicodedata.normalize("NFC", text).casefold()


def target_patterns(target: str) -> list:
    """What names `target` in a quote: the target itself, or prod/live for a production one."""
    t = fold(target.strip())
    names = [word(x) for x in {t, norm_target(t, "push")} - {""}] if t else []
    return names + ([PROD_WORDS] if PROD_WORDS.search(t) else [])


def quote_names(quote: str, action: str, target: str) -> bool:
    """The user's words say which step they allow: they name the action or its target."""
    return any(p.search(fold(quote)) for p in [ACTION_WORDS[action], *target_patterns(target)])


def quote_affirms(quote: str, action: str, target: str) -> bool:
    """The words name the step and don't negate it: "use a branch, not main" names `main` only to refuse it."""
    q, targets = fold(quote), target_patterns(target)
    if any(p.search(q) and not affirms(q, p) for p in targets):
        return False
    return any(affirms(q, p) for p in [ACTION_WORDS[action], *targets])


def says_yes(quote: str) -> bool:
    return bool(AFFIRMATIVE.fullmatch(fold(quote).strip()))


def affirms(quote: str, pattern: re.Pattern) -> bool:
    """`pattern` occurs in `quote` with no negation in its clause, before or after it ("don't touch
    prod" and "prod: no" don't count). Clauses end at punctuation, `then`/`thì` and arrows."""
    for m in pattern.finditer(quote):
        before = CLAUSE_END.split(quote[:m.start()])[-1]
        # After the match only . ; , ! and newlines end the clause: "prod: don't", "web-eu? no",
        # "production thì không".
        after = re.split(r"[.;,!\n]", quote[m.end():])[0]
        if not NEGATION.search(before) and not NEGATION.search(after):
            return True
    return False


def no_direct_push(branches: set) -> re.Pattern:
    """"don't merge" / "no push to <default branch>": the verb ends the clause or names a default branch, so
    "don't merge the two lists" and "no merge conflicts" don't count, nor does a ban that only lasts until
    a condition holds."""
    default = "|".join(sorted({re.escape(fold(b)) for b in branches} | {"main", "master", "default branch",
                                                                        "nhánh chính", "nhánh mặc định"}))
    direct, to = r"(?:directly|straight|thẳng|trực tiếp)", r"(?:in)?to|onto|on|vào|vao|lên|len"
    return re.compile(
        r"(?<![\w-])(?:no|don['’]?t|do not|never|without|không|khong|đừng)(?: được| duoc)? "
        r"(?:merg(?:e|ing)|push(?:ing)?|gộp|gop|đẩy)"
        r"(?: it| this| anything| yet| the (?:pr|mr|pull request|merge request))*"
        rf"(?:(?:(?: {direct})? (?:{to})| {direct}(?: (?:{to}))?)(?: the)? (?:{default})(?![\w/-])"
        rf"(?!(?: branch)?,? {UNTIL})"
        rf"|(?: {direct})?(?!,? {UNTIL})(?= ?(?:$|[.;,!?/)\n]| (?:and|but|nhé|nha)(?!\w))))")


def asks_for_pr(text: str, m: re.Match) -> bool:
    """This mention of a PR tells the agent to deliver one: not negated, not part of describing a behaviour,
    and a verb like "open" is addressed to the agent."""
    clause = CLAUSE_END.split(text[:m.start()])[-1]
    if NEGATION.search(clause) or DESCRIBES.search(clause):
        return False
    return not m.group("verb") or bool(TO_THE_AGENT.search(text[:m.start()]))


def asks_off_default(texts: list, branches: set) -> str | None:
    """The words in the task or scope that ask for a PR, or for no merge or push to the default branch."""
    forbids = no_direct_push(branches)
    for text in texts:
        t = fold(text)
        m = forbids.search(t) or next((m for m in PR_ASK.finditer(t) if asks_for_pr(t, m)), None)
        if m:
            return m.group().strip()
    return None


def default_branches(raw_data: str | None) -> set:
    """What origin/HEAD and the profile call the default branch; main or master when neither says."""
    names = set()
    if raw_data:
        named = etk_profile.get(load_profile(raw_data)[0], "branches.default")
        if isinstance(named, str) and named.strip():
            names.add(norm_target(named, "push"))
    try:
        head = subprocess.run([*etk_profile.GIT, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
                              cwd=git_root(), capture_output=True, timeout=5, env={**os.environ, **OFFLINE})
        if head.returncode == 0:
            names.add(norm_target(head.stdout.decode("utf-8", "surrogateescape"), "push"))
    except (OSError, subprocess.SubprocessError):
        pass  # no origin/HEAD here
    return names - {""} or {"main", "master"}


def clears_default_push(au: dict, branch: str, branches: set) -> bool:
    """The user's words allow pushing the default branch although the run asked otherwise: recorded for
    that target, not as a blanket quote, in a quote that doesn't itself ask for a PR or no merge or push.
    The request has to name the push and the branch; an answer names the branch or the push, or says yes to
    a question that names the branch."""
    if au.get("source") not in {"prompt", "answer"} or au.get("quote_scope") or not au.get("target") \
            or not same_target(str(au["target"]), branch, "push"):
        return False
    quote, name = fold(_text(au.get("quote"))), word(fold(branch))
    if asks_off_default([quote], branches):
        return False
    if au["source"] == "prompt":
        return affirms(quote, name) and affirms(quote, ACTION_WORDS["push"])
    asked = bool(name.search(fold(_text(au.get("question")))))
    return quote_affirms(quote, "push", branch) or (says_yes(quote) and asked)


def default_push_problem(led: dict, raw_data: str | None) -> str | None:
    """Why a push may not go to the default branch: the run asked for a PR or for no such push, and no
    authorization records the user's words allowing this branch to be pushed."""
    pushes = [x for x in ledger_list(led, "authorizations") if isinstance(x, dict) and x.get("action") == "push"]
    # the checked-out branch is what a plain push sends; the latest authorization may name another
    going = [norm_target("", "push")] + [norm_target(str(x["target"]), "push") for x in pushes[-1:] if x.get("target")]
    branches = default_branches(raw_data)
    branch = next((b for b in going if b in branches), None)
    if branch is None:
        return None
    scope = led.get("in_scope") if isinstance(led.get("in_scope"), list) else []
    asked = asks_off_default([x for x in [led.get("task"), *scope] if isinstance(x, str)], branches)
    if not asked or any(clears_default_push(x, branch, branches) for x in pushes):
        return None
    return (f"the task or scope says \"{asked}\", but this would push the default branch `{branch}` directly. "
            f"Push a feature branch and open the PR, or ask the user. If they say to push `{branch}`, record "
            f"their answer: `authorize --action push --source answer --target {branch} --question \"<what you asked, "
            f"naming {branch}>\" --quote \"<their words>\"` (without --quote-scope)")


def unfulfilled_steps(auths: list, acts: list, skips: list) -> list[tuple[str, str, dict]]:
    """(action, target, authorization) for each pr, merge, tag or deploy the user's own words authorized that
    neither succeeded nor was skipped since it was granted. A permission without a target is met by any target's
    success, but only by a skip without one. A profile's `auto` is standing permission, not a request, so it obliges nothing."""
    out, seen = {}, Counter()
    for au in auths:
        action, target = au.get("action"), _text(au.get("target"))
        nth = seen[str(action)]  # a skip records how many it saw: timestamps only resolve to a second
        seen[str(action)] += 1
        if action not in OWED_ACTIONS or au.get("source") == "profile":
            continue
        granted = _ts(au.get("granted_at"))
        since = lambda x: not (granted and _ts(x.get("at")) and granted > _ts(x.get("at")))  # not older than this ask
        done = any(x.get("action") == action and type(x.get("exit")) is int and x["exit"] == 0
                   and (not target or _text(x.get("target")) != "" and same_target(target, _text(x["target"]), action))
                   and since(x) for x in acts)
        skipped = any(x.get("action") == action and bool(_text(x.get("target"))) == bool(target)
                      and (not target or same_target(target, _text(x.get("target")), action))
                      and since(x) and not (type(x.get("seen")) is int and nth >= x["seen"]) for x in skips)
        if not done and not skipped:
            out.setdefault((action, target.lower()), (action, target, au))
    return list(out.values())


def unfulfilled_message(action: str, target: str, au: dict) -> str:
    aim = f" --target {shlex.quote(target)}" if target else ""
    needs = {"pr": " --url U --base B", "deploy": " --data DIR" + ("" if target else " --target <name>")}
    return (f"{action}{' ' + target if target else ''} was authorized ({au.get('source')}: "
            f"{_text(au.get('quote'))[:60]!r}) but no successful {action} is recorded for it. If it happened, record it "
            f"(`run act --action {action}{aim}{needs.get(action, '')} --exit 0`); if it was deliberately not done, "
            f"`run skip --action {action}{aim} --reason \"why\"`; otherwise close INCOMPLETE or BLOCKED")


def validate_release(ledger: dict, kind, outcome, gates: dict, skip: frozenset, errors: list[str]) -> None:
    """Phase, authorizations, actions, decisions and G7. Absent fields (old ledgers) are fine."""
    if "phase" in ledger and ledger["phase"] not in PHASES:
        errors.append(f"phase must be one of {PHASES}, got {ledger['phase']!r}")
    for h in _list_of_dicts(ledger, "phase_history", errors):
        if h.get("phase") not in PHASES or not isinstance(h.get("at"), str):
            errors.append(f"phase_history entries need a phase from {PHASES} and an 'at' timestamp, got {h!r}")

    auths = []
    for n, au in enumerate(_list_of_dicts(ledger, "authorizations", errors), 1):
        act, src = au.get("action"), au.get("source")
        label = f"authorization #{n} ({act})"
        if act not in RELEASE_ACTIONS:
            errors.append(f"authorization #{n}: action must be one of {RELEASE_ACTIONS}, got {act!r}")
            continue
        if src not in AUTH_SOURCES:
            errors.append(f"{label}: source must be one of {sorted(AUTH_SOURCES)}, got {src!r}")
            continue
        if src == "profile" and act not in PROFILE_OK:
            errors.append(f"{label}: a workflow profile can only authorize {sorted(PROFILE_OK)}; "
                          f"{act} needs the user's own words (source prompt or answer)")
            continue
        if src == "profile" and not _text(au.get("profile_hash")):
            errors.append(f"{label}: source profile without the profile's hash (record it with "
                          "`authorize --source profile --data DIR`, which checks the profile says auto)")
            continue
        answered = src == "answer" and _text(au.get("question")) and _text(au.get("quote"))  # "ok" says enough
        if src != "profile" and not answered and len(_text(au.get("quote"))) < MIN_QUOTE:
            errors.append(f"{label}: source {src} needs the user's verbatim words in 'quote'")
            continue
        if au.get("target") is not None and not isinstance(au.get("target"), str):
            errors.append(f"{label}: target must be a string")
            continue
        auths.append(au)

    acts = _list_of_dicts(ledger, "actions", errors)
    failed, succeeded = [], []
    for n, ac in enumerate(acts, 1):
        act, target = ac.get("action"), _text(ac.get("target"))
        label = f"action #{n} ({act}{' ' + target if target else ''})"
        if act not in RELEASE_ACTIONS:
            errors.append(f"action #{n}: action must be one of {RELEASE_ACTIONS}, got {act!r}")
            continue
        if type(ac.get("exit")) is not int:
            errors.append(f"{label}: exit must be an integer, got {ac.get('exit')!r}")
            continue
        if type(ac.get("gates_ok")) is not bool or type(ac.get("production", False)) is not bool:
            errors.append(f"{label}: gates_ok/production must be true or false (record actions with `act`)")
            continue
        if ac.get("target") is not None and not isinstance(ac.get("target"), str):
            errors.append(f"{label}: target must be a string")
            continue
        if ac["exit"] != 0:
            failed.append((n, (act, target.lower(), _text(ac.get("repo"))), label + f" exited {ac['exit']}"))
        else:
            succeeded.append((n, (act, target.lower(), _text(ac.get("repo")))))
        if "binding_ok" in ac and type(ac["binding_ok"]) is not bool:
            errors.append(f"{label}: binding_ok must be true or false (record actions with `act`)")
            continue
        if ac.get("binding_ok") is False:
            errors.append(f"{label}: the profile's binding had moved when it was recorded (checkout, URLs or "
                          "git push settings differ from what the profile authorized, or `act` had no --data to check)")
        if act in GATED_ACTIONS and not ac["gates_ok"]:
            errors.append(f"{label}: released before the gates passed (gates_ok false when it ran)")
        if act in OUTWARD_ACTIONS and kind not in NEEDS_AC:
            errors.append(f"{label}: a {kind} run can't release; push, PR, merge, tag and deploy belong to "
                          f"{'/'.join(sorted(NEEDS_AC))} runs")
        at = _ts(ac.get("at"))
        match = [au for au in auths if au["action"] == act
                 and covers_target(_text(au.get("target")), target, act, _text(ac.get("repo")))
                 and not (at and _ts(au.get("granted_at")) and _ts(au.get("granted_at")) > at)]
        if not match:
            errors.append(f"{label}: no authorization for it (record the user's permission with `authorize` first)")
            continue
        if act in NEEDS_USER_WORDS:
            match = [au for au in match if au["source"] in {"prompt", "answer"}]
            if not match:
                errors.append(f"{label}: needs the user's own words (authorization source prompt or answer), "
                              "a workflow profile is not enough")
                continue
        if act in {"deploy", "rollback"} and not target:
            errors.append(f"{label}: a {act} needs its target's name")
            continue
        if act in {"deploy", "rollback"} and (ac.get("production") or PROD_WORDS.search(target)):
            named = [au for au in match if target and _text(au.get("target")).lower() == target.lower()]
            if not named:
                errors.append(f"{label}: production {act} needs an authorization for exactly this target "
                              f"(`authorize --action {act} --target {target or '<name>'}`), not a blanket one")
                continue
            if not any(affirms(_text(au.get("quote")), PROD_WORDS) or affirms(_text(au.get("quote")), word(target))
                       for au in named):
                errors.append(f"{label}: production {act}, but no authorization quote names the target "
                              "or says production/prod/live")
    # A failed step that a later run of the same action on the same target (and repository) got through is settled.
    failed = [msg for n, step, msg in failed if not any(m > n and done == step for m, done in succeeded)]
    if outcome == "COMPLETE":
        errors.extend(f"COMPLETE but {f}" for f in failed)

    if is_v2(ledger):
        skips = []
        for n, sk in enumerate(_list_of_dicts(ledger, "skipped", errors), 1):
            if sk.get("action") not in OWED_ACTIONS or not isinstance(sk.get("target", ""), str) \
                    or len(_text(sk.get("reason"))) < MIN_EVIDENCE:
                errors.append(f"skipped #{n}: needs an action from {', '.join(OWED_ACTIONS)}, a string target and a "
                              "reason (record it with `run skip`)")
                continue
            skips.append(sk)
        if outcome == "COMPLETE":
            errors.extend(f"COMPLETE but {unfulfilled_message(*x)}" for x in unfulfilled_steps(auths, acts, skips))

    seen = set()
    for d in _list_of_dicts(ledger, "decisions", errors):
        did = d.get("id")
        if not isinstance(did, str) or not did.strip():
            errors.append(f"decision {d!r}: needs an id")
            continue
        if did in seen:
            errors.append(f"decision {did}: duplicate id")
        seen.add(did)
        if d.get("level") not in DECISION_LEVELS or d.get("status") not in DECISION_STATUSES:
            errors.append(f"decision {did}: level must be one of {sorted(DECISION_LEVELS)} and status one of "
                          f"{sorted(DECISION_STATUSES)}")
            continue
        if not _text(d.get("question")):
            errors.append(f"decision {did}: needs a question")
        if d["level"] == "L4" and d["status"] == "autonomous":
            errors.append(f"decision {did}: L4 can't be autonomous (only the user can settle it)")
        if d["level"] == "L4" and d["status"] != "pending" and len(_text(d.get("answer_quote"))) < MIN_QUOTE:
            errors.append(f"decision {did}: a settled L4 needs the user's verbatim words in 'answer_quote'")
        if outcome == "COMPLETE" and d["level"] == "L4" and d["status"] == "pending":
            errors.append(f"COMPLETE but L4 decision {did} is still pending (only the user can settle it)")

    g7 = gates.get("G7") if "G7" not in skip else None
    st = g7.get("status") if isinstance(g7, dict) else None
    if st == "PASS" and failed:
        errors.append(f"G7: PASS but {failed[0]}; that's FAIL")
    if st == "PASS" and kind == "ship" and not acts:
        errors.append("G7: PASS without any recorded release action (record each one with `act`)")
    if st == "NOT_APPLICABLE" and acts:
        errors.append(f"G7: NOT_APPLICABLE but {len(acts)} release action(s) were recorded")


def release_blockers(ledger: dict) -> list[str]:
    """What stops a release step right now: the run could not be COMPLETE on the gates other than G7.
    That means every required gate but G7 is PASS or a justified NOT_APPLICABLE, every AC is met,
    no medium+ finding is open or disputed and no high/critical one is unverified."""
    if not isinstance(ledger, dict):
        return ["the ledger is not a JSON object"]
    probe = json.loads(json.dumps(ledger))
    probe.update(outcome="COMPLETE", authorizations=[], actions=[], decisions=[])
    if isinstance(probe.get("gates"), dict):
        probe["gates"].pop("G7", None)
    errors, _ = validate(probe, skip=frozenset({"G7"}))
    return [e.removeprefix("COMPLETE but ") for e in errors] + self_reported_only(ledger)


def self_reported_only(ledger: dict) -> list[str]:
    """G3/G4 passes that rest on `run command add`. Good enough to finish a run, not to release it: nothing
    but the Lead's word says those commands ran. Each one needs the same command recorded by `exec`."""
    out = []
    gates = ledger.get("gates") if isinstance(ledger.get("gates"), dict) else {}
    measured = {same_command(c.get("cmd")) for gate in gates.values() if isinstance(gate, dict)
                for c in gate.get("commands") or []
                if isinstance(c, dict) and c.get("recorded_by") == "exec" and not is_superseded(c)
                and c.get("exit_code") == 0}
    for g in sorted(COMMAND_BACKED):
        gate = gates.get(g)
        if not isinstance(gate, dict) or gate.get("status") != "PASS":
            continue
        claimed = [str(c.get("cmd")) for c in gate.get("commands") or [] if isinstance(c, dict)
                   and not is_superseded(c) and c.get("recorded_by") == "lead" and same_command(c.get("cmd")) not in measured]
        if claimed:
            out.append(f"{g}: only self-reported (`run command add`): {'; '.join(f'`{x}`' for x in claimed[:3])}. "
                       f"A release needs each one recorded by `etk.sh exec {g} --type test -- <cmd>`")
    return out


def same_command(cmd) -> str:
    return " ".join(str(cmd or "").split())


def load(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        sys.exit(f"not found: {p}")
    except ValueError as e:
        sys.exit(f"{p}: invalid JSON: {e}")


# What a long `exec` keeps from an etk command that rewrote the ledger meanwhile. Never authorizations,
# actions, decisions, gates or findings: a command could forge the digest log that vouches for the file.
BENIGN_FIELDS = ("phase", "phase_history", "cycles", "notes", "last_seen")


def benign_value(key: str, v) -> bool:
    """A field copied from a ledger version a command could have forged must at least be well-formed."""
    if key == "phase":
        return v in PHASES
    if key == "last_seen":
        return isinstance(v, str) and _ts(v) is not None
    if key == "cycles":
        return type(v) is int and 0 <= v <= 100
    if key == "phase_history":
        return (isinstance(v, list) and len(v) <= 500 and
                all(isinstance(h, dict) and h.get("phase") in PHASES and isinstance(h.get("at"), str) for h in v))
    if key == "notes":
        return isinstance(v, list) and len(v) <= 500 and all(isinstance(n, str) and len(n) <= MAX_NOTE for n in v)
    return False


def is_superseded(c) -> bool:
    return isinstance(c, dict) and c.get("superseded") is True


def program_name(word: str) -> str:
    """The program a command word names. On Windows `C:\\Git\\bin\\BASH.exe` and `bash` are one program."""
    name = re.split(r"[\\/]", word)[-1]
    if os.name == "nt":
        name = name.lower()
        stem, ext = os.path.splitext(name)
        if ext in (".exe", ".com", ".cmd", ".bat"):
            name = stem
    return name


def with_pipefail(cmd: list[str]) -> list[str]:
    """`sh|bash|zsh -c '<script>'` runs with pipefail, so `a | tail -1` reports a's failure, not tail's."""
    if len(cmd) >= 3 and program_name(cmd[0]) in ("sh", "bash", "zsh", "dash") and cmd[1] == "-c":
        if program_name(cmd[0]) in ("bash", "zsh"):
            pre = "set -o pipefail; "
        else:
            pre = "(set -o pipefail) 2>/dev/null && set -o pipefail; "
        return [cmd[0], "-c", pre + cmd[2], *cmd[3:]]
    return cmd


def write_marker(marker: Path, data: dict) -> None:
    """Tell `status` a command is running. Never written through a symlink a command planted."""
    try:
        marker.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(data))
    except OSError:
        pass


def read_marker(marker: Path) -> dict | None:
    """The running-command marker if it is a small regular file naming a real gate and a live pid."""
    try:
        if not stat.S_ISREG(os.lstat(marker).st_mode):
            return None
        with open(marker, "rb") as f:
            data = json.loads(f.read(2048).decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("gate") not in GATES or _ts(data.get("started")) is None:
        return None
    pid = data.get("pid")
    if type(pid) is int and not pid_alive(pid):
        return None
    data["cmd"] = re.sub(r"[\x00-\x1f\x7f]", " ", str(data.get("cmd", "")))[:200]
    return data


def pid_alive(pid: int) -> bool:
    """Whether a process with this pid exists. On Windows `os.kill(pid, 0)` would send Ctrl+C instead."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass  # exists, owned by someone else
        return True
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5  # access denied: it exists
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def windows_argv(cmd: list[str]) -> list[str]:
    """The command as Windows can start it. Windows looks a bare name up in System32 before PATH (so `bash`
    would be WSL's) and only tries `.exe` (so `npm`, a `.cmd`, isn't found); a shebang script such as
    `./gradlew` can't be started at all. Resolve the name through PATH and PATHEXT the way the shell
    did, and hand a script to sh. Elsewhere the command is returned unchanged."""
    if os.name != "nt" or not cmd:
        return cmd
    found = shutil.which(cmd[0])
    if found is None:
        return cmd
    if os.path.splitext(found)[1].lower() in (".exe", ".com", ".cmd", ".bat"):
        return [found, *cmd[1:]]
    try:
        with open(found, "rb") as f:
            shebang = f.read(2) == b"#!"
    except OSError:
        shebang = False
    sh = shutil.which("sh") if shebang else None
    return [sh, found, *cmd[1:]] if sh else cmd


def pipeline_masks_exit(cmd: list[str]) -> bool:
    """True for `sh -c '<a | b>'` where this sh has no pipefail, so b's exit code stands for the whole line."""
    if len(cmd) < 3 or program_name(cmd[0]) not in ("sh", "dash") or cmd[1] != "-c":
        return False
    if not re.search(r"(?<!\|)\|(?!\|)", cmd[2]):
        return False
    try:
        return subprocess.run([*windows_argv(cmd[:1]), "-c", "set -o pipefail"], capture_output=True).returncode != 0
    except OSError:
        return False


def cmd_exec(a) -> int:
    """Run a command and write what really happened into the gate: exit code, last output line."""
    if a.gate not in GATES:
        print(f"unknown gate {a.gate!r}; expected one of {', '.join(GATES)}", file=sys.stderr)
        return 2
    cmd = a.cmd
    if not cmd:
        print("usage: etk_run.py exec <gate> --type <type> -- <command...>", file=sys.stderr)
        return 2
    last_word = cmd[-1].replace("\\", "/")
    if (a.run is None and len(cmd) > 1 and re.fullmatch(r"\S*\.etk/runs/[^/\s]+/?", last_word)
            and (Path(cmd[-1]) / "gates.json").is_file()):
        print(f"the last word of the command, {cmd[-1]!r}, is a run directory: it would be passed to the "
              f"command, not to etk. Did you mean `--run {cmd[-1]}` before the `--`? Nothing was run or recorded.",
              file=sys.stderr)
        return 2
    warn_dry_run(shlex.join(cmd), a.weak)
    p = resolve(a.run)
    led = load(p)
    gate = led.get("gates", {}).get(a.gate) if isinstance(led.get("gates"), dict) else None
    if not isinstance(gate, dict) or not isinstance(gate.get("commands", []), list):
        print(f"{p}: gate {a.gate} is malformed; fix the ledger first", file=sys.stderr)
        return 2
    if pipeline_masks_exit(cmd):
        print("[etk] warning: this sh has no pipefail, so a failing stage before a `|` is not reflected in the "
              "recorded exit code; use `bash -c` or drop the pipe", file=sys.stderr)
    before = json.loads(json.dumps(led))  # the ledger as the command found it
    seen = etk_writes(p)  # digests of ledger versions etk itself wrote before the command started
    run_dir = p.parent.resolve()
    last = ""
    marker = p.parent / ".exec.running"
    write_marker(marker, {"gate": a.gate, "cmd": shlex.join(cmd)[:200], "started": now_iso(), "pid": os.getpid()})
    try:
        proc = subprocess.Popen(windows_argv(with_pipefail(cmd)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace")
        for line in proc.stdout:
            sys.stdout.write(line)
            if line.strip():
                last = line.strip()
        rc = proc.wait()
    except OSError as exc:
        last, rc = f"could not start: {exc}", 127
        print(last, file=sys.stderr)
    finally:
        try:
            marker.unlink()
        except OSError:
            pass
    if p.parent.is_symlink() or p.parent.resolve() != run_dir:
        refuse(f"{p.parent} was replaced while the command ran; nothing recorded")
    with ledger_lock(p):
        raw = read_raw(p)
        by_etk = raw is not None and hashlib.sha256(raw.encode()).hexdigest() in (etk_writes(p) - seen)
        led, changed = merge_exec(before, read_after(p), a.gate, BENIGN_FIELDS if by_etk else ())
        if by_etk:
            # an etk command (phase, ...) rewrote the ledger while this one ran. The digest log sits beside
            # the ledger, so the command could have forged it: take only fields that grant nothing.
            try:
                newer = json.loads(raw)
            except ValueError:
                newer = None
            if isinstance(newer, dict):
                for key in BENIGN_FIELDS:
                    if key in newer and benign_value(key, newer[key]):
                        led[key] = newer[key]
        if changed:
            who = ("the ledger was edited during the command (by the command or by another etk call); "
                   "everything but phase, notes and appended gate commands") if by_etk else \
                "the command changed the ledger beyond appending gate commands; those changes"
            print(f"[etk] {p}: {who} was discarded (only the Lead edits the ledger)" if by_etk else
                  f"[etk] {p}: {who} were discarded (only the Lead edits the ledger)", file=sys.stderr)
        led["gates"][a.gate].setdefault("commands", []).append({
            "cmd": shlex.join(cmd), "type": a.type, "exit_code": rc, "last_line": last[:300],
            "recorded_by": "exec", **({"weak": True} if a.weak else {}),
        })
        write_ledger(p, led)
    print(f"[etk] {a.gate}: recorded `{shlex.join(cmd)}` exit {rc} in {p}", file=sys.stderr)
    return rc


def read_raw(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return None


def read_after(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def merge_exec(before: dict, after, gate_name: str, ignore: tuple = ()) -> tuple[dict, bool]:
    """The ledger to write after `exec`: the snapshot taken before the command ran, plus command
    records appended to gate `commands` lists while it ran (a nested `etk exec`).

    The command is repository code (a test suite), so everything else it may have written into
    the file (gate status, findings, authorizations, actions, other fields) is dropped. Records it
    appended to any gate, this one included, are kept but marked `recorded_by: nested-exec`, so
    `check` treats their exit codes as self-reported: the command could have written them itself.
    `exec`'s own record of the command comes after them. Returns (ledger, whether anything was
    discarded)."""
    led, kept = json.loads(json.dumps(before)), json.loads(json.dumps(before))
    after_gates = after.get("gates") if isinstance(after, dict) and isinstance(after.get("gates"), dict) else {}
    for g, gate in led["gates"].items():
        if not isinstance(gate, dict):
            continue
        old = gate.get("commands") if isinstance(gate.get("commands"), list) else []
        other = after_gates.get(g)
        new = other.get("commands") if isinstance(other, dict) else None
        if not isinstance(new, list) or len(new) <= len(old) or new[:len(old)] != old:
            continue
        added = [c for c in new[len(old):] if isinstance(c, dict) and isinstance(c.get("cmd"), str)]
        kept["gates"][g]["commands"] = old + added
        added = [dict(c, recorded_by="nested-exec", nested_in=gate_name) for c in added]
        gate["commands"] = old + added
    if ignore and isinstance(after, dict):
        after = {k: v for k, v in after.items() if k not in ignore}
        kept = {k: v for k, v in kept.items() if k not in ignore}
    return led, after != kept


@contextlib.contextmanager
def ledger_lock(p: Path):
    """Serialize read-modify-write of one ledger across etk processes; held for a moment, never during `exec`."""
    if fcntl is None and msvcrt is None:
        yield
        return
    fd = os.open(p.parent / ".gates.lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    locked = False
    try:
        for _ in range(100):  # up to ~10 s: a command that holds the lock must not hang etk forever
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
                break
            except OSError:  # BlockingIOError from flock, PermissionError from msvcrt
                time.sleep(0.1)
        else:
            refuse(f"{p.parent / '.gates.lock'} is held by another process; try again")
        yield
    finally:
        if locked and fcntl is None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)  # closing releases a flock


def etk_writes(p: Path) -> set[str]:
    """Digests of the ledger versions etk wrote (newest 50), kept beside the ledger."""
    try:
        return set((p.parent / ".gates.writes").read_text(encoding="utf-8").split())
    except OSError:
        return set()


def update_ledger(path: str | None, change) -> int:
    """Load, let `change` edit the ledger and return a confirmation line, then write it back.
    `change` calls refuse() on bad input before touching anything, so the file stays as it was."""
    p = resolve(path)
    with ledger_lock(p):
        led = load(p)
        if not isinstance(led, dict):
            refuse(f"{p}: the ledger is not a JSON object; fix it first")
        msg = change(led)
        write_ledger(p, led)
    print(f"[etk] {msg}")
    return 0


def replace_file(src: str, dst: Path) -> None:
    """os.replace, retried for a moment on Windows, where a reader that has `dst` open makes it fail."""
    for _ in range(20 if os.name == "nt" else 0):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(src, dst)


def write_ledger(p: Path, led: dict) -> None:
    """Replace the ledger atomically; a symlink planted at gates.json is replaced, never followed."""
    led["last_seen"] = now_iso()  # the heartbeat: every etk write says the run is alive
    text = json.dumps(led, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".gates.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        replace_file(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        log = p.parent / ".gates.writes"
        digests = (log.read_text(encoding="utf-8").split() if log.is_file() and not log.is_symlink() else [])[-49:]
        digests.append(hashlib.sha256(text.encode()).hexdigest())
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".gates.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(digests) + "\n")
        replace_file(tmp, log)  # replaces a planted symlink instead of writing through it
    except OSError:
        pass


def ledger_list(led: dict, key: str) -> list:
    items = led.setdefault(key, [])
    if not isinstance(items, list):
        refuse(f"ledger field {key} is not a list; fix the ledger first")
    return items


def phase_entry(led: dict, phase: str) -> dict:
    entry = {"phase": phase, "at": now_iso()}
    if type(led.get("cycles")) is int:
        entry["cycle"] = led["cycles"]
    return entry


def cmd_phase(a) -> int:
    if a.name not in PHASES:
        refuse(f"phase must be one of {', '.join(PHASES)}, got {a.name!r}")

    def change(led):
        history = ledger_list(led, "phase_history")
        back = a.name == "implement" and led.get("phase") in ("review", "test")
        if back and type(led.get("cycles")) is int:  # a fix batch goes back to a developer: one more cycle
            led["cycles"] += 1
        led["phase"] = a.name
        history.append(phase_entry(led, a.name))
        return f"phase: {a.name}" + (f" (cycle {led['cycles']})" if back and type(led.get("cycles")) is int else "")
    rc = update_ledger(a.path, change)
    return rc or cmd_status(a)  # one call tells the Lead where the run stands


def load_profile(raw_data: str | None) -> tuple[dict, Path, bytes | None, bool]:
    """The workflow profile as etk_profile would act on it here; refuses (exit 2) on a bad --data."""
    try:
        return etk_profile.load_for(raw_data)
    except etk_profile.UsageError as e:
        refuse(f"profile: {e}")


def check_data(raw_data: str | None) -> None:
    """Refuses (exit 2) a --data that is not a plugin data dir or lies inside this repository."""
    if raw_data:
        try:
            etk_profile.check_data_dir(raw_data)
        except etk_profile.UsageError as e:
            refuse(f"profile: {e}")


def profile_says_auto(prof: dict, action: str) -> str | None:
    """Why the profile doesn't pre-authorize `action`, or None when it does."""
    get = etk_profile.get
    if action == "pr":
        if get(prof, "release.integrate") != "pr" or get(prof, "release.push") != "auto":
            return "a PR needs release.integrate pr and release.push auto"
        return None
    if get(prof, f"release.{action}") != "auto":
        return f"release.{action} is {get(prof, f'release.{action}')!r}, not \"auto\""
    return None


def profile_unconfirmed(prof: dict) -> str | None:
    """Why the profile's settings aren't confirmed by the developer, or None when they are."""
    stored = prof.get("confirmed_hash")
    if not prof.get("confirmed_at") or not isinstance(stored, str):
        return "it was never confirmed (`profile confirm`)"
    if stored != etk_profile.settings_hash(prof):
        return "it changed after it was last confirmed; show it to the developer and run `profile confirm`"
    return None


BRANCH_ACTIONS = {"push", "pr", "commit"}


def same_target(a: str, b: str, action: str) -> bool:
    """Branch names are case-sensitive; deploy environments and tags were always compared without case."""
    x, y = norm_target(a, action), norm_target(b, action)
    return x == y if action in BRANCH_ACTIONS else x.lower() == y.lower()


def covers_target(allowed: str, target: str, action: str, repo: str) -> bool:
    """An authorization for `allowed` covers an action on `target`. An empty `target` means the branch checked
    out here, which says nothing about a commit in another repository (`repo`)."""
    return not allowed or bool(target or not repo) and same_target(allowed, target, action)


def norm_target(target: str | None, action: str | None = None, repo: str = "") -> str:
    """For push/pr/commit, `origin/x`, `refs/remotes/origin/x` and `refs/heads/x` name branch `x` (one level
    stripped, case kept); an empty target is the branch checked out in `repo` (default: this repository). Other actions
    (deploy environments, tags) keep their name as given."""
    t = (target or "").strip()
    if action not in BRANCH_ACTIONS:
        return t
    for pre in ("refs/heads/", "refs/remotes/origin/", "origin/"):
        if t.startswith(pre):
            return t[len(pre):]
    return t or (git_in(repo, "branch", "--show-current") or "").strip()


def cmd_authorize(a) -> int:
    check_data(a.data)
    quote = (a.quote or "").strip()
    if a.source == "profile" and a.action not in PROFILE_OK:
        refuse(f"a workflow profile can only authorize {', '.join(sorted(PROFILE_OK))}; "
               f"{a.action} needs the user's own words (--source prompt|answer)")
    question = a.question.strip()
    if question and a.source != "answer":
        refuse("--question is what you asked the user; it goes with --source answer")
    if a.source != "profile" and len(quote) < (1 if question else MIN_QUOTE):
        refuse(f"--source {a.source} needs --quote with the user's verbatim words")
    if a.target and not (a.target.strip() and norm_target(a.target, "push") and norm_target(fold(a.target), "push")):
        refuse(f"--target {a.target!r} names nothing; give the branch or target, or leave --target out")
    if a.target and re.search(r"[,;\s]", a.target) and not (a.data and a.target in profile_target_names(a.data)):
        refuse(f"--target {a.target!r} holds a comma, semicolon or space: record one authorization per target (run "
               "`authorize` once for each). A deploy target whose name has them is accepted only spelled exactly as "
               "in the profile, with --data DIR")
    if a.source == "profile" and a.quote_scope:
        refuse("--quote-scope describes the user's own words; it can't be used with --source profile")
    if question and not (says_yes(quote) or quote_affirms(quote, a.action, a.target or "")):
        refuse(f"--quote {quote!r} isn't a clear yes to the question and doesn't itself allow {a.action}, so it "
               "isn't recorded as that approval. Do the step only after the user says yes")
    if (a.source != "profile" and a.action != "commit" and not a.quote_scope
            and not quote_names(quote, a.action, a.target or "")
            and not (question and quote_names(question, a.action, a.target or ""))):
        refuse(f"the quote names neither {a.action} nor its target. Ask the user about {a.action}, naming it and "
               "the target, and record the question with --question and the answer with --quote; or, if their "
               "words really cover it as a general permission, add --quote-scope blanket")
    digest = None
    if a.source == "profile":
        if not a.data:
            refuse("--source profile needs --data DIR (the plugin data dir) so the profile can be checked")
        prof, path, raw, stale = load_profile(a.data)
        if raw is None:
            refuse(f"no workflow profile at {path}; --source profile needs one that says auto")
        try:  # what was confirmed is the stored file, not the view with hidden `auto` values removed
            stored = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            stored = {}
        why = profile_says_auto(prof, a.action) or profile_unconfirmed(stored if isinstance(stored, dict) else {})
        if why:
            refuse(f"the workflow profile doesn't pre-authorize {a.action}: {why}"
                   + (f" ({etk_profile.RECONFIRM})" if stale else ""))
        digest = hashlib.sha256(raw).hexdigest()
        # the hashes just checked against this checkout (`stale` would have refused above), not a second look
        proj = stored.get("project") if isinstance(stored, dict) else None
        bound = {k: proj[k] for k in etk_profile.BOUND_FIELDS}

    if a.retroactive and a.source == "profile":
        refuse("--retroactive records the user's own earlier words; it can't be used with --source profile")

    def change(led):
        granted = now_iso()
        target = norm_target(a.target, a.action) if a.target else ""
        if a.retroactive:  # the user said yes before the step was recorded: date it just before the first one
            times = sorted(t for t in (_ts(x.get("at")) for x in ledger_list(led, "actions")
                                       if isinstance(x, dict) and x.get("action") == a.action
                                       and (not target or norm_target(str(x.get("target") or ""), a.action) == target))
                           if t)
            if not times:
                refuse(f"--retroactive: no recorded {a.action}{' of ' + target if target else ''} to cover")
            granted = (times[0] - dt.timedelta(seconds=1)).isoformat(timespec="seconds")
        au = {"action": a.action, "target": target, "source": a.source, "quote": quote,
              "condition": a.condition or "pass", "granted_at": granted}
        if question:
            au["question"] = question
        if a.quote_scope:
            au["quote_scope"] = a.quote_scope
        if a.retroactive:
            au["retroactive"] = True
            au["recorded_at"] = now_iso()
        if digest:
            au["profile_hash"] = digest
            au["binding"] = bound
            led["profile_hash"] = digest
        ledger_list(led, "authorizations").append(au)
        return f"authorized {a.action}{' ' + target if target else ''} ({a.source}: {quote[:60]!r})"
    return update_ledger(a.path, change)


def profile_authorization_moved(led: dict, action: str, raw_data: str | None) -> str | None:
    """Why a push or PR the workflow profile pre-authorized may not go ahead now: the checkout, an
    origin or push URL or a git setting that decides where a push goes differs from what the profile
    was confirmed for when it was authorized, or a plain `git push` no longer goes to `origin`.
    A user's own words for the action (prompt, answer) don't depend on the profile."""
    auths = [x for x in ledger_list(led, "authorizations")
             if isinstance(x, dict) and x.get("action") == action]
    if not auths or any(x.get("source") in {"prompt", "answer"} for x in auths):
        return None
    if not raw_data:
        return (f"the profile's binding can't be re-checked without --data DIR (the plugin data dir), "
                f"which a profile-authorized {action} needs")
    try:
        ident = etk_profile.identify(None, etk_profile.data_dir(raw_data))
    except etk_profile.UsageError as e:
        refuse(f"profile: {e}")
    now = etk_profile.binding(ident)
    now.pop("key", None)
    if not any(x.get("source") == "profile" and x.get("binding") == now for x in auths):
        return ("the checkout, the origin/push URLs or the git settings that decide where a push goes changed "
                "since the profile authorized it (or the authorization has no recorded binding); authorize it again")
    if not ident["push_ok"]:
        return "a plain `git push` no longer goes to origin (or origin has no push URL); authorize it again"
    return None


def profile_target_names(raw_data: str) -> list[str]:
    targets = etk_profile.get(load_profile(raw_data)[0], "deploy.targets")
    return [t["name"] for t in targets if isinstance(t, dict) and isinstance(t.get("name"), str)] \
        if isinstance(targets, list) else []


def profile_production(raw_data: str, target: str) -> bool | None:
    """deploy.targets[name == target].production from the profile, None when the target isn't there."""
    prof, _, _, _ = load_profile(raw_data)
    targets = etk_profile.get(prof, "deploy.targets")
    for t in targets if isinstance(targets, list) else []:
        if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip().lower() == target.lower():
            return t.get("production") is True
    return None


def kind_blocker(led: dict) -> str | None:
    kind = led.get("kind", "build") if isinstance(led, dict) else None
    if not isinstance(kind, str) or kind not in NEEDS_AC:
        return (f"a {kind} run can't release; push, PR, merge, tag and deploy belong to "
                f"{'/'.join(sorted(NEEDS_AC))} runs")
    return None


def cmd_ready(a) -> int:
    p = resolve(a.path)
    led = load(p)
    blockers = release_blockers(led) + [b for b in [kind_blocker(led)] if b]
    if blockers:
        print(f"NOT READY: {len(blockers)} thing(s) block a release step in {p}")
        for b in blockers:
            print(f"- {b}")
        return 1
    print(f"READY: {p} (every required gate but G7 settled, ACs met, no blocking finding)")
    return 0


def cmd_preflight(a) -> int:
    """Run right before `git push` / `gh pr create`: `ready`, plus the binding re-check of a
    profile-authorized push or PR, which `act` can only audit after the fact."""
    check_data(a.data)
    p = resolve(a.path)
    led = load(p)
    unauthorized = [] if any(isinstance(x, dict) and x.get("action") == a.action
                             for x in ledger_list(led, "authorizations")) else [f"no {a.action} authorization is recorded"]
    direct = default_push_problem(led, a.data) if a.action == "push" else None
    problems = (release_blockers(led) + unauthorized
                + [b for b in [kind_blocker(led), profile_authorization_moved(led, a.action, a.data), direct] if b])
    if problems:
        print(f"NOT READY TO {a.action.upper()}: {len(problems)} thing(s) in {p}")
        for b in problems:
            print(f"- {b}")
        return 1
    print(f"PREFLIGHT OK: {a.action} may go ahead ({p})")
    return 0


PUSH_VALUE_OPTS = {"-o", "--push-option", "--receive-pack", "--exec", "--signed", "--force-with-lease",
                   "--recurse-submodules"}


def push_elsewhere(command: str | None) -> str | None:
    """Why a recorded `git push …` doesn't go to the bound remote: a git option that redirects it (`-c`,
    `--git-dir`, `--repo`), or a remote or URL other than the bound one."""
    if not command:
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words or program_name(words[0]) != "git":
        return None
    i = 1
    while i < len(words) and words[i].startswith("-"):  # options before the subcommand
        w = words[i]
        if w in {"-c", "--git-dir", "--work-tree", "--exec-path"} or w.startswith(("--git-dir=", "-c")) and w != "-C":
            return f"the push command changes git's settings or repository ({w}); it may not reach the bound remote"
        i += 2 if w in {"-C", "--namespace"} else 1
    if i >= len(words) or words[i] != "push":
        return None
    rest, j = [], i + 1
    while j < len(words):
        w = words[j]
        if w == "--repo" or w.startswith("--repo="):
            return "the push command uses --repo; it may not reach the bound remote"
        if w in PUSH_VALUE_OPTS and "=" not in w:
            j += 2 if w in {"-o", "--push-option", "--receive-pack", "--exec"} else 1
            continue
        if not w.startswith("-"):
            rest.append(w)
        j += 1
    if rest and rest[0] != etk_profile.BOUND_REMOTE:
        return f"the push command names {rest[0]!r}, not the profile's remote {etk_profile.BOUND_REMOTE!r}"
    return None


def resolve_commit(ref: str, repo: str = "") -> str | None:
    """The full hash of the commit `ref` names in `repo`, or None. A `:` form (`:path`, `rev:path`, `:/text`) is
    never a commit's name and can read the index, so it isn't passed to git. No lazy fetch."""
    if ":" in ref:
        return None
    return git_in(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}")


def cmd_act(a) -> int:
    check_data(a.data)
    if a.repo is not None and a.action != "commit":
        refuse("--repo goes with --action commit; a push or PR is bound to the current work tree (use one ledger per "
               "repository)")
    repo = repo_arg(a.repo)
    production = a.production
    if a.action in {"deploy", "rollback"} and not a.data:
        refuse(f"act --action {a.action} needs --data DIR (the plugin data dir) so the profile can say "
               "whether the target is production")
    if a.action in {"deploy", "rollback"}:
        target = (a.target or "").strip()
        if not target:
            refuse(f"act --action {a.action} needs --target, the deploy target's name in the profile")
        # The profile knows which targets are production; it can only add the flag, never drop it.
        listed = profile_production(a.data, target)
        if listed is None and not production and not PROD_WORDS.search(target):
            refuse(f"`{target}` is not a deploy target in the workflow profile under {a.data}; add it "
                   "(`profile set deploy.targets …`) or record it with --production")
        production = bool(listed) or production or bool(PROD_WORDS.search(target))

    def change(led):
        actions = ledger_list(led, "actions")
        moved = None
        act_target = norm_target(a.target, a.action, repo)
        if a.action in {"push", "pr"}:
            moved = (push_elsewhere(a.command) if a.action == "push" else None) \
                or profile_authorization_moved(led, a.action, a.data)
            if moved and not a.force_record:
                refuse(f"{a.action} refused: {moved}")
        wrong_kind = kind_blocker(led)
        if a.action in OUTWARD_ACTIONS and wrong_kind and not a.force_record:
            refuse(f"{a.action} refused: {wrong_kind}. Start a ship run for the release")
        blockers = release_blockers(led)
        ok = not blockers
        if a.action in GATED_ACTIONS and not ok and not a.force_record:
            refuse(f"{a.action} refused: the run isn't ready for release (`run ready` fails): "
                   + "; ".join(blockers[:5]) + ("; …" if len(blockers) > 5 else "")
                   + ". Settle the gates first, or record a step that already happened with --force-record")
        if not a.force_record:
            granted = [x for x in ledger_list(led, "authorizations") if isinstance(x, dict)
                       and x.get("action") == a.action
                       and covers_target(str(x.get("target") or ""), act_target, a.action, repo)]
            if not granted:
                refuse(f"{a.action} refused: no authorization for it is recorded. Run `authorize --action "
                       f"{a.action}` first (`--retroactive` if the user already said yes), or --force-record")
        ref = a.ref or ""
        if a.action == "commit" and a.exit == 0:
            sha = resolve_commit(ref.strip(), repo) if ref.strip() else None
            if not sha and not a.force_record:
                refuse(f"commit refused: --ref {ref!r} is not a commit in {repo or 'this repository'}. Pass the new "
                       "commit's hash (a commit a hook rejected is `--exit 1`; one made elsewhere needs --repo DIR)")
            ref = sha or ref
        if a.action == "pr" and a.exit == 0 and not a.force_record:
            missing = [f"--{k}" for k in ("url", "base") if not getattr(a, k).strip()]
            if missing:
                refuse(f"pr refused: a PR that was opened needs {' and '.join(missing)}")
        actions.append({"action": a.action, "target": act_target if a.action in {"push", "pr", "commit"} else (a.target or ""),
                        "ref": ref, "url": a.url or "",
                        "command": a.command or "", "exit": a.exit, "production": production,
                        "at": now_iso(), "gates_ok": ok, **({"repo": repo} if repo else {})})
        if a.action == "pr" and a.base:
            actions[-1]["base"] = norm_target(a.base, "pr")
        if a.action in {"push", "pr"}:
            actions[-1]["binding_ok"] = not moved
        return (f"recorded {a.action}{' ' + act_target if act_target else ''} exit {a.exit}"
                + (" (production)" if production else "") + ("" if ok else " (gates had not passed)")
                + (" (binding had moved)" if moved else ""))
    return update_ledger(a.path, change)


def cmd_skip(a) -> int:
    """Record that an authorized pr, merge, tag or deploy was deliberately not done. Grants nothing."""
    reason = real_text("--reason", a.reason)

    def change(led):
        if not is_v2(led):
            refuse("this ledger predates version 2, whose checks don't ask for a skip")
        auths, acts, skips = ([x for x in ledger_list(led, k) if isinstance(x, dict)]
                              for k in ("authorizations", "actions", "skipped"))
        target = norm_target(a.target, a.action) if a.target else ""
        if a.target and not target.strip():
            refuse(f"--target {a.target!r} names nothing; give the authorization's target, or leave --target out")
        pending = [t for action, t, _ in unfulfilled_steps(auths, acts, skips) if action == a.action]
        if not any(bool(t) == bool(target) and (not t or same_target(t, target, a.action)) for t in pending):
            waiting = ", ".join(f"--target {shlex.quote(t)}" if t else "without --target" for t in pending)
            refuse(f"nothing to skip: no unfulfilled {a.action} authorization "
                   + (f"for {target!r}" if target else "without a target")
                   + (f" (unfulfilled: {waiting})" if waiting else ""))
        ledger_list(led, "skipped").append({"action": a.action, "target": target, "reason": reason, "at": now_iso(),
                                            "seen": sum(1 for x in auths if x.get("action") == a.action)})
        return f"skipped {a.action}{' ' + target if target else ''}: {reason[:80]}"
    return update_ledger(a.path, change)


def cmd_decide(a) -> int:
    if not a.id.strip() or (a.question is not None and not a.question.strip()):
        refuse("--id and --question must not be empty")

    def change(led):
        decisions = ledger_list(led, "decisions")
        d = next((x for x in decisions if isinstance(x, dict) and x.get("id") == a.id), None)
        if d is None:
            if a.level is None or a.question is None:
                refuse(f"decision {a.id} is new: it needs --level and --question")
            d = {"id": a.id, "status": "pending"}
            decisions.append(d)
        if d.get("level") == "L4" and a.level is not None and a.level != "L4":
            refuse(f"decision {a.id} is L4; only the user can settle it, so its level can't be lowered")
        for key, val in (("level", a.level), ("question", a.question)):
            if val is not None:
                d[key] = val
        d["at"] = now_iso()
        if a.options is not None:
            d["options"] = [o.strip() for o in a.options.split("|") if o.strip()]
        if a.changes:
            d["changes"] = a.changes
        for key, val in (("source", a.source), ("tag", a.tag)):
            if val:
                d[key] = val
        for key, val in (("recommended", a.recommended), ("status", a.status), ("answer_quote", a.answer_quote)):
            if val is not None:
                d[key] = val
        if a.extend_cycles is not None:
            if d.get("status") != "approved" or len(str(d.get("answer_quote") or "").strip()) < MIN_QUOTE:
                refuse("--extend-cycles needs the decision approved (--status approved) with the user's "
                       "verbatim --answer-quote; a Lead can't extend its own limit")
            if a.extend_cycles <= led.get("max_cycles", 3):
                refuse(f"--extend-cycles {a.extend_cycles} is not above max_cycles={led.get('max_cycles')}")
            d["extends_max_cycles"] = a.extend_cycles  # the limit is read from approved decisions, so it can be revoked
        return f"decision {a.id} [{d.get('level')}] {d.get('status')}"
    return update_ledger(a.path, change)


def real_text(what: str, text: str | None, minimum: int = MIN_EVIDENCE) -> str:
    t = " ".join((text or "").split())
    if len(t) < minimum or PLACEHOLDER.fullmatch(t):
        refuse(f"{what} says nothing ({t!r}): state what was checked or ran, at least {minimum} characters")
    return t


def next_id(items: list, prefix: str) -> str:
    used = {x.get("id") for x in items if isinstance(x, dict)}
    n = len(items) + 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


def finding_text(what: str, text: str) -> None:
    t = " ".join(text.split())
    if not t or FIELD_PLACEHOLDER.fullmatch(t.rstrip(".!") or t):
        refuse(f"{what} is a placeholder ({t!r}): write the content here, not a pointer to a review or report")


def location_path(location: str) -> str | None:
    """The file a location names (`path:line`, `path symbol`), or None for a URL or anything not path-like."""
    words = location.split()
    if not words or "://" in words[0]:
        return None
    path = re.split(r"[:#]", words[0].strip("`'\"(),;"))[0]
    return path if "/" in path or re.search(r"\w\.[A-Za-z]\w{0,7}$", path) else None


def finding_warnings(led: dict, f: dict, a) -> list[str]:
    """Doubts worth saying at write time that don't make the finding wrong."""
    out = []
    path = location_path(a.location) if a.location else None
    if path and not os.path.exists(git_root() / path) and not os.path.exists(path):
        out.append(f"{f['id']}: location {path} does not exist here (fine for a deleted file; otherwise fix it)")
    cycles = led.get("cycles", 0)
    if a.cycle is not None and type(cycles) is int and a.cycle > cycles:
        out.append(f"{f['id']}: --cycle {a.cycle} is past the ledger's {cycles} cycle(s); "
                   "`run phase implement` after a review or test counts one")
    return out


def write_finding(findings: list, a) -> dict:
    """Validate one `add`, `update` or `resolve` and apply it to `findings`."""
    for key in FINDING_TEXT:
        if getattr(a, key):
            finding_text("--" + key, getattr(a, key))
    if a.op == "add":
        need = ("severity", "location", "evidence", "expected", "actual", "remediation")
        missing = [k for k in need if not getattr(a, k)]
        if missing:
            refuse("finding add needs " + ", ".join("--" + k for k in missing))
        if a.severity not in SEVERITIES:
            refuse(f"--severity must be one of {', '.join(SEVERITIES)}, got {a.severity!r}")
        fid = a.id or next_id(findings, "F")
        if any(isinstance(f, dict) and f.get("id") == fid for f in findings):
            refuse(f"finding {fid} exists; use `finding update` or `finding resolve`")
        f = {"id": fid, "severity": a.severity, "location": a.location,
             "evidence": real_text("--evidence", a.evidence), "expected": a.expected, "actual": a.actual,
             "remediation": a.remediation, "status": a.status or "open"}
    else:
        if not a.id:
            refuse(f"finding {a.op} needs --id")
        f = next((x for x in findings if isinstance(x, dict) and x.get("id") == a.id), None)
        if f is None:
            refuse(f"no finding {a.id}; ids: " + ", ".join(str(x.get("id")) for x in findings if isinstance(x, dict)))
        if a.op == "resolve":
            a.status = a.status or "fixed"
        if a.severity and a.severity not in SEVERITIES:
            refuse(f"--severity must be one of {', '.join(SEVERITIES)}, got {a.severity!r}")
        for key in ("severity", *FINDING_TEXT):
            if getattr(a, key):
                f[key] = getattr(a, key)
        if a.evidence:
            f["evidence"] = real_text("--evidence", a.evidence)
    if a.status:
        if a.status not in FINDING_STATUSES:
            refuse(f"--status must be one of {', '.join(sorted(FINDING_STATUSES))}, got {a.status!r}")
        f["status"] = a.status
    resolution = a.resolution
    if resolution:
        f["resolution"] = resolution
    if f.get("status") in {"disputed", "accepted_risk", "wont_fix", "invalid"} and not f.get("resolution"):
        refuse(f"status {f['status']} needs --resolution explaining why")
    if a.parent_finding and (a.parent_finding == f["id"] or not any(
            isinstance(x, dict) and x.get("id") == a.parent_finding for x in findings)):
        refuse(f"--parent-finding {a.parent_finding}: no other finding has that id")
    for key, val in (("category", a.category), ("source_review", a.source_review),
                     ("parent_finding", a.parent_finding)):
        if val:
            f[key] = val
    if a.cycle is not None:
        f["cycle"] = a.cycle
    if a.accepted_by_user:
        f["accepted_by_user"] = True
    if a.hardening_layer or a.hardening_proposal:
        if a.hardening_layer not in HARDENING_LAYERS or not (a.hardening_proposal or "").strip():
            refuse(f"hardening needs --hardening-layer ({', '.join(sorted(HARDENING_LAYERS))}) and a proposal")
        f["hardening"] = {"layer": a.hardening_layer, "proposal": a.hardening_proposal}
    if a.op == "add":
        findings.append(f)
    return f


def read_import(a) -> list:
    """The entries of a `finding import` file, each shaped like the arguments of `finding add`."""
    if not a.file or not a.source_review or a.cycle is None:
        refuse("finding import needs --file F.json --source-review ROLE --cycle N")
    extra = [k for k in (*IMPORT_KEYS, "hardening_layer", "hardening_proposal", "accepted_by_user")
             if getattr(a, k, None)]
    if extra:
        refuse("finding import takes each finding from the file, not "
               + ", ".join("--" + k.replace("_", "-") for k in extra))
    try:
        if not Path(a.file).is_file():
            raise OSError("not a file")
        items = json.loads(Path(a.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        refuse(f"--file {a.file}: can't read a JSON list of findings ({type(e).__name__})")
    if not isinstance(items, list):
        refuse(f"--file {a.file}: expected a JSON list of findings")
    out = []
    for n, item in enumerate(items, 1):
        def bad(why):
            refuse(f"--file entry #{n}: {why}; nothing was imported")
        if not isinstance(item, dict):
            bad("not an object")
        unknown = sorted(set(item) - set(IMPORT_KEYS))
        if unknown:
            bad(f"unknown key(s) {', '.join(unknown)}; allowed: {', '.join(IMPORT_KEYS)}")
        h = item.get("hardening")
        if h is not None and not (isinstance(h, dict) and set(h) == {"layer", "proposal"}
                                  and all(isinstance(v, str) and v for v in h.values())):
            bad('hardening must be {"layer": ..., "proposal": ...}')
        wrong = [k for k, v in item.items() if k != "hardening" and v is not None and not isinstance(v, str)]
        if wrong:
            bad(f"{', '.join(wrong)} must be text")
        if item.get("id") and any(x.item.get("id") == item["id"] for x in out):
            bad(f"id {item['id']} is already in the file")
        out.append(argparse.Namespace(
            op="add", item=item, source_review=a.source_review, cycle=a.cycle, accepted_by_user=False,
            hardening_layer=h and h["layer"], hardening_proposal=h and h["proposal"],
            **{k: item.get(k) for k in IMPORT_KEYS if k != "hardening"}))
    return out


def re_review(f: dict, entry) -> argparse.Namespace:
    """An imported entry for a finding the ledger already has, as a `finding update` of its status."""
    changed = [k for k, v in entry.item.items()
               if k not in ("id", "status", "resolution") and v is not None and v != f.get(k)]
    if changed:
        refuse(f"finding {entry.id} exists: an import changes only its status and resolution, "
               f"not {', '.join(changed)}")
    if not entry.status:
        refuse(f"finding {entry.id} exists: give its status")
    update = argparse.Namespace(**dict.fromkeys(vars(entry)))
    update.op, update.id, update.status, update.resolution = "update", entry.id, entry.status, entry.resolution
    return update


def cmd_finding(a) -> int:
    if a.op == "import":
        entries = read_import(a)
    elif a.file:
        refuse("--file belongs to `finding import`")
    else:
        entries = [a]

    def change(led):
        findings = ledger_list(led, "findings")
        known = {x["id"]: x for x in findings if isinstance(x, dict) and isinstance(x.get("id"), str)} \
            if a.op == "import" else {}
        done, updated, warnings = [], [], []
        for n, entry in enumerate(entries, 1):
            try:
                old = known.get(entry.id) if a.op == "import" else None
                if old is not None:
                    entry = re_review(old, entry)
                f = write_finding(findings, entry)
            except SystemExit:
                if a.op == "import":
                    print(f"etk_run: --file entry #{n} was rejected; nothing was imported", file=sys.stderr)
                raise
            (done if old is None else updated).append(f)
            warnings += finding_warnings(led, f, entry)
        for w in warnings:
            print(f"[etk] warning: {w}", file=sys.stderr)
        if a.op == "import":
            msg = f"imported {len(done)} finding(s) from {a.source_review}: " + ", ".join(str(f["id"]) for f in done)
            if updated:
                msg += "; status updated: " + ", ".join(f"{f['id']} {f['status']}" for f in updated)
            return msg
        return f"finding {done[0]['id']} [{done[0]['severity']}] {done[0]['status']}"
    return update_ledger(a.path, change)


def cmd_ac(a) -> int:
    ids, texts = a.id, a.text or []
    if texts and len(texts) != len(ids):
        refuse(f"{len(ids)} --id but {len(texts)} --text: give one --text per --id, in the same order (repeat the old text for one you keep), or none")
    entries = a.entry_point or []
    if entries and len(entries) != len(ids):
        refuse(f"{len(ids)} --id but {len(entries)} --entry-point: give one per --id, in the same order, or none")
    if len(set(ids)) != len(ids):
        refuse("the same --id twice in one call")

    def change(led):
        acs = led.setdefault("acceptance_criteria", [])
        if not isinstance(acs, list):
            refuse("ledger field acceptance_criteria is not a list; fix the ledger first")
        done = []
        for n, ident in enumerate(ids):
            text = texts[n] if texts else None
            ac = next((x for x in acs if isinstance(x, dict) and x.get("id") == ident), None)
            if ac is None:
                if not text:
                    refuse(f"{ident} is new: it needs --text, the criterion in the user's words")
                ac = {"id": ident, "text": text, "status": "open"}
                acs.append(ac)
            if text:
                ac["text"] = text
            if entries:
                ac["entry_point"] = real_text("--entry-point", entries[n], 3)
            if a.status:
                ac["status"] = a.status
            if a.evidence:
                ac["evidence"] = real_text("--evidence", a.evidence)
            done.append(f"{ident}: {ac['status']}")
        return ", ".join(done)
    return update_ledger(a.path, change)


def cmd_gate(a) -> int:
    for g in a.gate:
        if g not in GATES:
            refuse(f"unknown gate {g!r}; expected one of {', '.join(GATES)}")
    if a.status not in STATUSES:
        refuse(f"--status must be one of {', '.join(sorted(STATUSES))}, got {a.status!r}")

    def change(led):
        gates = led.get("gates")
        if not isinstance(gates, dict):
            refuse("ledger field gates is not an object; fix the ledger first")
        done = []
        for g in a.gate:
            gate = gates.setdefault(g, {"status": "NOT_RUN", "evidence": "", "commands": []})
            live = [c for c in gate.get("commands") or [] if isinstance(c, dict) and not is_superseded(c)]
            if a.status == "PASS" and g in COMMAND_BACKED and not live:
                refuse(f"{g} PASS needs a recorded command: run `etk.sh exec {g} --type test -- <cmd>` first, or "
                       f"`etk.sh run command add {g} --type test --cmd <cmd> --exit N --tail <last output line>` "
                       "for a run you did directly")
            for c in live if a.status == "PASS" and g in COMMAND_BACKED else []:
                if c.get("exit_code") == 0:
                    continue
                if baseline_applies(led, g):
                    why = baseline_problem(led, c)
                else:
                    why = None if c.get("pre_existing_failures") else "fix it, rerun, and supersede the failed record"
                if why:
                    refuse(f"{g} PASS but `{c.get('cmd')}` exited {c.get('exit_code')}: {why}")
            if a.status == "PASS" and g == "G3" and is_v2(led) and not any(map(is_solid, live)):
                refuse(NO_SOLID_TEST)
            why = reviewed_gate_problem(led, g, a.ref) if a.status == "PASS" else None
            if why:
                refuse(why)
        text = real_text("--evidence", a.evidence) if a.status != "NOT_RUN" else None
        for g in a.gate:
            gate = gates[g]
            if text is not None:
                gate["evidence"] = text
            gate["status"] = a.status
            if a.reason_code:
                gate["reason_code"] = a.reason_code
            if a.ref:
                gate["ref"] = a.ref
            done.append(g)
        return f"{', '.join(done)}: {a.status}"
    return update_ledger(a.path, change)


def cmd_command_add(a) -> int:
    """Record a test or lint run the Lead did directly. Marked `recorded_by: lead`: `check` warns that
    the exit code is self-reported, unlike `exec`, which runs the command itself."""
    for g in a.gate:
        if g not in COMMAND_BACKED:
            refuse(f"command add is for {', '.join(sorted(COMMAND_BACKED))}, not {g}")
    if not a.ran or not a.ran.strip():
        refuse("--cmd needs the command that ran")
    if a.exit is None or a.type not in COMMAND_TYPES:
        refuse(f"--exit N and --type ({', '.join(sorted(COMMAND_TYPES))}) are required")
    tail = real_text("--tail", a.tail, 5)
    warn_dry_run(a.ran, a.weak)

    def change(led):
        for g in a.gate:
            gate = (led.get("gates") or {}).get(g)
            if not isinstance(gate, dict):
                refuse(f"ledger has no gate {g}")
            ledger_list(gate, "commands").append({
                "cmd": a.ran.strip(), "exit_code": a.exit, "type": a.type, "recorded_by": "lead",
                "output_tail": tail[:300], "at": now_iso(), **({"weak": True} if a.weak else {})})
        return f"{', '.join(a.gate)}: recorded `{a.ran.strip()}` exit {a.exit} (self-reported)"
    return update_ledger(a.path, change)


def command_at(led: dict, gate_name: str, index: int) -> tuple[list, dict]:
    gate = (led.get("gates") or {}).get(gate_name)
    cmds = gate.get("commands") if isinstance(gate, dict) else None
    if not isinstance(cmds, list) or not 1 <= index <= len(cmds) or not isinstance(cmds[index - 1], dict):
        refuse(f"{gate_name} has no command #{index}")
    return cmds, cmds[index - 1]


def need_v2(led: dict) -> None:
    if not is_v2(led):
        refuse("this ledger predates version 2, whose checks read a baseline; start a new run")


def test_ids(flag: str, values: list | None) -> list[str]:
    ids = list(dict.fromkeys(v.strip() for v in values or [] if v.strip()))
    for v in ids:
        if re.search(r"\.etk/runs/[^/\s]+/?$", v.replace("\\", "/")) and (Path(v) / "gates.json").is_file():
            refuse(f"{flag} took the run directory {v!r} as a test id: pass it as `--run {v}`")
    return ids


def cmd_command_baseline(a) -> int:
    """Attach the failing test ids seen in a failed command, to compare with the baseline."""
    if a.gate != ["G4"]:
        refuse("command baseline is for G4: only a regression run is compared with a baseline")
    failed, flaky = test_ids("--failed", a.failed), test_ids("--flaky", a.flaky)
    if not failed:
        refuse("command baseline needs --failed ID...: the ids that failed in that command")
    why = real_text("--reason (why those are flaky)", a.reason) if flaky else None
    repo = repo_arg(a.repo)

    def change(led):
        need_v2(led)
        _, c = command_at(led, "G4", a.index)
        if is_superseded(c) or c.get("exit_code") == 0:
            refuse(f"command #{a.index} has exit {c.get('exit_code')}"
                   + (" and is superseded" if is_superseded(c) else "") + ": only a live failed command takes ids")
        c["failed_ids"] = failed
        c.pop("repo", None)
        if repo:
            c["repo"] = repo
        c.pop("flaky", None)
        c.pop("flaky_reason", None)
        if flaky:
            c["flaky"], c["flaky_reason"] = flaky, why
        problem = baseline_problem(led, c) if baseline_applies(led, "G4") else "no baseline is recorded yet"
        return (f"G4 command #{a.index}: {len(failed)} failing id(s), self-reported; "
                + (problem or "all in the baseline or declared flaky"))
    return update_ledger(a.path, change)


def cmd_baseline(a) -> int:
    """Record what already failed on the base commit. Runs nothing: the ids are the Lead's report."""
    line = (a.ran or "").strip()
    if not line:
        refuse("--cmd needs the command whose failures these are")
    repo = repo_arg(a.repo)
    sha = resolve_commit(a.ref.strip(), repo) if a.ref.strip() else None
    if not sha:
        refuse(f"--ref {a.ref!r} is not a commit in {repo or 'this repository'}")
    failed = test_ids("--failed", a.failed)

    def change(led):
        need_v2(led)
        new = {"ref": sha, "cmd": line, "failed": failed, "at": now_iso(), **({"repo": repo} if repo else {})}
        found = baselines(led)
        kept = [b for b in found if well_formed_baseline(b) and baseline_key(b) != baseline_key(new)]
        again = len(kept) < len(found)
        led.pop("baseline", None)
        led["baselines"] = kept + [new]
        acs = led.get("acceptance_criteria")
        met = [str(x.get("id")) for x in acs if isinstance(x, dict) and str(x.get("status", "")).lower() in AC_MET] \
            if isinstance(acs, list) else []
        if again and met:
            print(f"[etk] warning: the baseline was recorded again with {', '.join(met)} already marked met: "
                  "check against the new one", file=sys.stderr)
        return (f"baseline at {sha[:12]}{' in ' + repo if repo else ''}: {len(failed)} failing id(s), self-reported "
                "(nothing was run)")
    return update_ledger(a.path, change)


def cmd_command(a) -> int:
    if a.repo is not None and a.op != "baseline":
        refuse("--repo goes with `command baseline`")
    if a.op == "add":
        a.gate = list(dict.fromkeys(a.gate))
        return cmd_command_add(a)
    if a.index is None:
        refuse(f"{a.op} needs --index N")
    if a.op == "baseline":
        return cmd_command_baseline(a)
    if len(a.gate) != 1 or a.gate[0] not in GATES:
        refuse(f"supersede takes one gate from {', '.join(GATES)}")
    a.gate = a.gate[0]

    def change(led):
        cmds, c = command_at(led, a.gate, a.index)
        later = [x for x in cmds[a.index:] if isinstance(x, dict) and not is_superseded(x)
                 and x.get("type") == c.get("type") and x.get("exit_code") == 0]
        if c.get("exit_code") != 0 or not later:
            if c.get("exit_code") != 0 and not later:
                refuse(f"command #{a.index} failed and no later {c.get('type')} command in {a.gate} passed: "
                       "rerun it with `exec` first; a failure can't be superseded by nothing")
        if c.get("exit_code") != 0 and c.get("recorded_by") in ("exec", "nested-exec"):
            # 126/127 = the command never started (typo, not executable): a corrected line may replace it
            measured = [x for x in later if x.get("recorded_by") == "exec"]
            if not measured:
                refuse(f"command #{a.index} failed under `exec`: only a later pass measured by `exec` can replace it, "
                       "not a self-reported or nested one")
            if c.get("exit_code") not in (126, 127) and all(
                    same_command(x.get("cmd")) != same_command(c.get("cmd")) for x in measured):
                if not a.quote:
                    refuse(f"command #{a.index} failed under `exec` and no later run of the same command passed: rerun "
                           "it, or replace it with a different command only on the user's approval (--quote \"<their "
                           "words>\"). A command that never started (exit 126/127) may simply be corrected")
                c["superseded_quote"] = real_text("--quote", a.quote, MIN_QUOTE)
        c["superseded"] = True
        c["superseded_at"] = now_iso()
        c["superseded_reason"] = real_text("--reason", a.reason)
        return f"{a.gate} command #{a.index} superseded: `{c.get('cmd')}`"
    return update_ledger(a.path, change)


def cmd_followup(a) -> int:
    def change(led):
        text = real_text("--text", a.text, 5)
        ledger_list(led, "followups").append({"text": text, "at": now_iso()})
        return f"followup recorded (for the user, not done in this run): {text[:80]}"
    return update_ledger(a.path, change)


def cmd_note(a) -> int:
    def change(led):
        text = real_text("--text", a.text, 5)
        if len(text) > MAX_NOTE:
            refuse(f"--text is {len(text)} characters; keep a note within {MAX_NOTE}")
        ledger_list(led, "notes").append(text)
        return f"note recorded: {text[:80]}"
    return update_ledger(a.path, change)


def cmd_spawn(a) -> int:
    def change(led):
        spawns = ledger_list(led, "spawns")
        entry = {"id": next_id(spawns, "S"), "role": a.role, "model": a.model,
                 "cycle": led.get("cycles", 0) if a.cycle is None else a.cycle, "resumed": a.resumed, "at": now_iso()}
        if a.agent_id:
            entry["agent_id"] = a.agent_id
        spawns.append(entry)
        return f"spawn {entry['id']}: {a.role} on {a.model}" + (" (resumed)" if a.resumed else "")
    return update_ledger(a.path, change)


def minutes(since: dt.datetime | None) -> int | None:
    return None if since is None else max(0, round((dt.datetime.now() - since).total_seconds() / 60))


def cmd_status(a) -> int:
    """One screen for the user: where the run is, how long it has taken, what is open."""
    p = resolve(a.path)
    led = load(p)
    hist = led.get("phase_history") if isinstance(led.get("phase_history"), list) else []
    entered = _ts(hist[-1].get("at")) if hist and isinstance(hist[-1], dict) else None
    tb = led.get("timebox_minutes")
    total = minutes(_ts(led.get("created")))
    findings = [f for f in (led.get("findings") if isinstance(led.get("findings"), list) else []) if isinstance(f, dict)]
    open_f = [f for f in findings if f.get("status") == "open"]
    blocking = [f for f in open_f if f.get("severity") in BLOCKING]
    decisions = [d for d in (led.get("decisions") if isinstance(led.get("decisions"), list) else [])
                 if isinstance(d, dict) and d.get("status") == "pending"]
    print(f"{p.parent.name}: {led.get('task')}")
    box = f" of {tb} min timebox" if type(tb) is int else ""
    cycles, cap = led.get("cycles"), effective_max_cycles(led)
    print(f"phase {led.get('phase')} ({minutes(entered)} min in phase) · {total} min{box} · "
          f"cycle {cycles}/{cap} · outcome {led.get('outcome')}")
    print(f"open findings {len(open_f)} ({len(blocking)} blocking) · pending decisions {len(decisions)} · "
          f"followups {len(led.get('followups') or [])}")
    for text in (led.get("in_scope") or []) if isinstance(led.get("in_scope"), list) else []:
        print(f"in scope: {str(text)[:100]}")
    running = read_marker(p.parent / ".exec.running")
    if running:
        print(f"running: {running.get('gate')} `{running.get('cmd')}` for {minutes(_ts(running.get('started')))} min")
    else:
        last = None
        for g, gate in (led.get("gates") or {}).items():
            for c in (gate.get("commands") or []) if isinstance(gate, dict) else []:
                if isinstance(c, dict) and not is_superseded(c) and c.get("exit_code") is not None:
                    last = (g, c)  # the ledger lists commands in the order they ran within a gate
        if last:
            print(f"last command: {last[0]} `{last[1].get('cmd')}` exit {last[1].get('exit_code')}")
    if type(tb) is int and total is not None and total > tb:
        print(f"OVER TIMEBOX: {total} min used of {tb}")
    if led.get("outcome") == "IN_PROGRESS" and type(cycles) is int and type(cap) is int and cycles > 0:
        if cycles == cap:
            print(f"LAST CYCLE: {cycles}/{cap}. If a medium or higher finding will be left, ask the user now "
                  "(`run decide --changes cycles`)")
        elif cycles > cap:
            print(f"OVER THE CYCLE LIMIT: {cycles}/{cap}. Only the user can extend it "
                  "(`run decide --extend-cycles N`)")
    idle = minutes(_ts(led.get("last_seen")) or entered)
    if led.get("outcome") == "IN_PROGRESS" and idle is not None and idle >= STALE_MINUTES:
        print(f"STALE: no activity for {idle // 60} h. Resume it, or end it with "
              f"`run close --outcome INCOMPLETE|BLOCKED --reason \"...\"`")
    return 0


def cmd_close(a) -> int:
    """Set the final outcome. COMPLETE only if the ledger would pass `check` with it; releases nothing."""
    if a.outcome != "COMPLETE" and not a.reason:
        refuse(f"--reason is required for {a.outcome}")

    def change(led):
        if led.get("outcome") != "IN_PROGRESS":
            refuse(f"run is already {led.get('outcome')}; nothing to close")
        if a.outcome == "COMPLETE":
            errors, _ = validate({**led, "outcome": "COMPLETE"})
            if errors:
                refuse("cannot close as COMPLETE:\n  " + "\n  ".join(errors))
        led["outcome"] = a.outcome
        led["phase"] = "done"
        ledger_list(led, "phase_history").append(phase_entry(led, "done"))
        if a.reason:
            ledger_list(led, "notes").append(f"closed {a.outcome}: {a.reason}")
        return f"closed: {a.outcome}"
    return update_ledger(a.path, change)


def cmd_check(a) -> int:
    p = resolve(a.path)
    led = load(p)
    errors, warnings = validate(led)
    if getattr(a, "final", False) and led.get("outcome") == "IN_PROGRESS":
        errors.append("outcome is still IN_PROGRESS: set COMPLETE (every gate and AC done), INCOMPLETE or BLOCKED "
                      "before you report, or end the run with `run close`")
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")
    if errors:
        print(f"\nFAILED: {len(errors)} problem(s) in {p}")
        return 1
    print(f"OK: {p}")
    return 0


def cmd_render(a) -> int:
    p = resolve(a.path)
    led = load(p)
    errors, _ = validate(led)
    cx = f" · **Complexity:** {led['complexity']}" if led.get("complexity") else ""
    print(f"**Task:** {led.get('task')}  \n**Mode:** {led.get('mode')}{cx} · **Kind:** {led.get('kind')} · "
          f"**Cycles:** {led.get('cycles')}/{effective_max_cycles(led)} · **Outcome:** {led.get('outcome')}\n")
    if "phase" in led:
        print(f"**Phase:** {led.get('phase')}\n")
    hist = [h for h in (led.get("phase_history") if isinstance(led.get("phase_history"), list) else [])
            if isinstance(h, dict)]
    if hist:
        print("**Phase timeline** (phase, cycle, time)")
        for h in hist:
            cycle = h["cycle"] if type(h.get("cycle")) is int else "—"
            print(f"- {h.get('phase')} · cycle {cycle} · {h.get('at')}")
        print()
    acs = led.get("acceptance_criteria")
    if isinstance(acs, list) and acs:
        print("**Acceptance criteria**")
        for i, ac in enumerate(acs, 1):
            if isinstance(ac, dict):
                text = f"{ac.get('id', '')} {ac.get('text')}: {ac.get('status', '?')}".strip()
                if ac.get("entry_point"):
                    text += f" (entry point: {' '.join(str(ac['entry_point']).split())})"
            else:
                text = str(ac)
            print(f"{i}. {text}")
        print()
    print("| Gate | Status | Evidence |\n|---|---|---|")
    gates = led.get("gates") if isinstance(led.get("gates"), dict) else {}
    for g, name in GATES.items():
        if g == "G7" and g not in gates:
            continue  # ledgers from before G7
        gate = gates.get(g) if isinstance(gates.get(g), dict) else {}
        ev = " ".join(str(gate.get("evidence") or "—").split())
        cmd_list = gate.get("commands") if isinstance(gate.get("commands"), list) else []
        cmds = "; ".join(f"`{c.get('cmd')}`→{c.get('exit_code')}" + (" (weak)" if c.get("weak") else "")
                         + (f" (in {' '.join(str(c['repo']).split())})" if c.get("repo") else "")
                         + (" (superseded)" if c.get("superseded") else "")
                         for c in cmd_list if isinstance(c, dict))
        if cmds:
            ev = f"{ev} ({cmds})"
        if gate.get("reason_code"):
            ev = f"[{gate['reason_code']}] {ev}"
        if gate.get("ref"):
            ev = f"[ref {gate['ref']}] {ev}"
        ev = ev.replace("|", "\\|")
        print(f"| {g} {name} | {gate.get('status', '?')} | {ev} |")
    findings = [f for f in (led.get("findings") if isinstance(led.get("findings"), list) else []) if isinstance(f, dict)]
    if findings:
        print("\n| ID | Sev | Status | Source | Location | Summary |\n|---|---|---|---|---|---|")
        order = {s: i for i, s in enumerate(SEVERITIES)}
        for f in sorted(findings, key=lambda f: order.get(f.get("severity"), 9)):
            summary = " ".join(str(f.get("actual", "")).split())[:90]
            if f.get("status") == "invalid":
                summary = f"not a real finding: {' '.join(str(f.get('resolution', '')).split())[:90]}"
            summary = summary.replace("|", "\\|")
            source = [str(f["source_review"])] if f.get("source_review") else []
            source += [f"c{f['cycle']}"] if type(f.get("cycle")) is int else []
            source = " ".join(" ".join(source).split()).replace("|", "\\|") or "—"
            print(f"| {f.get('id')} | {f.get('severity')} | {f.get('status')} | {source} | "
                  f"`{str(f.get('location')).replace('|', chr(92) + '|')}` | {summary} |")
    hard = [f for f in findings if isinstance(f.get("hardening"), dict) and f.get("status") != "invalid"]
    if hard:
        print("\n**Hardening proposals**")
        for f in hard:
            print(f"- {f.get('id')} [{f['hardening'].get('layer')}] {f['hardening'].get('proposal')}")
    one_line = lambda v: " ".join(str(v).split()).replace("|", "\\|")
    for base in filter(well_formed_baseline, baselines(led)):
        where = f" in {one_line(base['repo'])}" if base.get("repo") else ""
        print(f"\n**Baseline** (self-reported ids): `{one_line(base['cmd'])}` at {str(base.get('ref'))[:12]}{where}, "
              f"{len(base['failed'])} failing" + "".join(f"\n- {one_line(x)}" for x in base["failed"][:20]))
    spawns = [x for x in (led.get("spawns") if isinstance(led.get("spawns"), list) else []) if isinstance(x, dict)]
    if spawns:
        print("\n| Spawn | Role | Model | Cycle | Agent | Resumed |\n|---|---|---|---|---|---|")
        for x in spawns:
            cells = [one_line("—" if x.get(k) in (None, "") else x[k]) for k in ("id", "role", "model", "cycle", "agent_id")]
            print(f"| {' | '.join(cells)} | {'yes' if x.get('resumed') is True else 'no'} |")
    decisions = [x for x in (led.get("decisions") if isinstance(led.get("decisions"), list) else [])
                 if isinstance(x, dict)]
    if decisions:
        print("\n| Decision | Level | Status | Source | Tag | Question |\n|---|---|---|---|---|---|")
        for d in decisions:
            cells = [one_line(d.get(k) or "—") for k in ("id", "level", "status", "source", "tag", "question")]
            print(f"| {' | '.join(cells)} |")
    auths = [x for x in (led.get("authorizations") if isinstance(led.get("authorizations"), list) else [])
             if isinstance(x, dict)]
    if auths:
        print("\n**Authorizations**")
        for au in auths:
            blanket = ", blanket quote" if au.get("quote_scope") == "blanket" else ""
            asked = f" to the question \"{one_line(au['question'])}\"" if au.get("question") else ""
            print(f"- {au.get('action')} {one_line(au.get('target') or 'any target')} ({au.get('source')}{blanket}): "
                  f"\"{one_line(au.get('quote') or '')}\"{asked}")
    acts = [x for x in (led.get("actions") if isinstance(led.get("actions"), list) else []) if isinstance(x, dict)]
    if acts:
        print("\n| Action | Target | Ref / URL | Exit |\n|---|---|---|---|")
        for ac in acts:
            where = " ".join(one_line(ac.get(k)) for k in ("ref", "url") if ac.get(k)) or "—"
            if ac.get("repo"):
                where += f" in {one_line(ac['repo'])}"
            print(f"| {one_line(ac.get('action'))}{' (production)' if ac.get('production') is True else ''} | "
                  f"{one_line(ac.get('target') or '—')} | {where} | {one_line(ac.get('exit'))} |")
    skips = [x for x in (led.get("skipped") if isinstance(led.get("skipped"), list) else []) if isinstance(x, dict)]
    if skips:
        print("\n**Skipped release steps** (authorized, deliberately not done)")
        for x in skips:
            print(f"- {one_line(x.get('action'))}{' ' + one_line(x['target']) if x.get('target') else ''}: "
                  f"{one_line(x.get('reason'))}")
    print(f"\nLedger check: {'OK' if not errors else 'FAILED — ' + '; '.join(errors)}")
    return 0


def cmd_latest(a) -> int:
    problem = runs_area_problem(git_root())
    if problem:
        refuse(f"cannot pick the newest run: {problem}")
    print(latest_run() or "")
    return 0


def phase_minutes(led: dict) -> dict:
    """Minutes spent in each phase, from phase_history timestamps (the last, current phase has no end)."""
    hist = [h for h in (led.get("phase_history") if isinstance(led.get("phase_history"), list) else [])
            if isinstance(h, dict) and _ts(h.get("at"))]
    out: dict = {}
    for cur, nxt in zip(hist, hist[1:]):
        if isinstance(cur.get("phase"), str):
            out[cur["phase"]] = out.get(cur["phase"], 0) + (_ts(nxt["at"]) - _ts(cur["at"])).total_seconds() / 60
    return out


def clean_run(led: dict) -> dict:
    """Keep only well-typed fields so one hand-edited ledger can't break the aggregate."""
    text = lambda v: v if isinstance(v, str) else None
    findings = led.get("findings") if isinstance(led.get("findings"), list) else []
    out = {k: text(led.get(k)) for k in ("kind", "mode", "outcome")}
    out["cycles"] = led.get("cycles") if type(led.get("cycles")) is int else None
    out["gates"] = led.get("gates") if isinstance(led.get("gates"), dict) else {}
    out["phase_minutes"] = phase_minutes(led)
    out["spawns"] = [str(x.get("model")) for x in (led.get("spawns") if isinstance(led.get("spawns"), list) else [])
                     if isinstance(x, dict)]
    out["findings"] = [{"severity": text(f.get("severity")), "category": text(f.get("category")),
                        "hardening": f.get("hardening") if isinstance(f.get("hardening"), dict) else None}
                       for f in findings if isinstance(f, dict) and f.get("status") != "invalid"]
    return out


def cmd_stats(a) -> int:
    root = git_root()
    problem = symlink_problem(root)
    if problem:
        refuse(problem)
    d = runs_dir()
    tracked = tracked_under_etk(root)
    paths = sorted(x for x in d.glob("*/gates.json")
                   if not x.parent.is_symlink() and not x.is_symlink() and not is_tracked(x, root, tracked)) \
        if d.exists() else []
    if a.last is not None:
        if a.last < 1:
            print("--last must be >= 1", file=sys.stderr)
            return 2
        paths = paths[-a.last:]
    runs, warns = [], []
    for p in paths:
        try:
            led = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(led, dict):
                raise ValueError("not an object")
            runs.append(clean_run(led))
        except (OSError, ValueError, TypeError, AttributeError) as e:
            warns.append(f"skipped {p.parent.name}: {e}")
    cnt = lambda key: dict(Counter(str(r.get(key)) for r in runs))
    cycles = [r["cycles"] for r in runs if type(r.get("cycles")) is int]
    per_run = [[f for f in (r.get("findings") or []) if isinstance(f, dict)] for r in runs]
    sev = Counter(f.get("severity") for fs in per_run for f in fs)
    cats: dict = {}
    for i, fs in enumerate(per_run):
        for f in fs:
            c = f.get("category")
            if not isinstance(c, str) or not c.strip():
                continue
            e = cats.setdefault(c, {"findings": 0, "runs": set(), "sev": set(), "proposals": []})
            e["findings"] += 1
            e["runs"].add(i)
            e["sev"].add(f.get("severity"))
            h = f.get("hardening")
            if isinstance(h, dict) and h.get("proposal"):
                pr = f"[{h.get('layer')}] {h['proposal']}"
                if pr not in e["proposals"]:
                    e["proposals"].append(pr)
    ranked = sorted(cats.items(), key=lambda kv: (-kv[1]["findings"], kv[0]))
    top = [{"category": c, "findings": e["findings"], "runs": len(e["runs"])} for c, e in ranked[:8]]
    ratchet = [{"category": c, "runs": len(e["runs"]), "proposals": e["proposals"]} for c, e in ranked
               if len(e["runs"]) >= 2 and e["sev"] & {"medium", "high", "critical"}]
    n = len(runs)
    avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
    half = n // 2
    old, new = avg([len(x) for x in per_run[:half]]), avg([len(x) for x in per_run[half:]])
    trend = "n/a" if old is None or new is None else "down" if new < old - 0.25 else "up" if new > old + 0.25 else "flat"
    bf = [r for r in runs if needs_runtime(r)]
    out = {
        "runs": n, "by_kind": cnt("kind"), "by_mode": dict(Counter(MODE_ALIASES.get(str(r.get("mode")), str(r.get("mode"))) for r in runs)), "by_outcome": cnt("outcome"),
        "avg_cycles": avg(cycles),
        "avg_minutes_by_phase": {ph: avg([r["phase_minutes"][ph] for r in runs if ph in r.get("phase_minutes", {})])
                                 for ph in PHASES if any(ph in r.get("phase_minutes", {}) for r in runs)},
        "spawns_by_model": dict(Counter(m for r in runs for m in r.get("spawns", []))),
        "findings_by_severity": {s: sev[s] for s in SEVERITIES if sev[s]},
        "top_categories": top, "ratchet_candidates": ratchet,
        "trust": {
            "complete_share": round(sum(r.get("outcome") == "COMPLETE" for r in runs) / n, 2) if n else None,
            "blocking_per_run": avg([sum(f.get("severity") in BLOCKING for f in fs) for fs in per_run]),
            "findings_per_run_older": old, "findings_per_run_newer": new, "trend": trend,
            "runtime_verified_share": round(sum(map(runtime_verified, bf)) / len(bf), 2) if bf else None,
        },
        "warnings": warns,
    }
    if a.json:
        print(json.dumps(out, indent=2))
        return 0
    for w in warns:
        print(f"warning: {w}", file=sys.stderr)
    fmt = lambda m: ", ".join(f"{k} {v}" for k, v in m.items()) or "—"
    t = out["trust"]
    pct = lambda x: "n/a" if x is None else f"{round(x * 100)}%"
    print(f"## ETK stats ({n} run(s))\n")
    if not n:
        return 0
    print(f"- kind: {fmt(out['by_kind'])}\n- mode: {fmt(out['by_mode'])}\n- outcome: {fmt(out['by_outcome'])}\n"
          f"- avg cycles: {out['avg_cycles']}\n- avg minutes by phase: {fmt(out['avg_minutes_by_phase'])}\n"
          f"- spawns by model: {fmt(out['spawns_by_model'])}\n- findings by severity: {fmt(out['findings_by_severity'])}")
    print("\n**Top categories** (findings / runs)")
    print("\n".join(f"- {c['category']}: {c['findings']} / {c['runs']}" for c in top) or "- none")
    print("\n**Ratchet candidates** (>=2 runs, severity >= medium)")
    for r in ratchet:
        print(f"- {r['category']} ({r['runs']} runs)" + "".join(f"\n  - proposal: {p}" for p in r["proposals"]))
    if not ratchet:
        print("- none")
    print(f"\n**Trust indicators**\n- complete: {pct(t['complete_share'])}\n- blocking findings/run: {t['blocking_per_run']}\n"
          f"- findings/run older half {t['findings_per_run_older']} -> newer half {t['findings_per_run_newer']}: {t['trend']}\n"
          f"- full-mode build/fix/improve-ui runs verified by running: {pct(t['runtime_verified_share'])}")
    return 0


class Parser(argparse.ArgumentParser):
    """Says what is wrong first, in one line (with the valid values), instead of a usage dump."""

    def error(self, message):
        self.exit(2, f"etk_run: error: {message}\n(`{self.prog} -h` shows the usage)\n")


def main() -> int:
    ap = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("task")
    i.add_argument("--complexity", choices=COMPLEXITIES, default=None,
                   help="tiny (1-2 obvious files: the Lead alone), standard, or large (independent modules). "
                        "Independent of --risk: a tiny auth change still gets an independent reviewer")
    i.add_argument("--mode", choices=MODES + sorted(MODE_ALIASES), default="lean",
                   help="lean (default) or full; a --risk tag makes it full. small/medium/large still work")
    i.add_argument("--risk", default=None, metavar="TAGS",
                   help=f"comma list of {', '.join(RISKS)}: any of them turns on full mode. Without it, risk words in the "
                        "task text are detected; `none` turns that off")
    i.add_argument("--kind", choices=["build", "fix", "review", "test", "improve-ui", "ship"], default="build")
    i.add_argument("--max-cycles", type=int, default=None, help="default: project config max_cycles, else 3")
    i.add_argument("--timebox", default=None, metavar="45m|2h",
                   help="soft time limit: status and check say so when the run goes past it")
    i.add_argument("--scope", action="append", default=[], metavar="TEXT",
                   help="what the user asked for, in their words (repeatable); shown by `status`. Work "
                        "outside it goes to `followup add`; `decide --changes scope` can't be autonomous")
    i.set_defaults(fn=cmd_init)
    for name, fn in (("check", cmd_check), ("render", cmd_render), ("ready", cmd_ready)):
        s = sub.add_parser(name)
        s.add_argument("path", nargs="?")
        s.set_defaults(fn=fn)
    sub.choices["check"].add_argument("--final", action="store_true",
                                      help="also fail while the outcome is IN_PROGRESS (run it before the report)")
    cl = sub.add_parser("close", help="set the final outcome; COMPLETE only if the ledger supports it (releases nothing)")
    cl.add_argument("--outcome", required=True, choices=["COMPLETE", "INCOMPLETE", "BLOCKED"])
    cl.add_argument("--reason", default="", help="required unless COMPLETE")
    cl.add_argument("path", nargs="?", metavar="RUN")
    cl.set_defaults(fn=cmd_close)
    ex = sub.add_parser("exec", help="run a command and record its real exit code in a gate")
    ex.add_argument("gate")
    ex.add_argument("--type", choices=sorted(COMMAND_TYPES), default="test")
    ex.add_argument("--run", default=None, metavar="RUN_DIR", help="default: the newest run")
    ex.add_argument("--weak", action="store_true", help="a dry run, fake or inner call, not the real entry point")
    ex.set_defaults(fn=cmd_exec)
    st = sub.add_parser("stats")
    st.add_argument("--json", action="store_true")
    st.add_argument("--last", type=int, default=None, metavar="N")
    st.set_defaults(fn=cmd_stats)
    l = sub.add_parser("latest")
    l.set_defaults(fn=cmd_latest)
    ph = sub.add_parser("phase", help="move the run to a phase")
    ph.add_argument("name", metavar="{" + ",".join(PHASES) + "}")
    au = sub.add_parser("authorize", help="record the user's permission for a release action")
    au.add_argument("--action", required=True, choices=RELEASE_ACTIONS)
    au.add_argument("--source", required=True, choices=sorted(AUTH_SOURCES))
    au.add_argument("--quote", default="", help="the user's verbatim words (required unless --source profile)")
    au.add_argument("--target", default="")
    au.add_argument("--question", default="",
                    help="what you asked the user, naming the action and target; lets a short answer be recorded")
    au.add_argument("--quote-scope", choices=["blanket"], default=None,
                    help="the quote is a general permission that names neither the action nor its target")
    au.add_argument("--retroactive", action="store_true",
                    help="the user said yes before the step was recorded: date the authorization just before it")
    au.add_argument("--condition", default="pass")
    au.add_argument("--data", default=None, metavar="DIR", help="plugin data dir; required for --source profile")
    ac = sub.add_parser("act", help="record a release action that was performed")
    ac.add_argument("--action", required=True, choices=RELEASE_ACTIONS)
    for opt in ("--target", "--ref", "--url", "--command"):
        ac.add_argument(opt, default="")
    ac.add_argument("--repo", default=None, metavar="DIR",
                    help="for a commit: the git work tree it was made in, when not this one")
    ac.add_argument("--base", default="", help="for a PR: the branch it targets (--target is its source branch)")
    ac.add_argument("--exit", required=True, type=int)
    ac.add_argument("--production", action="store_true")
    ac.add_argument("--data", default=None, metavar="DIR",
                    help="plugin data dir: required for deploy/rollback (a target the profile marks production "
                         "is recorded as production) and for a push or PR the profile authorized (its binding "
                         "is re-checked)")
    ac.add_argument("--force-record", action="store_true",
                    help="record a step that already happened although `ready` fails (gates_ok false) or the "
                         "profile's binding moved (binding_ok false); `check` fails both. Also records one whose "
                         "commit ref or PR url/base is unknown")
    sk = sub.add_parser("skip", help="record that an authorized pr, merge, tag or deploy was deliberately not done")
    sk.add_argument("--action", required=True, choices=OWED_ACTIONS)
    sk.add_argument("--target", default="", help="the authorization's target; leave out if it has none")
    sk.add_argument("--reason", required=True, help="why it was not done")
    pf = sub.add_parser("preflight", help="right before a push or PR: ready, plus the profile binding re-check")
    pf.add_argument("--action", required=True, choices=["commit", "push", "pr"])
    pf.add_argument("--data", default=None, metavar="DIR", help="plugin data dir; needed when the profile authorized it")
    pf.add_argument("path", nargs="?", metavar="RUN")
    pf.set_defaults(fn=cmd_preflight)
    de = sub.add_parser("decide", help="record or update a decision by id")
    de.add_argument("--id", required=True)
    de.add_argument("--level", default=None, choices=sorted(DECISION_LEVELS), help="required for a new id")
    de.add_argument("--question", default=None, help="required for a new id")
    de.add_argument("--options", default=None, help='"a|b|c"')
    de.add_argument("--recommended", default=None)
    de.add_argument("--source", default=None, choices=["planner"], help="who made the decision, when not the Lead")
    de.add_argument("--tag", default=None, choices=["security", "behavior"],
                    help="what the decision touches, so a reviewer checks it")
    de.add_argument("--status", default=None, choices=sorted(DECISION_STATUSES))
    de.add_argument("--answer-quote", default=None)
    de.add_argument("--changes", choices=["scope", "cycles"], default=None,
                    help="this decision changes the agreed scope or the cycle limit: never autonomous")
    de.add_argument("--extend-cycles", type=int, default=None, metavar="N",
                    help="raise max_cycles to N; needs --status approved and the user's --answer-quote")
    for s, fn in ((ph, cmd_phase), (au, cmd_authorize), (ac, cmd_act), (sk, cmd_skip), (de, cmd_decide)):
        s.add_argument("path", nargs="?", metavar="RUN")
        s.set_defaults(fn=fn)
    fi = sub.add_parser("finding", help="add, import, update or resolve findings (instead of editing gates.json)")
    fi.add_argument("op", choices=["add", "import", "update", "resolve"])
    fi.add_argument("--file", default=None, metavar="F.json",
                    help="import: a JSON list of findings (quality/findings.md); needs --source-review and --cycle")
    for opt in ("--id", "--severity", "--location", "--evidence", "--expected", "--actual", "--remediation",
                "--status", "--resolution", "--category", "--source-review", "--parent-finding",
                "--hardening-layer", "--hardening-proposal"):
        fi.add_argument(opt, default=None)
    fi.add_argument("--cycle", type=int, default=None)
    fi.add_argument("--accepted-by-user", action="store_true")
    ac_ = sub.add_parser("ac", help="set an acceptance criterion's text or status")
    ac_.add_argument("op", choices=["set"])
    ac_.add_argument("--id", required=True, action="append", help="repeat with --text to set several at once")
    ac_.add_argument("--text", action="append", default=None)
    ac_.add_argument("--evidence", default=None)
    ac_.add_argument("--entry-point", action="append", default=None, metavar="TEXT",
                     help="the route, task or command the criterion must be proven through; one per --id")
    ac_.add_argument("--status", choices=["open", "partial", "met", "unmet"], default=None)
    ga = sub.add_parser("gate", help="settle a gate with real evidence (instead of editing gates.json)")
    ga.add_argument("op", choices=["set"])
    ga.add_argument("gate", nargs="+")
    ga.add_argument("--status", required=True)
    for opt in ("--evidence", "--reason-code", "--ref"):
        ga.add_argument(opt, default=None)
    co = sub.add_parser("command", help="supersede a failed command that was rerun, add a test run done directly, "
                                        "or attach failing test ids to compare with the baseline")
    co.add_argument("op", choices=["supersede", "add", "baseline"])
    co.add_argument("gate", nargs="+")
    co.add_argument("--index", type=int, default=None, help="supersede, baseline: 1-based position in the gate's commands")
    co.add_argument("--reason", default="", help="supersede: why the record no longer counts; baseline: why flaky")
    co.add_argument("--repo", default=None, metavar="DIR",
                    help="baseline: the git work tree the command ran in, when not this one")
    co.add_argument("--failed", action="extend", nargs="+", metavar="ID", help="baseline: test ids that failed (self-reported)")
    co.add_argument("--flaky", action="extend", nargs="+", metavar="ID", help="baseline: failing ids that are flaky")
    co.add_argument("--cmd", dest="ran", default=None, help="add: the command that ran")
    co.add_argument("--exit", type=int, default=None, help="add: its exit code")
    co.add_argument("--type", default="test", help="add: test, lint, typecheck, build, runtime, e2e, static or other")
    co.add_argument("--tail", default=None, help="add: the last line of its output, as seen")
    co.add_argument("--weak", action="store_true", help="add: a dry run, fake or inner call, not the real entry point")
    co.add_argument("--quote", default=None,
                    help="supersede: the user's words approving that a different command replaces a failed one")
    bl = sub.add_parser("baseline", help="record what already fails on the base commit (runs nothing)")
    bl.add_argument("op", choices=["record"])
    bl.add_argument("--ref", required=True, help="the base commit")
    bl.add_argument("--repo", default=None, metavar="DIR", help="the git work tree --ref is in, when not this one")
    bl.add_argument("--cmd", dest="ran", required=True, help="the command that was run there")
    bl.add_argument("--failed", action="extend", nargs="*", metavar="ID", help="test ids that failed there (self-reported)")
    fu = sub.add_parser("followup", help="park work that is outside the agreed scope, for the user to decide")
    fu.add_argument("op", choices=["add"])
    fu.add_argument("--text", required=True)
    no = sub.add_parser("note", help="note an event worth keeping, such as a resume after a crash")
    no.add_argument("op", choices=["add"])
    no.add_argument("--text", required=True)
    sp = sub.add_parser("spawn", help="note which role ran on which model")
    sp.add_argument("--role", required=True)
    sp.add_argument("--model", required=True)
    sp.add_argument("--cycle", type=int, default=None, help="default: the ledger's cycles")
    sp.add_argument("--agent-id", default=None)
    sp.add_argument("--resumed", action="store_true", help="a follow-up to an agent that was already running")
    stt = sub.add_parser("status", help="phase, time spent, open findings, the command running now")
    for s_, fn in ((fi, cmd_finding), (ac_, cmd_ac), (ga, cmd_gate), (co, cmd_command), (fu, cmd_followup),
                   (sp, cmd_spawn), (no, cmd_note), (bl, cmd_baseline),
                   (stt, cmd_status)):
        s_.add_argument("path", nargs="?", metavar="RUN")
        s_.set_defaults(fn=fn)
    for s_ in sub.choices.values():
        if any(x.dest == "path" for x in s_._actions):
            s_.add_argument("--run", dest="run_dir", default=None, metavar="RUN_DIR",
                            help="the same as the positional run directory")
    argv = sys.argv[1:]
    cmd: list[str] = []
    if argv[:1] == ["exec"] and "--" in argv:  # everything after `--` is the command, untouched by argparse
        i = argv.index("--")
        argv, cmd = argv[:i], argv[i + 1:]
    a = ap.parse_args(argv)
    a.cmd = cmd
    if getattr(a, "run_dir", None) is not None:
        if a.path:
            ap.error("give the run directory once: positionally or with --run")
        a.path = a.run_dir
    if a.fn in (cmd_authorize, cmd_act, cmd_preflight, cmd_ready) and not a.path:
        warn_other_live_runs()
    return a.fn(a)


if __name__ == "__main__":
    etk_profile.utf8_stdio()
    sys.exit(main())
