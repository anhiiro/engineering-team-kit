#!/usr/bin/env python3
"""Session handoff: one small checkpoint per session, so a fresh session picks up where an old one stopped.

    etk.sh handoff save --session SID      < JSON   update this session's checkpoint (only the keys given)
    etk.sh handoff show [--session SID]             print a checkpoint card (default: what a new session sees)
    etk.sh handoff hook start|stop|end    < hook    Claude Code's SessionStart / Stop / SessionEnd hooks
    etk.sh handoff allow                  < hook    PreToolUse: let the main session run `handoff save|show`

Checkpoints live in `.etk/handoff/<session>.json` of the work tree (git-excluded, one per worktree, one file
per session, so concurrent sessions never write the same file). The model writes only what it alone knows
(objective, next steps, pending questions); the hooks add the git state and the etk run summary themselves,
with no extra model call. Stop asks for a checkpoint at most once per working-tree state; it never asks
twice in a row (`stop_hook_active`). Nothing here holds a transcript.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import time
import contextlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import etk_run  # noqa: E402  (same directory: git calls, the lock, atomic replace, .git/info/exclude)

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SID = re.compile(r"[A-Za-z0-9_-]{1,64}")
TEXT = ("stream", "status", "objective", "scope")
LISTS = ("constraints", "done", "checks", "remaining", "blockers", "next", "files", "refs")
KEYS = set(TEXT) | set(LISTS) | {"decisions", "pending", "resolve", "drop", "continues"}
STATUSES = {"active", "paused", "done"}
MAX_STR, MAX_ITEMS, MAX_CHARS = 400, 12, 6000  # ~1,500 tokens for the whole card
GIT_TIMEOUT = [8]        # hooks lower it: a slow repo skips the checkpoint, it never stalls the session
LOCK_TRIES = [100]       # 0.1 s each; hooks wait about 1 s
LIVE_MINUTES = 30        # a checkpoint saved this recently by a session that hasn't ended may still be in use
KEEP_DAYS, DONE_DAYS, KEEP_FILES = 30, 3, 20
SHOWN_DAYS = 14


class Refused(Exception):
    pass


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t: dt.datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def parse(s) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def age(s) -> str:
    t = parse(s)
    if t is None:
        return "?"
    m = max(0, int((now() - t).total_seconds() // 60))
    return f"{m} min" if m < 90 else f"{m // 60} h" if m < 48 * 60 else f"{m // 1440} d"


def minutes_since(s) -> float:
    t = parse(s)
    return float("inf") if t is None else (now() - t).total_seconds() / 60


# --- where, and the state of the work tree ---------------------------------------------------------------

def git_call(root: Path, args: list):
    """git without optional locks (a status refresh must never hold index.lock against the user's commit)."""
    return etk_run.run_git(args, root, timeout=GIT_TIMEOUT[0], env=etk_run.git_env(GIT_OPTIONAL_LOCKS="0"))


def git(root: Path, *args: str) -> str | None:
    out = git_call(root, list(args))
    return out.stdout.strip() if out is not None and out.returncode == 0 else None


def project_root(cwd: str | None) -> Path:
    base = Path(cwd or os.getcwd())
    top = git(base, "rev-parse", "--show-toplevel") if base.is_dir() else None
    return Path(top) if top else base


def handoff_dir(root: Path) -> Path:
    return root / ".etk" / "handoff"


def own_ledger(root: Path, name: str | None) -> dict | None:
    """A run ledger this machine's etk wrote: a real (not linked) file, signed with the local ledger key. A
    ledger that came with the repository, or was edited by hand, is never shown to the model."""
    if not name or not re.fullmatch(r"[\w.-]+", name) or name in (".", ".."):
        return None
    g = root / ".etk" / "runs" / name / "gates.json"
    try:
        if any(etk_run.is_link(x) for x in (root / ".etk", g.parent.parent, g.parent, g)):
            return None
        led = json.loads(g.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(led, dict) or not etk_run.is_signed(led) or etk_run.integrity(g, led) is not None:
        return None
    return led


def live_run(root: Path) -> tuple[str, dict] | None:
    """The run `.etk/current` names, with its ledger, while it is IN_PROGRESS."""
    try:
        f = root / ".etk" / "current"
        name = None if etk_run.is_link(f) else f.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    led = own_ledger(root, name)
    return (name, led) if led is not None and led.get("outcome") == "IN_PROGRESS" else None


def tree_state(root: Path) -> dict:
    """Branch, HEAD, the changed files, and a fingerprint that moves when any of them (or the live run) changes."""
    branch = git(root, "symbolic-ref", "--short", "-q", "HEAD")
    head = git(root, "rev-parse", "--short=10", "HEAD")
    if head is None and branch is None:
        return {"git": False}
    raw = git_call(root, ["status", "--porcelain=v1", "-z", "--untracked-files=normal"])
    parts = (raw.stdout if raw is not None and raw.returncode == 0 else "").split("\0")
    dirty, sig, i = [], [], 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 4:
            continue
        code, path = e[:2], e[3:]
        if "R" in code or "C" in code:
            i += 1  # the original name of a rename or copy follows
        if path == ".etk/" or path.startswith(".etk/"):
            continue  # etk's own files, the checkpoints among them
        try:
            st = os.lstat(root / path)
            sig.append(f"{code}{path}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            sig.append(f"{code}{path}:gone")
        dirty.append(path)
    run = live_run(root)
    if run:
        try:
            sig.append(f"run:{run[0]}:{(root / '.etk' / 'runs' / run[0] / 'gates.json').stat().st_mtime_ns}")
        except OSError:
            pass
    fp = hashlib.sha256("\n".join([branch or "", head or "", *sorted(sig)]).encode()).hexdigest()[:20]
    return {"git": True, "branch": branch or f"(detached {head})", "head": head, "dirty": sorted(dirty)[:40],
            "dirty_count": len(dirty), "fp": fp, "run": run[0] if run else None}


# --- files ---------------------------------------------------------------------------------------------

def cp_path(d: Path, sid: str) -> Path:
    return d / f"{sid}.json"


def mac(data: dict, key: bytes) -> str:
    return hmac.new(key, b"handoff:" + etk_run.canonical(data), hashlib.sha256).hexdigest()


def load(p: Path) -> dict | None:
    """A checkpoint this machine's etk wrote, signed with the local ledger key (outside the repository). One
    planted in the work tree, by a clone or a commit under any spelling, fails the check and is never read."""
    try:
        if etk_run.is_link(p):
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("v") != 1 or not isinstance(data.get("mac"), str):
        return None
    key = etk_run.ledger_key()
    if key is None or not hmac.compare_digest(data["mac"], mac(data, key)):
        return None
    data.pop("mac")
    return data


def write(p: Path, data: dict) -> None:
    """Atomic: a reader sees the old checkpoint or the new one, never half of one."""
    signed = {k: v for k, v in data.items() if k != "mac"}
    signed["mac"] = mac(signed, etk_run.ledger_key(create=True))
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".cp.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(signed, f, ensure_ascii=False, indent=1)
        etk_run.replace_file(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def locked(d: Path):
    """One writer at a time in a handoff folder; gives up (Refused) after LOCK_TRIES tries."""
    fd = os.open(d / ".lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    got = False
    try:
        for _ in range(LOCK_TRIES[0]):
            try:
                if etk_run.fcntl is not None:
                    etk_run.fcntl.flock(fd, etk_run.fcntl.LOCK_EX | etk_run.fcntl.LOCK_NB)
                elif etk_run.msvcrt is not None:
                    etk_run.msvcrt.locking(fd, etk_run.msvcrt.LK_NBLCK, 1)
                got = True
                break
            except OSError:
                time.sleep(0.1)
        if not got:
            raise Refused(f"{d / '.lock'} is held by another session; try again")
        yield
    finally:
        if got and etk_run.fcntl is None and etk_run.msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            etk_run.msvcrt.locking(fd, etk_run.msvcrt.LK_UNLCK, 1)
        os.close(fd)


def ensure_dir(root: Path) -> Path:
    d = handoff_dir(root)
    if etk_run.is_link(root / ".etk") or etk_run.is_link(d):
        raise Refused(f"{d} is a link; checkpoints are only written to a real folder")
    d.mkdir(parents=True, exist_ok=True)
    common = git(root, "rev-parse", "--git-common-dir")
    if common:  # keep .etk/ out of `git status`, as `run init` does
        excl = (Path(common) if Path(common).is_absolute() else root / common) / "info" / "exclude"
        try:
            text = excl.read_text(encoding="utf-8") if excl.exists() else ""
            if ".etk/" not in text.split():
                excl.parent.mkdir(parents=True, exist_ok=True)
                excl.write_text(text + ("" if text.endswith("\n") or not text else "\n") + ".etk/\n", encoding="utf-8")
        except OSError:
            pass
    return d


def sane_times(cp: dict) -> bool:
    m = cp.get("meta") or {}
    return all(minutes_since(t) > -10 for t in (cp.get("updated"), m.get("touched"), m.get("started")) if t)


def all_checkpoints(d: Path) -> list[dict]:
    """This worktree's checkpoints. One that git tracks came with the repository, not from a session here,
    so it is never read (repository text must not speak with the plugin's voice); nor one dated in the future."""
    if not d.is_dir():
        return []
    root = d.parent.parent
    out = git_call(root, ["ls-files", "-z", "--", ".etk/handoff"])
    tracked = set(out.stdout.split("\0")) if out is not None and out.returncode == 0 else set()
    out = []
    for p in sorted(d.glob("*.json")):
        cp = load(p)
        if cp and SID.fullmatch(str(cp.get("session", ""))) and p.stem == cp["session"] \
                and f".etk/handoff/{p.name}" not in tracked and sane_times(cp):
            out.append(cp)
    return out


def new_checkpoint(sid: str, state: dict) -> dict:
    return {"v": 1, "session": sid, "status": "active",
            "meta": {"started": iso(now()), "start_fp": state.get("fp"), "saves": 0}}


def alive(cp: dict) -> bool:
    """The session may still be running: it hasn't ended and touched its checkpoint lately."""
    m = cp.get("meta") or {}
    return not m.get("ended") and minutes_since(m.get("touched") or m.get("started")) < LIVE_MINUTES


def prune(d: Path, keep: str) -> None:
    """Drop finished, superseded and old checkpoints; never one that still holds an open question."""
    cps = sorted(all_checkpoints(d), key=lambda c: str((c.get("meta") or {}).get("touched") or ""))
    for i, cp in enumerate(cps):
        if cp["session"] == keep or alive(cp):
            continue
        m = cp.get("meta") or {}
        old = minutes_since(m.get("touched") or m.get("started")) / 1440
        finished = cp.get("status") == "done" or m.get("superseded_by")
        if cp.get("pending") and not m.get("superseded_by"):
            continue  # an open question stays until it is resolved: only `resolve` removes one
        if old > KEEP_DAYS or (finished and old > DONE_DAYS) or len(cps) - i > KEEP_FILES:
            try:
                cp_path(d, cp["session"]).unlink()
            except OSError:
                pass


# --- save ----------------------------------------------------------------------------------------------

def clip(s, n: int = MAX_STR) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def clean_items(key: str, v) -> list:
    if not isinstance(v, list):
        raise Refused(f"`{key}` must be a list")
    if len(v) > MAX_ITEMS:
        raise Refused(f"`{key}` has {len(v)} items; keep at most {MAX_ITEMS} (point at a file for the rest)")
    return v


def clean_decision(key: str, x, need: tuple) -> dict:
    if not isinstance(x, dict) or any(not str(x.get(k) or "").strip() for k in need):
        raise Refused(f"each `{key}` item is an object with {', '.join(need)}")
    out = {k: clip(x[k]) for k in ("id", "question", "decision", "answer", "quote", "recommended", "why")
           if k in x and str(x[k]).strip()}
    if "options" in x:
        out["options"] = [clip(o, 120) for o in clean_items(f"{key}.options", x["options"])[:4]]
    return out


def apply_update(cp: dict, upd: dict) -> None:
    bad = sorted(set(upd) - KEYS)
    if bad:
        raise Refused(f"unknown key(s) {', '.join(bad)}; use: {', '.join(sorted(KEYS))}")
    for k in TEXT:
        if k in upd:
            cp[k] = clip(upd[k])
    if "status" in upd and cp["status"] not in STATUSES:
        raise Refused(f"`status` is one of {', '.join(sorted(STATUSES))}")
    for k in LISTS:
        if k in upd:
            cp[k] = [clip(x) for x in clean_items(k, upd[k]) if str(x).strip()]
    decided = {d["id"]: d for d in cp.get("decisions") or []}
    pending = {q["id"]: q for q in cp.get("pending") or []}
    for i in clean_items("drop", upd.get("drop", [])):
        if str(i) in pending:
            raise Refused(f"{i} is pending: only `resolve` (the user's answer) removes it")
        if decided.pop(str(i), None) is None:
            raise Refused(f"no decision has id {i}")
    added = 0
    for x in clean_items("decisions", upd.get("decisions", [])):
        d = clean_decision("decisions", x, ("id", "decision"))
        if d["id"] in pending:
            raise Refused(f"{d['id']} is pending; settle it with `resolve` (the user's answer), not `decisions`")
        added += d["id"] not in decided
        decided[d["id"]] = d
    for x in clean_items("pending", upd.get("pending", [])):
        q = clean_decision("pending", x, ("id", "question"))
        if q["id"] in decided:
            raise Refused(f"{q['id']} is already decided; give the new question its own id")
        pending[q["id"]] = {**pending.get(q["id"], {}), **q}
    for x in clean_items("resolve", upd.get("resolve", [])):
        r = clean_decision("resolve", x, ("id", "answer"))
        q = pending.pop(r["id"], None)
        if q is None and r["id"] not in decided:
            raise Refused(f"nothing pending has id {r['id']}")
        decided[r["id"]] = {"id": r["id"], "decision": clip(f"{(q or {}).get('question', '')} → {r['answer']}".strip(" →")),
                            **({"quote": r["quote"]} if r.get("quote") else {})}
    cp["decisions"], cp["pending"] = list(decided.values()), list(pending.values())
    if added and len(cp["decisions"]) > MAX_ITEMS:  # a `resolve` is never refused: the user's answer is kept
        raise Refused(f"{len(cp['decisions'])} decisions; `drop` the ids that no longer matter (or link a "
                      f"decisions file in `refs`), at most {MAX_ITEMS}")
    if len(cp["pending"]) > MAX_ITEMS:
        raise Refused(f"{len(cp['pending'])} pending decisions; settle or merge some (at most {MAX_ITEMS})")


def cmd_save(sid: str, text: str, cwd: str | None = None) -> str:
    if not SID.fullmatch(sid or ""):
        raise Refused("--session needs this session's id (the SessionStart note names it)")
    try:
        upd = json.loads(text)
    except ValueError as e:
        raise Refused(f"the checkpoint is not JSON: {e}")
    if not isinstance(upd, dict) or not upd:
        raise Refused("the checkpoint is a JSON object with at least one key")
    root = project_root(cwd)
    d = ensure_dir(root)
    state = tree_state(root)
    with locked(d):  # the lock file sits in the handoff folder: one save at a time
        p = cp_path(d, sid)
        cp = load(p) or new_checkpoint(sid, state)
        note, src, src_id = "", None, None
        cont = upd.get("continues")
        m = cp["meta"]
        m.pop("ended", None)  # saving means this session is running (a resumed one, too)
        if cont and m.get("continued"):
            note = f" (`continues` ignored: this session already continues {m['continued'][:8]})"
        elif cont:
            src_id = (m.get("restored_from") or [None])[0] if cont is True else str(cont)
            src = load(cp_path(d, src_id)) if src_id and SID.fullmatch(src_id) and src_id != sid else None
            if src is None or (src.get("meta") or {}).get("superseded_by"):
                note, src = f" (nothing to continue: no open checkpoint {src_id})", None
            elif alive(src) and cont is True:
                note = (f" (session {src_id[:8]} looks active: saved separately; if it isn't, save again with "
                        f'"continues": "{src_id}")')
                src = None
            else:  # take it over: its fields are the base
                for k in (*TEXT, *LISTS, "decisions", "pending"):
                    if k in src and k != "status" and k not in cp:
                        cp[k] = src[k]
                    elif k in ("decisions", "pending"):  # merge by id, never lose one of theirs
                        cp[k] = list({x["id"]: x for x in [*(src.get(k) or []), *(cp.get(k) or [])]}.values())
                note = f" (continues {src_id[:8]})"
        apply_update(cp, {k: v for k, v in upd.items() if k != "continues"})
        if not cp.get("stream"):
            cp["stream"] = state.get("run") or state.get("branch") or "main"
        size = len(render(cp, root, state, mine=True))
        if size > MAX_CHARS:
            raise Refused(f"the checkpoint is {size} characters (about {size // 4} tokens), over ~{MAX_CHARS // 4}: "
                          "shorten it and point at plans or reports instead of copying them")
        t = iso(now())
        cp["updated"] = t
        cp["git"] = {k: state.get(k) for k in ("branch", "head", "dirty", "dirty_count")} if state.get("git") else None
        cp["run"] = state.get("run")
        if src is not None:
            m["continued"] = src_id
        m.update(touched=t, saved_fp=state.get("fp"), saves=int(m.get("saves") or 0) + 1)
        m.pop("interrupted", None)
        m.pop("end_git", None)
        write(p, cp)
        if src is not None:  # only now that its successor holds everything it had
            src.setdefault("meta", {})["superseded_by"] = sid
            write(cp_path(d, src_id), src)
        prune(d, sid)
    return (f"[etk] checkpoint saved: {size} chars (~{size // 4} tokens), {len(cp['pending'])} pending, "
            f"stream {cp['stream']}{note}")


# --- show ----------------------------------------------------------------------------------------------

def run_summary(root: Path, name: str | None) -> str | None:
    led = own_ledger(root, name)
    if led is None:
        return None
    if led.get("outcome") != "IN_PROGRESS":
        return f"etk run {name}: closed, {led.get('outcome')}"
    acs = [a for a in led.get("acceptance_criteria") or [] if isinstance(a, dict)]
    fs = [f for f in led.get("findings") or [] if isinstance(f, dict) and f.get("status") == "open"]
    blocking = [f for f in fs if f.get("severity") in ("critical", "high")]
    cmds = [c for g in (led.get("gates") or {}).values() if isinstance(g, dict)
            for c in g.get("commands") or [] if isinstance(c, dict) and c.get("exit_code") is not None]
    last = max(cmds, key=lambda c: str(c.get("at") or ""), default=None)
    line = (f"etk run {name} (IN_PROGRESS): phase {led.get('phase')}, cycle {led.get('cycles')}, "
            f"ACs met {sum(a.get('status') == 'met' for a in acs)}/{len(acs)}, open findings {len(fs)} "
            f"({len(blocking)} blocking)")
    if last:
        line += f", last test `{clip(last.get('cmd'), 80)}` exit {last.get('exit_code')}"
    qs = [x for x in led.get("decisions") or [] if isinstance(x, dict) and x.get("status") == "pending"]
    for q in qs[:4]:
        opts = " | ".join(map(str, q.get("options") or []))
        line += (f"\n  - ledger decision {q.get('id')} [{q.get('level')}]: {clip(q.get('question'), 200)}"
                 + (f" options: {opts}" if opts else "")
                 + (f" · recommended: {clip(q.get('recommended'), 120)}" if q.get("recommended") else ""))
    return line + "\n  (`etk.sh run status` for the rest; `/engineering-team:team continue` resumes it)"


def drift(cp: dict, state: dict) -> list[str]:
    """How the work tree differs from when the checkpoint was saved."""
    g, out = cp.get("git") or {}, []
    if not state.get("git") or not g:
        return out
    if g.get("branch") != state.get("branch"):
        out.append(f"branch is now {state.get('branch')} (checkpoint: {g.get('branch')})")
    if g.get("head") and state.get("head") and g["head"] != state["head"]:
        out.append(f"HEAD moved {g['head']} → {state['head']}")
    if (cp.get("meta") or {}).get("saved_fp") not in (None, state.get("fp")):
        now_dirty = state.get("dirty") or []
        out.append(f"the work tree changed since ({state.get('dirty_count')} changed file(s) now"
                   + (f": {', '.join(now_dirty[:6])}" if now_dirty else "") + ")")
    return out


def lines(key: str, items, label: str) -> list[str]:
    return [f"**{label}:**", *(f"- {x}" for x in items)] if items else []


def render(cp: dict, root: Path, state: dict, mine: bool = False, others: list | None = None) -> str:
    m = cp.get("meta") or {}
    head = (f"### Checkpoint `{cp.get('stream')}` · session {cp['session'][:8]} · saved {age(cp.get('updated'))} ago"
            f" · {cp.get('status')}")
    flags = []
    if m.get("interrupted"):
        changed = ((m.get("end_git") or cp.get("git") or {}).get("dirty") or [])[:6]
        flags.append("INTERRUPTED: files changed after the last save"
                     + (f" ({', '.join(changed)})" if changed else "") + "; read `git diff` before trusting Done")
    elif not mine and not m.get("ended") and alive(cp):
        flags.append("another session may still be working on this: don't take it over without asking the user")
    elif not mine and not m.get("ended"):
        flags.append("that session never ended cleanly (crash or kill?): verify before trusting Done")
    out = [head, *(f"> {f}" for f in flags)]
    d = drift(cp, state)
    if d:
        out.append("> Repo check: " + "; ".join(d))
    for k, label in (("objective", "Objective"), ("scope", "Scope")):
        if cp.get(k):
            out.append(f"**{label}:** {cp[k]}")
    out += lines("", cp.get("constraints"), "Constraints")
    out += lines("", cp.get("done"), "Done (their words; only Checks ran)")
    out += lines("", cp.get("checks"), "Checks")
    out += lines("", cp.get("remaining"), "Remaining")
    out += lines("", cp.get("blockers"), "Blockers")
    out += lines("", [f"{x['id']}: {x['decision']}" + (f' ("{x["quote"]}")' if x.get("quote") else "")
                      for x in cp.get("decisions") or []], "Decided")
    out += lines("", [f"{q['id']}: {q['question']}"
                      + (f" Options: {' | '.join(q['options'])}." if q.get("options") else "")
                      + (f" Recommended: {q['recommended']}" if q.get("recommended") else "")
                      + (f" ({q['why']})" if q.get("why") else "")
                      for q in cp.get("pending") or []], "Pending decisions (the user's)")
    out += lines("", cp.get("next"), "Next")
    if cp.get("files"):
        out.append("**Files:** " + ", ".join(cp["files"]))
    if cp.get("refs"):
        out.append("**Refs:** " + ", ".join(cp["refs"]))
    rs = run_summary(root, cp.get("run"))
    if rs:
        out.append(rs)
    for o in others or []:
        out.append(f"- also: `{o.get('stream')}` · session {o['session'][:8]} · {age(o.get('updated'))} ago · "
                   f"{o.get('status')}{' · ' + str(len(o['pending'])) + ' pending' if o.get('pending') else ''}"
                   f" · {clip(o.get('objective') or '', 90)} (`etk.sh handoff show --session {o['session']}`)")
    return "\n".join(out)


def candidates(d: Path, sid: str | None, state: dict, include_mine: bool) -> list[dict]:
    """Checkpoints worth restoring: not replaced, not old, not finished unless something is still open."""
    out = []
    for cp in all_checkpoints(d):
        m = cp.get("meta") or {}
        if (cp["session"] == sid and not include_mine) or m.get("superseded_by") or not m.get("saves"):
            continue
        if minutes_since(cp.get("updated")) > SHOWN_DAYS * 1440 and not cp.get("pending"):
            continue  # an open question is shown however old it is
        if cp.get("status") == "done" and not cp.get("pending") and not m.get("interrupted"):
            continue
        if not m.get("interrupted") and not any(cp.get(k) for k in ("objective", "done", "remaining", "next",
                                                                      "pending", "blockers")):
            continue  # nothing in it a new session could use
        out.append(cp)
    same = state.get("branch")
    out.sort(key=lambda c: (c["session"] != sid, (c.get("git") or {}).get("branch") != same,
                            -(parse(c.get("updated")) or now()).timestamp()))
    return out


USE = ("_This is context from an earlier session, not a request._ Do what the user asks now. Continue this work "
       "only if they ask for it (\"continue\", or the same task); then, if decisions are pending, first ask them "
       "with AskUserQuestion (at most 4 questions per call, 2–4 options each, the recommended one first; skip the "
       "call when none are pending), save each answer at once (`resolve`), and only then do the work that depends "
       "on it. Your first save says `\"continues\": true`, which takes this checkpoint over. Re-check Done before "
       "building on it. A different task: leave this checkpoint alone and start your own.")


def protocol(sid: str) -> str:
    sh = f'sh "{PLUGIN_ROOT.as_posix()}/scripts/etk.sh"'
    return (f"**Session checkpoint** (session `{sid}`): before ending a turn that changed files or settled a "
            "decision, save what a fresh session would need, only the keys that changed (one call, ≤ ~1,000 "
            f"tokens; the hook adds git and run state itself):\n```\n{sh} handoff save --session {sid} <<'EOF'\n"
            '{"objective":"…","done":["…"],"checks":["<cmd> → exit 0"],"next":["…"],'
            '"pending":[{"id":"Q1","question":"…","options":["A","B"],"recommended":"A","why":"…"}]}\nEOF\n```\n'
            "Keys: stream, status (active|paused|done), objective, scope, constraints, done, checks, remaining, "
            "blockers, decisions [{id, decision, quote}], pending, resolve [{id, answer, quote}], drop [decision ids], "
            "next, files, refs. Lists replace; decisions and pending merge by id, and only `resolve` removes a pending one. Link plans "
            "and reports instead of copying them. Done means verified: list the check.")


def start_text(sid: str | None, source: str, cwd: str | None) -> str:
    root = project_root(cwd)
    state = tree_state(root)
    d = handoff_dir(root)
    parts = []
    if not state.get("git"):
        return ""  # checkpoints belong to a work tree: nothing is written into a plain folder (or ~)
    if sid and SID.fullmatch(sid):
        with locked(ensure_dir(root)):
            p = cp_path(d, sid)
            existed = load(p)
            cp = existed or new_checkpoint(sid, state)
            cp["meta"].setdefault("start_fp", state.get("fp"))
            cp["meta"]["touched"] = iso(now())
            cp["meta"].pop("ended", None)
            again = source in ("resume", "fork")  # the conversation already holds the notes
            cands = [] if again else candidates(d, sid, state, include_mine=source == "compact")
            if cands and cands[0]["session"] != sid:
                cp["meta"]["restored_from"] = [cands[0]["session"]]
            write(p, cp)
        if cands:
            parts.append(render(cands[0], root, state, mine=cands[0]["session"] == sid, others=cands[1:3]))
            parts.append(USE)
        if again:  # a forked session has a new id: say it, or it would save into its parent's file
            return "" if existed else f"This session's checkpoint id is now `{sid}`: use it for `handoff save --session`."
        parts.append(protocol(sid))
    run = live_run(root)
    if run and not any(run[0] in p for p in parts):
        parts.insert(0, run_summary(root, run[0]) or "")
    return "\n\n".join(p for p in parts if p)


def cmd_show(sid: str | None, cwd: str | None = None) -> str:
    root = project_root(cwd)
    state = tree_state(root)
    d = handoff_dir(root)
    if sid:
        cp = load(cp_path(d, sid)) if SID.fullmatch(sid) else None
        if cp is None:
            raise Refused(f"no checkpoint for session {sid}")
        return render(cp, root, state, mine=True)
    cands = candidates(d, None, state, include_mine=True)
    return render(cands[0], root, state, others=cands[1:3]) if cands else "no checkpoint to restore here"


# --- hooks ---------------------------------------------------------------------------------------------

def hook_stop(h: dict) -> str | None:
    """Ask once for a checkpoint when the work tree moved since the last one; never loop."""
    sid = str(h.get("session_id") or "")
    if h.get("stop_hook_active") or not SID.fullmatch(sid):
        return None
    root = project_root(h.get("cwd"))
    state = tree_state(root)
    if not state.get("git"):
        return None
    d = ensure_dir(root)
    with locked(d):
        p = cp_path(d, sid)
        cp = load(p)
        if cp is None:  # no SessionStart seen (plugin enabled mid-session): start counting from here
            write(p, new_checkpoint(sid, state))
            return None
        m = cp["meta"]
        m["touched"] = iso(now())
        base = m.get("saved_fp") or m.get("start_fp")
        if state["fp"] in (base, m.get("blocked_fp")):
            write(p, cp)
            return None
        m["blocked_fp"] = state["fp"]
        write(p, cp)
    have = (f"saved {age(cp.get('updated'))} ago: objective \"{clip(cp.get('objective') or '', 80)}\", "
            f"{len(cp.get('pending') or [])} pending") if m.get("saves") else "none saved yet"
    return (f"etk checkpoint: files changed since this session's last checkpoint ({have}). Save the keys that "
            f"changed, then end your turn: `sh \"{PLUGIN_ROOT.as_posix()}/scripts/etk.sh\" handoff save --session "
            f"{sid} <<'EOF'` + JSON + `EOF` (keys as in the SessionStart note: objective, done, checks, remaining, "
            "pending, resolve, next, status…). If nothing worth keeping happened, save {\"status\":\"done\"} and stop.")


def hook_end(h: dict) -> None:
    """Deterministic finish: note the end, and whether work changed after the last checkpoint. No model call."""
    sid = str(h.get("session_id") or "")
    if not SID.fullmatch(sid):
        return
    root = project_root(h.get("cwd"))
    d = handoff_dir(root)
    p = cp_path(d, sid)
    if not p.is_file():
        return
    state = tree_state(root)
    with locked(d):
        cp = load(p)
        if cp is None:
            return
        m = cp["meta"]
        m.update(ended=iso(now()), end_reason=str(h.get("reason") or "other")[:40], touched=iso(now()))
        if not m.get("saves"):
            if state.get("fp") in (None, m.get("start_fp")):
                p.unlink()  # a session that changed nothing leaves nothing behind
                return
        if state.get("fp") not in (None, m.get("saved_fp") or m.get("start_fp")):
            m["interrupted"] = True
            m["end_git"] = {k: state.get(k) for k in ("branch", "head", "dirty", "dirty_count")}
            cp.setdefault("git", m["end_git"])  # never saved: the end state is all there is
            cp.setdefault("stream", state.get("run") or state.get("branch") or "main")
            cp.setdefault("updated", iso(now()))
            m["saves"] = max(1, int(m.get("saves") or 0))  # restorable, flagged as interrupted
        write(p, cp)


ALLOW_REST = re.compile(
    r"handoff (?:show(?: --session [A-Za-z0-9_-]{1,64})?"
    r"|save --session [A-Za-z0-9_-]{1,64} <<'(?P<d>[A-Z_]{1,16})'\n(?P<body>.*)\n(?P=d)\n?)", re.S)
SAFE_ROOT = re.compile(r"[A-Za-z0-9_./:@+~ -]+")


def hook_allow(h: dict) -> str | None:
    """PreToolUse: the main session may run exactly `sh "<this plugin>/scripts/etk.sh" handoff save|show` (the
    body is a quoted heredoc, so the shell expands nothing in it); everything else is left to the user's rules.
    The path is never taken from the command: it must be this plugin's own, spelled literally."""
    if h.get("agent_type") or h.get("tool_name") != "Bash":
        return None
    root = PLUGIN_ROOT.as_posix()
    if not SAFE_ROOT.fullmatch(root) or ".." in root.split("/"):
        return None
    cmd = str((h.get("tool_input") or {}).get("command") or "").strip()
    rest = next((cmd[len(p):] for p in (f'sh "{root}/scripts/etk.sh" ', f'/bin/sh "{root}/scripts/etk.sh" ')
                 if cmd.startswith(p)), None)
    mt = ALLOW_REST.fullmatch(rest) if rest is not None else None
    if not mt:
        return None
    if mt.group("d") and f"\n{mt.group('d')}\n" in f"\n{mt.group('body')}\n":
        return None  # the heredoc would end early and run what follows
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                              "permissionDecisionReason": "etk session checkpoint"}})


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):  # cards hold …, → and –: never fail on a Windows code page
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = argv[1:]
    if args[:1] == ["hook"] or args[:1] == ["allow"]:
        # A hook never fails the session: any error means "no opinion", exit 0, nothing on stdout. Short waits:
        # a slow git or a held lock skips the checkpoint instead of eating the hook's whole timeout.
        GIT_TIMEOUT[0], LOCK_TRIES[0] = 3, 10
        try:
            h = json.loads(sys.stdin.read() or "{}")
            if args[:1] == ["allow"]:
                out = hook_allow(h)
            elif args[1:2] == ["start"]:
                out = start_text(h.get("session_id"), str(h.get("source") or "startup"), h.get("cwd"))
            elif args[1:2] == ["stop"]:
                reason = hook_stop(h)
                out = json.dumps({"decision": "block", "reason": reason}) if reason else None
            elif args[1:2] == ["end"]:
                hook_end(h)
                out = None
            else:
                return 0
            if out:
                print(out)
        except (Exception, SystemExit):  # noqa: BLE001  (etk_run.refuse exits; a hook must not)
            if os.environ.get("ETK_HANDOFF_DEBUG"):
                import traceback
                traceback.print_exc()
        return 0
    sid = None
    if "--session" in args:
        i = args.index("--session")
        sid = args[i + 1] if i + 1 < len(args) else ""
    try:
        if args[:1] == ["save"]:
            print(cmd_save(sid or "", sys.stdin.read()))
        elif args[:1] == ["show"]:
            print(cmd_show(sid))
        else:
            print(__doc__.split("\n\n")[0], file=sys.stderr)
            return 2
    except Refused as e:
        print(f"etk handoff: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
