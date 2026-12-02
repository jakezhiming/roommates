"""A small, forgiving lexer for the shell commands Claude Code runs.

It is not a shell parser. It splits a command into simple commands (argv words plus
redirections), following quotes, `;`, `&&`, `||`, `|`, subshells, `$(...)`, backticks, process
substitution and heredocs, well enough for the guards to ask "is `pgrep` called here, and with
what arguments?" and "which files are fed to stdin?". Unterminated quotes or parentheses never
raise: the rest of the text is taken as it is.

Used by self_match_guard.py and write_rules.py. Stdlib only, Python 3.9.
"""

from __future__ import annotations

import os
import re

SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}

# Words that can stand before the real command name.
KEYWORDS = {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "time", "coproc"}

# Commands that run another command; value = options that take a separate value.
WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-U", "-r", "-t", "-T"},
    "doas": {"-u", "-C"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "--class", "--classdata"},
    "env": {"-u", "--unset", "-C", "--chdir"},
    "stdbuf": {"-i", "-o", "-e"},
    "nohup": set(),
    "setsid": set(),
    "exec": {"-a"},
    "command": set(),
    "builtin": set(),
    "time": set(),
    "xargs": {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--max-args", "--max-procs", "--delimiter", "--arg-file"},
    "watch": {"-n", "--interval", "-q", "--equexit"},
    "caffeinate": {"-t", "-w"},
    "eval": set(),
}
# Wrappers that take positional arguments before the command (timeout's duration).
POSITIONAL = {"timeout": 1}
# Wrappers that join the rest of their words and hand them to a shell.
REPARSE = {"watch", "eval"}

ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_NAME_START = re.compile(r"[A-Za-z0-9_{@*#?!$-]")


class Word:
    """One shell word. `text` has quotes removed; `raw` is the source slice; `dynamic` is set
    when it holds a `$var`, `$(...)` or backtick expansion (its value is unknown here)."""

    __slots__ = ("text", "raw", "start", "end", "dynamic", "quoted")

    def __init__(self, text: str, raw: str, start: int, end: int, dynamic: bool, quoted: bool):
        self.text, self.raw, self.start, self.end, self.dynamic, self.quoted = text, raw, start, end, dynamic, quoted

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Word({self.text!r})"


class Command:
    """A simple command: words, redirections [(op, target Word)], heredoc bodies, and the
    operator that follows it (`|`, `&&`, `;` ...; '' at the end)."""

    __slots__ = ("words", "redirects", "heredocs", "sep", "depth")

    def __init__(self, depth: int):
        self.words: list = []
        self.redirects: list = []
        self.heredocs: list = []
        self.sep = ""
        self.depth = depth

    @property
    def argv(self) -> list:
        return [w.text for w in self.words]

    def __repr__(self) -> str:  # pragma: no cover
        return f"Command({self.argv!r}, sep={self.sep!r})"


def find_close(s: str, i: int, open_ch: str = "(", close_ch: str = ")") -> int:
    """Index of the bracket closing the one opened just before `i`, skipping quoted text.
    len(s) when it is never closed."""
    depth = 1
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == '"':
            i += 1
            while i < n and s[i] != '"':
                i += 2 if s[i] == "\\" else 1
            i += 1
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _find_backtick(s: str, i: int) -> int:
    n = len(s)
    while i < n:
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == "`":
            return i
        i += 1
    return n


class _Lexer:
    def __init__(self, s: str, depth: int, out: list):
        self.s = s
        self.depth = depth
        self.out = out  # every Command found, nested ones included, in source order
        self.cmd = Command(depth)
        self.buf: list = []
        self.start = -1
        self.dynamic = False
        self.quoted = False
        self.redir = ""  # operator waiting for its target word
        self.pending: list = []  # heredocs declared on this line: (delim, strip_tabs, Command)

    # -- words and commands ------------------------------------------------------------------

    def begin(self, i: int) -> None:
        if self.start < 0:
            self.start = i

    def end_word(self, i: int) -> None:
        if self.start < 0:
            return
        w = Word("".join(self.buf), self.s[self.start : i], self.start, i, self.dynamic, self.quoted)
        self.buf, self.start, self.dynamic, self.quoted = [], -1, False, False
        if self.redir:
            op, self.redir = self.redir, ""
            if op in ("<<", "<<-"):
                self.pending.append((w.text, op == "<<-", self.cmd))
            self.cmd.redirects.append((op, w))
        else:
            self.cmd.words.append(w)

    def end_command(self, i: int, sep: str) -> None:
        self.end_word(i)
        self.redir = ""
        if self.cmd.words or self.cmd.redirects:
            self.cmd.sep = sep
            self.out.append(self.cmd)
        self.cmd = Command(self.depth)

    def nested(self, text: str) -> None:
        """Lex `text` (the inside of `$(...)`, backticks, `<(...)`) as commands of its own."""
        _Lexer(text, self.depth + 1, self.out).run()

    # -- main loop ---------------------------------------------------------------------------

    def run(self) -> list:
        s, n, i = self.s, len(self.s), 0
        while i < n:
            c = s[i]
            if c in " \t\r":
                self.end_word(i)
                i += 1
            elif c == "\n":
                self.end_command(i, "\n")
                i = self.read_heredocs(i + 1)
            elif c == "#" and self.start < 0:
                j = s.find("\n", i)
                i = n if j < 0 else j
            elif c == "\\":
                if s.startswith("\n", i + 1):
                    i += 2
                    continue
                self.begin(i)
                self.buf.append(s[i + 1 : i + 2])
                i += 2
            elif c == "'":
                self.begin(i)
                self.quoted = True
                j = s.find("'", i + 1)
                j = n if j < 0 else j
                self.buf.append(s[i + 1 : j])
                i = j + 1
            elif c == '"':
                self.begin(i)
                self.quoted = True
                i = self.double_quoted(i + 1)
            elif c == "$":
                self.begin(i)
                i = self.dollar(i)
            elif c == "`":
                self.begin(i)
                j = _find_backtick(s, i + 1)
                self.nested(s[i + 1 : j])
                self.dynamic = True
                i = j + 1
            elif c in "<>":
                i = self.redirect(i)
            elif c == "&":
                if s.startswith("&>", i):
                    self.end_word(i)
                    self.redir = "&>>" if s.startswith("&>>", i) else "&>"
                    i += len(self.redir)
                elif s.startswith("&&", i):
                    self.end_command(i, "&&")
                    i += 2
                else:
                    self.end_command(i, "&")
                    i += 1
            elif c == "|":
                op = s[i : i + 2] if s[i : i + 2] in ("||", "|&") else "|"
                self.end_command(i, "|" if op == "|&" else op)
                i += len(op)
            elif c == ";":
                self.end_command(i, ";")
                i += 2 if s.startswith(";;", i) else 1
            elif c in "()":
                self.end_command(i, c)
                i += 1
            else:
                self.begin(i)
                self.buf.append(c)
                i += 1
        self.end_command(n, "")
        return self.out

    def double_quoted(self, i: int) -> int:
        s, n = self.s, len(self.s)
        while i < n:
            c = s[i]
            if c == '"':
                return i + 1
            if c == "\\" and i + 1 < n:
                nxt = s[i + 1]
                if nxt in '$`"\\':
                    self.buf.append(nxt)
                elif nxt != "\n":
                    self.buf.append(c + nxt)
                i += 2
            elif c == "$":
                i = self.dollar(i)
            elif c == "`":
                j = _find_backtick(s, i + 1)
                self.nested(s[i + 1 : j])
                self.dynamic = True
                i = j + 1
            else:
                self.buf.append(c)
                i += 1
        return n

    def dollar(self, i: int) -> int:
        s = self.s
        if s.startswith("$((", i):
            j = find_close(s, i + 3)
            self.buf.append(s[i : j + 2])
            self.dynamic = True
            return j + 2
        if s.startswith("$(", i):
            j = find_close(s, i + 2)
            self.nested(s[i + 2 : j])
            self.buf.append(s[i : j + 1])
            self.dynamic = True
            return j + 1
        if s.startswith("$'", i):
            j = i + 2
            while j < len(s) and s[j] != "'":
                j += 2 if s[j] == "\\" else 1
            self.buf.append(s[i + 2 : j])
            self.quoted = True
            return j + 1
        if i + 1 < len(s) and _NAME_START.match(s[i + 1]):
            self.dynamic = True
        self.buf.append("$")
        return i + 1

    def redirect(self, i: int) -> int:
        s = self.s
        if s.startswith("<(", i) or s.startswith(">(", i):
            self.begin(i)
            j = find_close(s, i + 2)
            self.nested(s[i + 2 : j])
            self.buf.append(s[i : j + 1])
            self.dynamic = True
            return j + 1
        # A word made only of digits right before the operator is a file descriptor.
        if self.start >= 0 and not self.quoted and "".join(self.buf).isdigit():
            self.buf, self.start = [], -1
        else:
            self.end_word(i)
        for op in ("<<<", "<<-", "<<", "<>", "<&", ">>", ">&", ">|", "<", ">"):
            if s.startswith(op, i):
                self.redir = op
                return i + len(op)
        return i + 1  # pragma: no cover

    def read_heredocs(self, i: int) -> int:
        """Skip the bodies of heredocs declared on the line just ended; store each body on the
        command that declared it."""
        s = self.s
        while self.pending:
            delim, strip, cmd = self.pending.pop(0)
            body = []
            while i < len(s):
                j = s.find("\n", i)
                j = len(s) if j < 0 else j
                line = s[i:j]
                i = j + 1
                if (line.lstrip("\t") if strip else line) == delim:
                    break
                body.append(line)
            cmd.heredocs.append("\n".join(body))
        return i


def commands(s: str, depth: int = 0) -> list:
    """Every simple command in `s`, including those inside `$(...)`, backticks and `<(...)`."""
    return _Lexer(s, depth, []).run()


def effective(words: list) -> tuple:
    """(words from the real command name on, reparse) after skipping assignments, keywords and
    wrappers such as `sudo`, `timeout 5`, `nice -n 10`, `env A=1`. `reparse` is True when a
    wrapper (watch, eval) hands the rest to a shell as one string."""
    i, n, reparse = 0, len(words), False
    while i < n:
        t = words[i].text
        if not words[i].quoted and ASSIGNMENT.match(t):
            i += 1
            continue
        if t in KEYWORDS:
            i += 1
            continue
        base = os.path.basename(t)
        if base not in WRAPPERS:
            break
        reparse = reparse or base in REPARSE
        opts, pos = WRAPPERS[base], POSITIONAL.get(base, 0)
        i += 1
        while i < n:
            a = words[i].text
            if a == "--":
                i += 1
                break
            if a.startswith("-") and len(a) > 1:
                i += 2 if a in opts else 1
                continue
            if base == "env" and ASSIGNMENT.match(a):
                i += 1
                continue
            if pos:
                pos -= 1
                i += 1
                continue
            break
    return words[i:], reparse


def shell_script(words: list) -> Word | None:
    """For `bash -c '<script>'` (also `sh -lc`, `zsh -ec ...`): the script word, else None.
    `words` starts at the command name."""
    if not words or os.path.basename(words[0].text) not in SHELLS:
        return None
    j, found = 1, False
    while j < len(words):
        a = words[j].text
        if a in ("-o", "+o", "--rcfile", "--init-file"):
            j += 2
            continue
        if a.startswith("-") and len(a) > 1 and a != "--":
            if not a.startswith("--") and "c" in a[1:]:
                found = True
            j += 1
            continue
        break
    return words[j] if found and j < len(words) else None
