"""Shell tokenizer, parser and path helpers for the guard."""
from __future__ import annotations

import functools
import os
import re

from guardlib.rules import *  # noqa: F401,F403


class Blocked(Exception):
    pass


def is_secret(path: str, cur: str | None = None, content: str | None = None) -> bool:
    """A file name that holds secrets. With `cur`, the file a link or a Windows short name (`ENV~1`) points
    at counts too. `.npmrc` only counts when it holds a token: in `content` (what is being written) or
    already in the file."""
    p = path.strip().strip("'\"")
    spelled = [p, fs_spelling(p)]
    full = absjoin(p, cur) if cur is not None or os.path.isabs(native(p)) else None
    if full is not None:
        try:
            spelled.append(slashes(os.path.realpath(full)))
        except (OSError, ValueError):
            pass
    for v in spelled:
        if not SECRET_NAME.search(v) or SECRET_OK.search(v) or SECRET_FIXTURE.search(slashes(v)):
            continue
        if NPMRC.search(v):
            if content is not None and NPMRC_TOKEN.search(content):
                return True
            try:
                with open(full or native(p), encoding="utf-8", errors="replace") as f:
                    if NPMRC_TOKEN.search(f.read(1 << 20)):
                        return True
            except (OSError, ValueError):
                pass
            continue
        return True
    return False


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


# A `#` starts a comment, and `((` arithmetic, only where a word starts.
WORD_START = " \t\n;&|()"


def _unterminated(what: str) -> Blocked:
    return Blocked(f"the command has an unterminated {what}, so the guard can't tell where it ends; "
                   f"check the quoting")


def _arith_end(text: str, i: int) -> int:
    """Index just past the `))` closing `((` / `$((` whose body starts at text[i]. Arithmetic has no
    heredocs or comments (`1 << 2` is a shift), only parentheses."""
    depth = 2
    while i < len(text) and depth:
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
        i += 1
    if depth:
        raise _unterminated("`((`")
    return i


_ANSI = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
         "\\": "\\", "'": "'", '"': '"', "?": "?"}
_ANSI_DIGITS = {"x": ("0123456789abcdefABCDEF", 2, 16), "u": ("0123456789abcdefABCDEF", 4, 16),
                "U": ("0123456789abcdefABCDEF", 8, 16)}


def ansi_decode(body: str) -> str:
    """The text of `$'body'` as bash makes it: `\\x67it` is `git`. A NUL ends the string, as in bash. Bytes
    that don't form UTF-8 (`\\xff`) are refused: the guard couldn't say which command they name."""
    out, i, n = bytearray(), 0, len(body)
    while i < n:
        c = body[i]
        if c != "\\" or i + 1 >= n:
            out += c.encode("utf-8", "surrogatepass")
            i += 1
            continue
        e, i = body[i + 1], i + 2
        if e in _ANSI:
            out += _ANSI[e].encode()
        elif e in "01234567":
            j = i
            while j < n and j < i + 2 and body[j] in "01234567":
                j += 1
            out.append(int(e + body[i:j], 8) & 0xFF)
            i = j
        elif e in _ANSI_DIGITS:
            digits, most, base = _ANSI_DIGITS[e]
            j = i
            while j < n and j < i + most and body[j] in digits:
                j += 1
            if j == i:
                out += ("\\" + e).encode()
            elif e == "x":
                out.append(int(body[i:j], 16))
            else:
                code = int(body[i:j], 16)
                if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                    raise Blocked("the command has a `$'...'` escape the guard can't decode; write the text plainly")
                out += chr(code).encode()
            i = j
        elif e == "c" and i < n:
            out.append((ord(body[i].upper()) ^ 0x40) & 0x7F if body[i] != "?" else 0x7F)
            i += 1
        else:
            out += ("\\" + e).encode("utf-8", "surrogatepass")
    out = out.split(b"\0")[0]
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        raise Blocked("the command has a `$'...'` escape the guard can't decode; write the text plainly") from None


def _heredoc_delim(text: str, i: int) -> tuple[str, bool, int]:
    """After `<<` at text[i]: (delimiter word without its quotes, strip tabs (`<<-`), index past it)."""
    strip = text.startswith("-", i)
    i += strip
    while i < len(text) and text[i] in " \t":
        i += 1
    word = []
    while i < len(text) and text[i] not in " \t\n;&|()<>":
        c = text[i]
        if text.startswith("$'", i):  # `<<$'\x45'` ends at a line `E`
            end = _ansi_end(text, i + 2)
            word.append(ansi_decode(text[i + 2:end - 1]))
            i = end
        elif text.startswith('$"', i):  # `<<$"E"` ends at a line `E`: the `$` goes
            i += 1
        elif c == "\\" and i + 1 < len(text):
            word.append(text[i + 1])
            i += 2
        elif c in "'\"":
            end = text.find(c, i + 1)
            if end < 0:
                raise _unterminated("quote")
            word.append(text[i + 1:end])
            i = end + 1
        else:
            word.append(c)
            i += 1
    return "".join(word), strip, i


def _heredoc_bodies(text: str, i: int, pending: list) -> int:
    """Skip the heredoc bodies that start at text[i] (just after a newline); index past the last one."""
    for delim, strip in pending:
        found = False
        while i < len(text) and not found:
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            line = text[i:end]
            i = end + 1
            found = (line.lstrip("\t") if strip else line) == delim
    pending.clear()
    return i


def _ansi_end(text: str, i: int) -> int:
    """Index just past the `'` closing a `$'...'` string whose body starts at text[i] (`\\'` doesn't close it)."""
    while i < len(text) and text[i] != "'":
        i += 2 if text[i] == "\\" else 1
    if i >= len(text):
        raise _unterminated("`$'` quote")
    return i + 1


def _brace_end(text: str, i: int, in_dquote: bool = False) -> int:
    """Index just past the `}` closing a `${` whose body starts at text[i]. All of it is one word to the
    shell (a `#` or `;` there is text): quotes, nested `${`, `$(`, `$((` and backticks are followed. Inside
    double quotes a `'` is an ordinary character."""
    depth = 1
    while i < len(text) and depth:
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "'" and not in_dquote:
            end = text.find("'", i + 1)
            if end < 0:
                raise _unterminated("`'` quote")
            i = end + 1
        elif c == '"':
            i = _dquote_end(text, i + 1)
        elif c == "`":
            i = _backtick(text, i + 1) + 1
        elif text.startswith("$((", i):
            i = _arith_end(text, i + 3)
        elif text.startswith("$(", i):
            i = _balanced(text, i + 2)
        elif text.startswith("${", i):
            depth += 1
            i += 2
        elif text.startswith("$'", i) and not in_dquote:
            i = _ansi_end(text, i + 2)
        else:
            depth -= c == "}"
            i += 1
    if depth:
        raise _unterminated("`${`")
    return i


def _dquote_end(text: str, i: int) -> int:
    """Index just past the `"` closing a double-quoted string whose body starts at text[i]."""
    while i < len(text) and text[i] != '"':
        if text[i] == "\\":
            i += 2
        elif text.startswith("$((", i):
            i = _arith_end(text, i + 3)
        elif text.startswith("$(", i):
            i = _balanced(text, i + 2)
        elif text.startswith("${", i):
            i = _brace_end(text, i + 2, in_dquote=True)
        elif text[i] == "`":
            i = _backtick(text, i + 1) + 1
        else:
            i += 1
    if i >= len(text):
        raise _unterminated('`"` quote')
    return i + 1


def _balanced(text: str, i: int) -> int:
    """Index just past the `)` closing a `(` that was opened right before text[i]. Reads the shell
    syntax inside: quotes, comments, nested `$(...)`, arithmetic and heredoc bodies (whose text, an
    apostrophe included, is not syntax)."""
    depth, n, pending = 1, len(text), []
    while i < n and depth:
        c = text[i]
        start = i == 0 or text[i - 1] in WORD_START
        if c == "\\":
            i += 2
        elif c == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise _unterminated("`'` quote")
            i = end + 1
        elif c == '"':
            i = _dquote_end(text, i + 1)
        elif c == "`":
            i = _backtick(text, i + 1) + 1
        elif c == "#" and start:
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif text.startswith("${", i):
            i = _brace_end(text, i + 2)
        elif text.startswith("$'", i):
            i = _ansi_end(text, i + 2)
        elif text.startswith("$((", i):
            i = _arith_end(text, i + 3)
        elif text.startswith("((", i) and start:
            i = _arith_end(text, i + 2)
        elif text.startswith("$(", i):
            i = _balanced(text, i + 2)
        elif text.startswith("<<<", i):
            i += 3
        elif text.startswith("<<", i):
            delim, strip, i = _heredoc_delim(text, i + 2)
            pending.append((delim, strip))
        elif c == "\n" and pending:
            i = _heredoc_bodies(text, i + 1, pending)
        else:
            depth += c == "("
            depth -= c == ")"
            i += 1
    if depth:
        raise _unterminated("`$(` or `<(`")
    return i


def _backtick(text: str, i: int) -> int:
    """Index of the closing backtick for one opened right before text[i]."""
    while i < len(text) and text[i] != "`":
        i += 2 if text[i] == "\\" else 1
    if i >= len(text):
        raise _unterminated("backtick")
    return i


def find_subs(text: str) -> list[str]:
    """$(...) and `...` bodies in text that is not single-quoted (heredoc bodies)."""
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
        elif text.startswith("$((", i):
            end = _arith_end(text, i + 3)
            out.append(text[i + 3:end - 2])  # `$(( $(cmd) ))` still runs cmd
            i = end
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


class _Splicer:
    """Bash's reader drops every backslash-newline before the parser sees the text, except inside single
    quotes, `$'...'`, comments and the bodies of heredocs whose delimiter is quoted; in an unquoted
    heredoc body it joins the lines before looking for the delimiter. So `"gi\\<NL>t" push`,
    `$\\<NL>'\\x67it'` and a body line `E\\` followed by an empty line all mean what they would joined."""

    def __init__(self, text: str):
        self.text, self.n = text, len(text)
        self.out: list[str] = []
        self.size = 0
        self.esc_end = -1  # output length just after the last `\x` pair: the char before it is escaped
        self.pending: list[int] = []  # output offsets just after each `<<` waiting for its body

    def emit(self, s: str) -> None:
        self.out.append(s)
        self.size += len(s)

    def last(self, ch: str) -> bool:
        """The output ends with an unescaped `ch`."""
        return self.size > 0 and self.size != self.esc_end and self.out[-1][-1:] == ch

    def word_start(self) -> bool:
        return self.size == 0 or (self.size != self.esc_end and self.out[-1][-1:] in WORD_START)

    def pair(self, i: int) -> int:
        """`\\` at text[i]: a backslash-newline goes, any other pair is kept."""
        if self.text.startswith("\n", i + 1):
            return i + 2
        self.emit(self.text[i:i + 2])
        self.esc_end = self.size
        return i + 2

    def squote(self, i: int) -> int:
        end = self.text.find("'", i + 1)
        end = self.n - 1 if end < 0 else end
        self.emit(self.text[i:end + 1])
        return end + 1

    def ansi(self, i: int) -> int:
        j = i + 1
        while j < self.n and self.text[j] != "'":
            j += 2 if self.text[j] == "\\" else 1
        j = min(j, self.n - 1)
        self.emit(self.text[i:j + 1])
        return j + 1

    def arith(self, i: int, depth: int) -> int:
        """Copied as written: if it isn't arithmetic after all, its text is checked as a command again."""
        j = i
        while j < self.n and depth:
            depth += {"(": 1, ")": -1}.get(self.text[j], 0)
            j += 1
        self.emit(self.text[i:j])
        return j

    def open_paren(self, i: int) -> int:
        """`(` at text[i] right after an unescaped `$`."""
        if self.text.startswith("((", i):
            self.emit("((")
            return self.arith(i + 2, 2)
        self.emit("(")
        return self.cmd(i + 1, ")")

    def dquote(self, i: int) -> int:
        t = self.text
        while i < self.n:
            c = t[i]
            if c == "\\":
                i = self.pair(i)
            elif c == '"':
                self.emit(c)
                return i + 1
            elif c == "`":
                self.emit(c)
                i = self.cmd(i + 1, "`")
            elif c == "(" and self.last("$"):
                i = self.open_paren(i)
            elif c == "{" and self.last("$"):
                self.emit(c)
                i = self.brace(i + 1, True)
            else:
                self.emit(c)
                i += 1
        return i

    def brace(self, i: int, in_dquote: bool) -> int:
        t, depth = self.text, 1
        while i < self.n:
            c = t[i]
            if c == "\\":
                i = self.pair(i)
            elif c == "'" and not in_dquote:
                i = self.ansi(i) if self.last("$") else self.squote(i)
            elif c == '"':
                self.emit(c)
                i = self.dquote(i + 1)
            elif c == "`":
                self.emit(c)
                i = self.cmd(i + 1, "`")
            elif c == "(" and self.last("$"):
                i = self.open_paren(i)
            else:
                if c == "{" and self.last("$"):
                    depth += 1
                elif c == "}":
                    depth -= 1
                self.emit(c)
                i += 1
                if not depth:
                    return i
        return i

    def bodies(self, i: int) -> int:
        """Heredoc bodies starting at text[i]: unquoted ones with continued lines joined."""
        joined = "".join(self.out)
        for start in self.pending:
            try:
                delim, strip, end = _heredoc_delim(joined, start)
            except Blocked:
                delim, strip, end = None, False, start
            quoted = any(ch in "'\"\\" for ch in joined[start:end])
            while i < self.n:
                j = self.text.find("\n", i)
                line, i = (self.text[i:], self.n) if j < 0 else (self.text[i:j], j + 1)
                while not quoted and j >= 0 and (len(line) - len(line.rstrip("\\"))) % 2 and i < self.n:
                    j = self.text.find("\n", i)
                    more, i = (self.text[i:], self.n) if j < 0 else (self.text[i:j], j + 1)
                    line = line[:-1] + more
                self.emit(line + ("\n" if j >= 0 else ""))
                if (line.lstrip("\t") if strip else line) == delim:
                    break
        self.pending.clear()
        return i

    def cmd(self, i: int, close: str | None) -> int:
        t, depth = self.text, 0
        while i < self.n:
            c = t[i]
            if c == "\\":
                i = self.pair(i)
            elif close == "`" and c == "`":
                self.emit(c)
                return i + 1
            elif c == "'":
                i = self.ansi(i) if self.last("$") else self.squote(i)
            elif c == '"':
                self.emit(c)
                i = self.dquote(i + 1)
            elif c == "`":
                self.emit(c)
                i = self.cmd(i + 1, "`")
            elif c == "#" and self.word_start():
                end = t.find("\n", i)
                end = self.n if end < 0 else end
                self.emit(t[i:end])
                i = end
            elif c == "{" and self.last("$"):
                self.emit(c)
                i = self.brace(i + 1, False)
            elif c == "(" and self.last("$"):
                i = self.open_paren(i)
            elif c == "(" and t.startswith("((", i) and self.word_start():
                self.emit("((")
                i = self.arith(i + 2, 2)
            elif c == "\n":
                self.emit(c)
                i = self.bodies(i + 1) if self.pending else i + 1
            else:
                if c == "<" and self.last("<") and not "".join(self.out[-3:]).endswith("<<"):
                    k = i + 1
                    while t.startswith("\\\n", k):
                        k += 2
                    if not t.startswith("<", k):
                        self.emit(c)
                        self.pending.append(self.size)
                        i += 1
                        continue
                self.emit(c)
                i += 1
                if close == ")":
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        if not depth:
                            return i
                        depth -= 1
        return i


def subscript_code(literal: str) -> list[str]:
    """`$(...)` and backtick bodies in a literal that holds `[`: quoted text such as `'a[$(cmd)]'` runs cmd
    the moment bash evaluates it as arithmetic (`$((x))`, `let`, `[[ $x -eq 0 ]]`, `declare -i`, `test -v`,
    `printf -v`, `read`, a nameref), so it is checked as code wherever it appears."""
    if "[" not in literal or ("$(" not in literal and "`" not in literal):
        return []
    try:
        return find_subs(literal[literal.index("["):])
    except Blocked:
        raise Blocked("the command quotes a `[...]` with an unfinished `$(` or backtick in it; bash may run it "
                      "as arithmetic, so the guard can't tell what it runs") from None


def splice(text: str) -> str:
    """The command as bash's parser gets it, with backslash-newlines dropped where bash drops them."""
    if "\\\n" not in text:
        return text
    s = _Splicer(text)
    i = s.cmd(0, None)
    s.emit(text[i:])
    return "".join(s.out)


def tokenize(text: str) -> list[Tok]:
    # Git Bash deletes every carriage return before it parses, even inside quotes: `gi\rt push` runs
    # `git push`. Bash elsewhere keeps them, and then `gi\rt` isn't git, so dropping them only blocks more.
    text = splice(text.replace("\r", ""))
    toks: list[Tok] = []
    buf: list[str] = []
    subs: list[str] = []
    state = {"has": False, "quoted": False, "delim": None}
    pending: list[tuple[Tok, bool]] = []
    i, n = 0, len(text)

    def flush() -> None:
        if state["has"]:
            word = "".join(buf)
            tok = Tok("w", word, subs[:] + subscript_code(word), state["quoted"])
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
        elif c == "#" and not state["has"]:
            end = text.find("\n", i)  # a comment runs to the end of the line; the newline still counts
            i = n if end < 0 else end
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
                if tok.quoted:  # a literal body still runs `a[$(cmd)]` if it ends up in arithmetic
                    tok.subs.extend(subscript_code(tok.body))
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
            if end < 0:
                raise _unterminated("`'` quote")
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
                    end = _arith_end(text, i + 3)
                    subs.append(text[i + 3:end - 2])
                    buf.append(text[i:end])
                    i = end
                elif text.startswith("$(", i):
                    end = _balanced(text, i + 2)
                    subs.append(text[i + 2:end - 1])
                    buf.append(text[i:end])
                    i = end
                elif text.startswith("${", i):
                    end = _brace_end(text, i + 2, in_dquote=True)
                    subs.extend(find_subs(text[i + 2:end - 1]))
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
            if i >= n:
                raise _unterminated('`"` quote')
            i += 1
        elif text.startswith("${", i):
            # One word to the shell: a `#` or `;` in `${x:- #}` is text. A `$(...)` in it still runs.
            end = _brace_end(text, i + 2)
            subs.extend(find_subs(text[i + 2:end - 1]))
            buf.append(text[i:end])
            state["has"] = True
            i = end
        elif text.startswith("$'", i):
            end = _ansi_end(text, i + 2)  # `$'a\' #'`: the `\'` doesn't close it
            buf.append(ansi_decode(text[i + 2:end - 1]))  # `$'\x67it'` is `git`
            state["has"] = state["quoted"] = True
            i = end
        elif text.startswith('$"', i):
            i += 1  # `$"git"` is `"git"` (a translated string): the `$` isn't part of the word
        elif text.startswith("$((", i) or (text.startswith("((", i) and not state["has"]):
            # Arithmetic: `<<` in it is a shift, not a heredoc. A `$(...)` inside still runs, and so does
            # the body if the shell reads it as nested subshells after all: checked as a command too.
            body = i + (3 if c == "$" else 2)
            end = _arith_end(text, body)
            subs.append(text[body:end - 2])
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
                    import shlex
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
    import shutil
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
        return temp_dir().replace("\\", "/") + path[4:]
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


# realpath of folders compared against, per tool call (cleared by checks.reset_caches()).
_REAL: dict = {}


def real_base(base: str) -> str:
    if base not in _REAL:
        _REAL[base] = _fold(os.path.realpath(native(base)))
    return _REAL[base]


def inside(path: str | None, base: str) -> bool:
    if path is None:
        return False
    real, base = _fold(os.path.realpath(native(path))), real_base(base)
    return real == base or real.startswith(base + os.sep)  # a root base (`/`, `D:\\`) holds nothing


@functools.cache
def temp_roots() -> list[str]:
    if WINDOWS:  # Git Bash maps /tmp to the user's temp folder; a C:\tmp is an ordinary folder
        return [os.path.realpath(temp_dir())]
    roots = {"/tmp", "/private/tmp", "/var/folders", "/private/var/folders", temp_dir()}
    return [os.path.realpath(r) for r in roots]


@functools.cache
def temp_dir() -> str:
    import tempfile  # pulls in random/hashlib: only when a path needs it
    return tempfile.gettempdir()


def in_temp(path: str, cur: str | None) -> bool:
    p = absjoin(path, cur)
    return p is not None and any(inside(p, t) for t in temp_roots())


def scratch(path: str, root: str, cur: str | None) -> bool:
    """A temp path that is not part of the project (projects can live under /tmp too)."""
    p = absjoin(path, cur)
    return p is not None and in_temp(p, cur) and not inside(p, root)
