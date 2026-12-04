"""Shell tokenizer, parser and path helpers for the guard."""
from __future__ import annotations

import fnmatch
import functools
import glob
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import Any

from guardlib.rules import *  # noqa: F401,F403


class Blocked(Exception):
    pass


def is_secret(path: str) -> bool:
    p = path.strip().strip("'\"")
    return any(SECRET_NAME.search(v) and not SECRET_OK.search(v) for v in (p, fs_spelling(p).lower()))


class Quoted(str):
    """A word that had quotes or escapes in the source (so `'{'` is not a brace group)."""


class Tok:
    __slots__ = ("kind", "text", "subs", "quoted", "body")

    def __init__(self, kind, text, subs=None, quoted=False):
        self.kind, self.text, self.subs, self.quoted, self.body = kind, text, subs or [], quoted, None


class Seg:
    """One simple command: argv without redirections, plus what hangs off it."""

    def __init__(self, sep: str):
        self.words: list[str] = []
        self.subs: list[str] = []  # $(...) and `...` bodies that are live (not single-quoted)
        self.redirs: list[tuple[str, str]] = []  # (operator, target)
        self.heredocs: list[tuple[str, bool]] = []  # (body, body expands $(...))
        self.herestrings: list[str] = []
        self.sep = sep  # operator before this command
        self.after = ""  # operator after it


def _balanced(text: str, i: int) -> int:
    """Index just past the `)` closing a `(` that was opened right before text[i]."""
    depth, quote = 1, None
    while i < len(text) and depth:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = None
        elif c == "\\":
            i += 1
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        i += 1
    return i


def _backtick(text: str, i: int) -> int:
    """Index of the closing backtick for one opened right before text[i]."""
    while i < len(text) and text[i] != "`":
        i += 2 if text[i] == "\\" else 1
    return i


def find_subs(text: str) -> list[str]:
    """$(...) and `...` bodies in text that is not single-quoted (heredoc bodies)."""
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
        elif text.startswith("$((", i):
            i = _balanced(text, i + 2)
        elif text.startswith("$(", i):
            end = _balanced(text, i + 2)
            out.append(text[i + 2:end - 1])
            i = end
        elif c == "`":
            end = _backtick(text, i + 1)
            out.append(text[i + 1:end])
            i = end + 1
        else:
            i += 1
    return out


def tokenize(text: str) -> list[Tok]:
    toks: list[Tok] = []
    buf: list[str] = []
    subs: list[str] = []
    state = {"has": False, "quoted": False, "delim": None}
    pending: list[tuple[Tok, bool]] = []
    i, n = 0, len(text)

    def flush() -> None:
        if state["has"]:
            tok = Tok("w", "".join(buf), subs[:], state["quoted"])
            toks.append(tok)
            if state["delim"] is not None:
                pending.append((tok, state["delim"]))
                state["delim"] = None
        buf.clear()
        subs.clear()
        state["has"] = state["quoted"] = False

    while i < n:
        c = text[i]
        if c in " \t":
            flush()
            i += 1
        elif c == "\n":
            flush()
            toks.append(Tok("op", ";"))
            i += 1
            for tok, strip in pending:
                body, found = [], False
                while i < n and not found:
                    end = text.find("\n", i)
                    end = n if end < 0 else end
                    line = text[i:end]
                    i = end + 1
                    if (line.lstrip("\t") if strip else line) == tok.text:
                        found = True
                    else:
                        body.append(line)
                tok.body = "\n".join(body)
            pending.clear()
        elif c == "\\":
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            buf.append(text[i + 1] if i + 1 < n else "")
            state["has"] = state["quoted"] = True
            i += 2
        elif c == "'":
            end = text.find("'", i + 1)
            end = n if end < 0 else end
            buf.append(text[i + 1:end])
            state["has"] = state["quoted"] = True
            i = end + 1
        elif c == '"':
            state["has"] = state["quoted"] = True
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    buf.append(text[i + 1] if text[i + 1] in '"\\$`' else text[i:i + 2])
                    i += 2
                elif text.startswith("$((", i):
                    end = _balanced(text, i + 2)
                    buf.append(text[i:end])
                    i = end
                elif text.startswith("$(", i):
                    end = _balanced(text, i + 2)
                    subs.append(text[i + 2:end - 1])
                    buf.append(text[i:end])
                    i = end
                elif text[i] == "`":
                    end = _backtick(text, i + 1)
                    subs.append(text[i + 1:end])
                    buf.append(text[i:end + 1])
                    i = end + 1
                else:
                    buf.append(text[i])
                    i += 1
            i += 1
        elif text.startswith("$((", i):
            end = _balanced(text, i + 2)
            buf.append(text[i:end])
            state["has"] = True
            i = end
        elif text.startswith("$(", i) or (c in "<>" and text.startswith("(", i + 1)):
            end = _balanced(text, i + 2)
            subs.append(text[i + 2:end - 1])
            buf.append(text[i:end])
            state["has"] = True
            i = end
        elif c == "`":
            end = _backtick(text, i + 1)
            subs.append(text[i + 1:end])
            buf.append(text[i:end + 1])
            state["has"] = True
            i = end + 1
        else:
            op = next((o for o in OPERATORS if text.startswith(o, i)), None)
            if op is None:
                buf.append(c)
                state["has"] = True
                i += 1
                continue
            if op in REDIRECTS and state["has"] and "".join(buf).isdigit() and not state["quoted"]:
                buf.clear()  # fd prefix like the 2 in 2>
                state["has"] = False
            else:
                flush()
            toks.append(Tok("op", op))
            if op in {"<<", "<<-"}:
                state["delim"] = op == "<<-"
            i += len(op)
    flush()
    return toks


def parse(text: str) -> list:
    """Events in execution order: Seg objects, plus PUSH/POP around ( ... ) groups."""
    events: list = []
    cur = Seg("")
    want = None  # redirect operator waiting for its target

    def close(next_sep: str) -> None:
        nonlocal cur
        if cur.words or cur.redirs or cur.subs:
            cur.after = next_sep
            events.append(cur)
        cur = Seg(next_sep)

    for tok in tokenize(text):
        if tok.kind == "w":
            cur.subs.extend(tok.subs)
            if want is None:
                cur.words.append(Quoted(tok.text) if tok.quoted else tok.text)
                continue
            if want in {"<<", "<<-"}:
                cur.heredocs.append((tok.body or "", not tok.quoted))
            elif want == "<<<":
                cur.herestrings.append(tok.text)
            cur.redirs.append((want, tok.text))
            want = None
        elif tok.text in REDIRECTS:
            want = tok.text
        elif tok.text in {"(", ")"}:
            close(tok.text)
            events.append(PUSH if tok.text == "(" else POP)
        else:
            close(tok.text)
    close("")
    return events


def known_wrapper_option(base: str, opt: str) -> bool:
    takes = WRAPPER_OPTS_WITH_ARG.get(base, set())
    flags = WRAPPER_FLAGS.get(base, set())
    if opt in flags or opt in takes:
        return True
    if opt.startswith("--"):
        return "=" in opt and opt.split("=", 1)[0] in takes
    if base == "nice" and re.match(r"^-\d+$", opt):
        return True
    if base == "env" and opt == "-":
        return True
    if opt[:2] in takes:
        return True  # attached value, like -n5 or -oL
    return len(opt) > 2 and all(f"-{c}" in flags for c in opt[1:])


def program_ex(words: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Words of the real command, files the wrappers write (`time -o FILE`), and the NAME=VALUE
    words that set variables ahead of it (leading assignments and `env NAME=VALUE`).

    Skip shell keywords, env assignments and wrappers like sudo/timeout to see the real program."""
    words = list(words)
    outputs: list[str] = []
    assigns: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        base = prog_name(w)
        if w == "coproc":
            ahead = words[i + 1:i + 3]
            brace = next((n for n, x in enumerate(ahead) if x == "{" and not isinstance(x, Quoted)), None)
            if brace == 0 or (brace == 1 and re.match(r"^[A-Za-z_]\w*$", ahead[0]) and not isinstance(ahead[0], Quoted)):
                i += brace + 2  # `coproc { ...; }` or `coproc NAME { ...; }`
            elif "{" in ahead:
                raise Blocked("`coproc` with a quoted brace or an odd name can't be checked")
            else:
                i += 1
        elif w in SHELL_KEYWORDS:
            i += 1
        elif ASSIGN_RE.match(w):
            assigns.append(w)
            i += 1
        elif w == "function" and i + 1 < len(words):
            i += 2
        elif base in WRAPPERS:
            i += 1
            takes_arg = WRAPPER_OPTS_WITH_ARG.get(base, set())
            while i < len(words) and words[i].startswith("-") and words[i] != "-":
                opt = words[i]
                i += 1
                if opt == "--":
                    break
                if base == "env" and (opt in {"-S", "--split-string"} or opt.startswith(("--split-string=", "-S"))):
                    value = opt.split("=", 1)[1] if opt.startswith("--split-string=") else (opt[2:] or None)
                    if value is None:
                        if i >= len(words):
                            raise Blocked("`env -S` without a value can't be checked")
                        value, i = words[i], i + 1
                    if "\\" in value or "${" in value or re.search(r"(^|\s)#", value):
                        raise Blocked("`env -S` value uses env's own escapes, comments or expansions; can't be checked")
                    try:
                        words[i:i] = shlex.split(value)
                    except ValueError:
                        raise Blocked("`env -S` value can't be parsed")
                    continue
                if base == "time" and (opt in {"-o", "--output"} and i < len(words)):
                    outputs.append(words[i])
                elif base == "time" and opt.startswith("--output="):
                    outputs.append(opt.split("=", 1)[1])
                elif base == "time" and opt.startswith("-o") and len(opt) > 2:
                    outputs.append(opt[2:])
                if (base == "env" and (opt in {"-C", "--chdir"} or opt.startswith(("--chdir=", "-C")))) \
                        or (base == "sudo" and (opt in {"-D", "-R", "--chdir", "--chroot"}
                                                or opt.startswith(("--chdir=", "--chroot=", "-D", "-R")))):
                    raise Blocked(f"`{base} {opt}` changes directory where the guard can't follow; use `cd` instead")
                if not known_wrapper_option(base, opt):
                    raise Blocked(f"`{base} {opt}` is an option the guard doesn't know; can't tell what it runs")
                if opt in takes_arg and i < len(words):
                    i += 1
            i += WRAPPER_POSITIONALS.get(base, 0)
        else:
            break
    return words[i:], outputs, assigns


def program(words: list[str]) -> list[str]:
    return program_ex(words)[0]


def redirect_targets(redirs: list[tuple[str, str]]) -> list[str]:
    """Targets of >, >>, >|, &>, &>>, N> (fd duplications like 2>&1 are skipped)."""
    out = []
    for op, target in redirs:
        if op not in {">", ">>", ">|", "&>", "&>>", ">&", "<>"}:
            continue
        if op == ">&" and (target.isdigit() or target == "-"):
            continue  # fd duplication like 2>&1 or >&-
        out.append(target)
    return out


def prog_name(word: str) -> str:
    """The program a command word runs, as the shell finds it. Git Bash on Windows finds `GIT`,
    `git.exe` and `C:\\Git\\cmd\\git.exe` as `git`, so the name is lower-cased and loses its folder and a
    Windows program extension. Done on every OS: elsewhere those spellings don't run at all."""
    name = re.split(r"[\\/]", word)[-1].lower()
    stem, ext = os.path.splitext(name)
    return stem if ext in WINDOWS_EXTS and stem else name


@functools.cache
def msys_root() -> str | None:
    """The Git for Windows folder that Git Bash calls `/` (where its `sh` lives), or None."""
    sh = shutil.which("sh")
    if not sh:
        return None
    d = os.path.dirname(os.path.abspath(sh))  # ...\Git\usr\bin or ...\Git\bin
    d = os.path.dirname(d)
    if os.path.basename(d).lower() == "usr":
        d = os.path.dirname(d)
    return d.replace("\\", "/")


def native(path: str) -> str:
    """A path as Windows Python must open it, given how Git Bash spells it: `/c/x` is `C:/x`, `/tmp` is the
    user's temp folder and any other `/x` lives under the Git install. Unchanged on other systems."""
    if not WINDOWS or not path.startswith("/") or path.startswith("//"):
        return path
    m = re.match(r"^/(?:cygdrive/)?([A-Za-z])(?=/|$)", path)
    if m:
        return m.group(1).upper() + ":" + (path[m.end():] or "/")
    if path == "/tmp" or path.startswith("/tmp/"):
        return tempfile.gettempdir().replace("\\", "/") + path[4:]
    root = msys_root()
    return root + path if root else path


def fs_spelling(path: str) -> str:
    """A path spelled for matching names: `/` separators and no `\\\\?\\` prefix on every OS. On Windows
    also no `:stream` suffix and no trailing dots or spaces on a part (`.env.`, `.env::$DATA` and `.env`
    are one file there), and `D:.env` reads as `D:/.env`. Callers match this and the path as written,
    and block on either."""
    p = re.sub(r"^//[?.]/", "", path.replace("\\", "/"))
    if not WINDOWS:
        return p
    out = []
    for i, part in enumerate(p.split("/")):
        if i == 0 and re.match(r"^[A-Za-z]:", part):
            out.append(part[:2])  # the drive; anything after it is a name in that drive's folder
            part = part[2:]
            if not part:
                continue
        part = part.split(":", 1)[0]
        if part not in {".", ".."}:
            part = part.rstrip(". ") or part
        out.append(part)
    return "/".join(out)


def tool_path(path: str, cwd: str) -> str:
    """A Write/Edit path as Claude Code resolves it on Windows: `/c/x` is `C:/x`, and any other `/x` is on
    the drive of the working directory (not under the Git install, as in the shell)."""
    if not WINDOWS or not path.startswith("/") or path.startswith("//"):
        return path
    if re.match(r"^/[A-Za-z](/|$)", path):
        return native(path)
    return os.path.splitdrive(cwd)[0] + path


def slashes(path: str) -> str:
    return path.replace("\\", "/")


def absjoin(path: str, cur: str | None) -> str | None:
    """Absolute form of path, or None when it is relative to a directory we can't know."""
    path = native(path)
    if os.path.isabs(path):
        return path
    return None if cur is None else os.path.join(cur, path)


def _fold(path: str) -> str:
    return os.path.normcase(path) if WINDOWS else path


def inside(path: str | None, base: str) -> bool:
    if path is None:
        return False
    real, base = _fold(os.path.realpath(native(path))), _fold(os.path.realpath(native(base)))
    return real == base or real.startswith(base + os.sep)  # a root base (`/`, `D:\\`) holds nothing


def temp_roots() -> list[str]:
    if WINDOWS:  # Git Bash maps /tmp to the user's temp folder; a C:\tmp is an ordinary folder
        return [os.path.realpath(tempfile.gettempdir())]
    roots = {"/tmp", "/private/tmp", "/var/folders", "/private/var/folders", tempfile.gettempdir()}
    return [os.path.realpath(r) for r in roots]


def in_temp(path: str, cur: str | None) -> bool:
    p = absjoin(path, cur)
    return p is not None and any(inside(p, t) for t in temp_roots())


def scratch(path: str, root: str, cur: str | None) -> bool:
    """A temp path that is not part of the project (projects can live under /tmp too)."""
    p = absjoin(path, cur)
    return p is not None and in_temp(p, cur) and not inside(p, root)
