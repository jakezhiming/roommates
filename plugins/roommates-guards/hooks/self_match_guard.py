#!/usr/bin/env python3
"""PreToolUse hook (Bash, Monitor): deny a `pgrep -f` / `pkill -f` that matches its own shell.

Claude Code runs each command as `bash -c '<the whole command>'`, so that shell's command line
contains the pattern. `pgrep -f job.py` then always finds a process (the shell itself):
`until ! pgrep -f job.py; do sleep 3; done` never ends, an alive check always says alive, and
`pkill -f job.py` kills the calling shell. The check: does the pattern, read as an extended
regex, match the command's own text? A bracketed pattern (`'[j]ob.py'`) passes unless the bare
name appears elsewhere in the command. Patterns built from `$var` or `$(...)` are skipped.

This is a procps problem (Linux, WSL). BSD pgrep/pkill (macOS) leave out their own ancestors,
the calling shell included, unless `-a` is given, so there only calls with `-a` are checked.

Fails open: any error prints nothing and exits 0.
"""

from __future__ import annotations

import os
import re
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)
import roommates_common as rc  # noqa: E402
import shell_lex as sl  # noqa: E402

NAME = "self-match-guard"
TOOLS = {"pgrep", "pkill"}

# pgrep/pkill options that take a separate value (procps-ng and BSD).
VALUE_SHORT = set("dgGPstuUFOrq")
VALUE_LONG = {
    "--delimiter", "--pgroup", "--group", "--parent", "--session", "--terminal", "--euid", "--uid",
    "--pidfile", "--ns", "--nslist", "--older", "--runstates", "--signal", "--env", "--queue", "--cgroup",
}  # fmt: skip
LONG_FLAGS = {"--full": "f", "--exact": "x", "--ignore-case": "i", "--inverse": "v"}
SIGNAL = re.compile(r"^-(\d+|SIG[A-Z0-9+-]+|[A-Z]{2,}[A-Z0-9+-]*)$")

POSIX_CLASSES = {
    "[:alpha:]": "a-zA-Z", "[:digit:]": "0-9", "[:alnum:]": "a-zA-Z0-9", "[:upper:]": "A-Z",
    "[:lower:]": "a-z", "[:space:]": r"\s", "[:blank:]": r" \t", "[:xdigit:]": "0-9A-Fa-f",
    "[:punct:]": r"!-/:-@\[-`{-~", "[:word:]": r"\w",
}  # fmt: skip


class Call:
    """One pgrep/pkill call: the tool, its pattern word, its flags, and how its text sits in the
    full command (for building the fixed command)."""

    def __init__(self, tool: str, pattern: sl.Word, flags: str, top_level: bool, outer_quote: str):
        self.tool, self.pattern, self.flags = tool, pattern, flags
        self.top_level, self.outer_quote = top_level, outer_quote


def parse_call(tool: str, args: list) -> tuple:
    """(pattern Word or None, flags) from pgrep/pkill arguments."""
    flags, i = "", 0
    while i < len(args):
        a = args[i].text
        if a == "--":
            return (args[i + 1] if i + 1 < len(args) else None), flags
        if a.startswith("--"):
            name = a.split("=", 1)[0]
            flags += LONG_FLAGS.get(name, "")
            i += 2 if (name in VALUE_LONG and "=" not in a) else 1
            continue
        if a.startswith("-") and len(a) > 1:
            if tool == "pkill" and SIGNAL.match(a):
                i += 1
                continue
            letters, skip = a[1:], 1
            for k, ch in enumerate(letters):
                if ch in VALUE_SHORT:
                    if k == len(letters) - 1:
                        skip = 2
                    break
                flags += ch
            i += skip
            continue
        return args[i], flags
    return None, flags


def find_calls(cmd: str, depth: int = 0, outer_quote: str = "") -> list:
    """Every pgrep/pkill call in `cmd`, following `bash -c`, `watch`, `eval`, `$(...)` and
    scripts fed to a shell by heredoc."""
    out: list = []
    if depth > 4:
        return out
    for c in sl.commands(cmd):
        words, reparse = sl.effective(c.words)
        if not words:
            continue
        quote = outer_quote
        if reparse:
            out += find_calls(" ".join(w.text for w in words), depth + 1, quote or "'")
            continue
        script = sl.shell_script(words)
        if script is not None:
            out += find_calls(script.text, depth + 1, quote or script.raw[:1])
            continue
        name = os.path.basename(words[0].text)
        if name in sl.SHELLS:
            for body in c.heredocs:  # bash <<'EOF' ... EOF runs the body
                out += find_calls(body, depth + 1, quote)
            continue
        if name in TOOLS:
            pat, flags = parse_call(name, words[1:])
            if pat is not None:
                out.append(Call(name, pat, flags, depth == 0 and c.depth == 0, quote))
    return out


def ere_to_py(pat: str) -> str:
    """Translate the bits of POSIX extended regex that Python's `re` reads differently."""
    for k, v in POSIX_CLASSES.items():
        pat = pat.replace(k, v)
    return pat.replace(r"\<", r"\b").replace(r"\>", r"\b")


def matches(pat: str, text: str, ignore_case: bool) -> bool:
    """Does pgrep's pattern match `text`? glibc regexes let `.` match a newline, so DOTALL."""
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    try:
        return re.search(ere_to_py(pat), text, flags) is not None
    except re.error:
        return (pat.lower() in text.lower()) if ignore_case else (pat in text)


def sees_own_shell(flags: str, platform: str | None = None) -> bool:
    """Can a call with these flags list its own calling shell? procps (Linux, WSL) never leaves
    it out. BSD pgrep/pkill (macOS) leave out their ancestors unless `-a` is given."""
    if (platform or sys.platform) == "darwin":
        return "a" in flags
    return True


def self_matches(cmd: str, platform: str | None = None) -> list:
    """The calls in `cmd` whose pattern matches the command's own text and that can see their own
    shell on `platform` (default: this machine's `sys.platform`)."""
    hits = []
    for call in find_calls(cmd):
        if "f" not in call.flags or "x" in call.flags or "v" in call.flags:
            continue  # without -f only process names are matched; -x needs the whole line; -v inverts
        if not sees_own_shell(call.flags, platform):
            continue
        if call.pattern.dynamic or not call.pattern.text:
            continue
        if matches(call.pattern.text, cmd, "i" in call.flags):
            hits.append(call)
    return hits


def bracket(pat: str) -> str | None:
    """`job.py` -> `[j]ob.py`, `a.py|b.py` -> `[a].py|[b].py`: in each alternative, the first
    literal letter or digit bracketed. None when the pattern already has a bracket expression
    (bracketing more won't help) or an alternative has no literal letter."""
    out, i, need = [], 0, True
    while i < len(pat):
        c = pat[i]
        if c == "\\":
            out.append(pat[i : i + 2])
            i += 2
            continue
        if c == "[":
            return None
        if c == "{":
            j = pat.find("}", i)
            j = len(pat) - 1 if j < 0 else j
            out.append(pat[i : j + 1])
            i = j + 1
            continue
        if c == "|":
            if need:
                return None
            need = True
        elif need and (c.isalnum() or c == "_"):
            out.append("[" + c + "]")
            need = False
            i += 1
            continue
        out.append(c)
        i += 1
    return None if need else "".join(out)


def fixed_command(cmd: str, call: Call) -> str | None:
    """The command with this call's pattern bracketed and quoted, or None if it can't be built."""
    new = bracket(call.pattern.text)
    if new is None:
        return None
    q = '"' if call.outer_quote == "'" else "'"
    if q in new or (q == '"' and re.search(r'[$`\\"]', new)):
        return None
    new = q + new + q
    raw = call.pattern.raw
    if call.top_level and cmd[call.pattern.start : call.pattern.end] == raw:
        return cmd[: call.pattern.start] + new + cmd[call.pattern.end :]
    if raw and cmd.count(raw) == 1:
        return cmd.replace(raw, new)
    return None


HOW = (
    "Your shell tool runs this whole command as `bash -c '<command>'`, so that shell's own command line "
    "contains the pattern and matches it: a wait loop never ends, an alive check always says alive, "
    "and pkill kills this shell."
)
WAIT = (
    "To wait for a job, run the job itself in the background (in Claude Code, run_in_background tells you "
    "when it exits), or keep its pid and loop on `while kill -0 <pid> 2>/dev/null; do sleep 2; done`."
)


def decide(event: dict, cfg: dict, platform: str | None = None) -> str | None:
    """The deny reason for this tool call, or None to let it run. `platform` is a `sys.platform`
    value (default: this machine's)."""
    if event.get("tool_name") not in ("Bash", "Monitor"):
        return None
    cmd = (event.get("tool_input") or {}).get("command")
    if not isinstance(cmd, str) or ("pgrep" not in cmd and "pkill" not in cmd):
        return None
    hits = self_matches(cmd, platform)
    if not hits:
        return None
    call = hits[0]
    shown = f"`{call.tool} -{call.flags} {call.pattern.raw}`"
    reason = f"roommates self-match guard: {shown} matches this command's own text. {HOW}"
    fix = fixed_command(cmd, call)
    if fix is not None and not self_matches(fix, platform):
        if len(fix) > 1500:
            fix = fix[:1500] + " ..."
        reason += f" Bracket one letter so the pattern no longer matches itself:\n{fix}\n"
    elif "[" in call.pattern.text or (fix is not None and self_matches(fix, platform)):
        reason += (
            " A bracketed pattern doesn't help here: the bare name also appears elsewhere in this command "
            "(for example, the same command starts the job). Start the job in a separate call."
        )
    else:
        reason += " Bracket one letter of the pattern (`pgrep -f '[j]ob.py'`) and keep the bare name out of the rest of the command."
    if (platform or sys.platform) == "darwin":
        reason += " On macOS, dropping `-a` also works: without it pgrep and pkill skip their own calling shell."
    return reason + " " + WAIT


def main(event: dict, cfg: dict) -> None:
    reason = decide(event, cfg)
    if reason:
        rc.deny(reason)


if __name__ == "__main__":
    rc.run_hook(NAME, main)
