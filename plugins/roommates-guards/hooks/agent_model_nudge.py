#!/usr/bin/env python3
"""PreToolUse hook (Agent, Task): ask read-only helpers to run on the cheaper model.

A general-purpose helper with no `model` inherits the session's model. When that model is an
expensive one and the helper's description reads as read-only work (a check, an audit, a sweep,
research, labelling), deny the call once and ask for `model: "<cheap_model>"`. The same call
resent unchanged within the window goes through, so a session that needs the expensive model
for it can still have it. Helpers that write code pass.

Fails open: any error prints nothing and exits 0.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)
import roommates_common as rc  # noqa: E402
import transcript_tail  # noqa: E402

NAME = "agent-model-nudge"
TOOLS = ("Agent", "Task")  # "Task" is the tool's name in older Claude Code releases

DEFAULTS = {
    "expensive_models": ["opus", "fable"],
    "cheap_model": "sonnet",
    "window_minutes": 30,
    "gated_types": ["general-purpose", ""],
    "read_words": [
        "check", "read", "audit", "sweep", "research", "label", "summarise", "summarize", "summary",
        "verify", "verified", "investigate", "inspect", "trace", "survey", "compare", "measure", "count",
        "look up", "lookup", "find", "search", "scan", "list", "query", "queries", "study", "explore", "map",
    ],
    "write_words": [
        "fix", "implement", "add", "build", "write", "writing", "edit", "refactor", "migrate", "port",
        "create", "remove", "delete", "rename", "update", "change", "patch", "rewrite", "apply", "address",
        "commit", "deploy", "ship", "release",
    ],
}  # fmt: skip


def setting(cfg: dict, key: str):
    v = rc.get(cfg, "guards.agent_model." + key)
    want = type(DEFAULTS[key])
    if isinstance(v, bool) or not isinstance(v, want) and not (want is int and isinstance(v, float)):
        return DEFAULTS[key]
    return v


def word_regex(words: list):
    """A case-insensitive regex for any of `words`, with simple endings (s, es, ed, d, ing)."""
    alts = sorted({r"\s+".join(map(re.escape, str(w).split())) for w in words if str(w).strip()}, key=len, reverse=True)
    if not alts:
        return re.compile(r"(?!x)x")
    return re.compile(r"\b(?:" + "|".join(alts) + r")(?:s|es|ed|d|ing)?\b", re.IGNORECASE)


def readonly(desc: str, read_re, write_re) -> bool:
    """Does this description read as read-only work? It needs a read word; a write word as the
    first word rules it out; a read word as the first or last word rules it in ("Audit the
    login flow", "Login fix check"); otherwise any write word rules it out."""
    words = re.findall(r"[\w'-]+", desc)
    if not words or not read_re.search(desc):
        return False
    if write_re.search(words[0]):
        return False
    if read_re.search(words[0]) or read_re.search(words[-1]):
        return True
    return not write_re.search(desc)


def is_expensive(model: str, families: list) -> bool:
    m = model.lower()
    return any(str(f).lower() in m for f in families if str(f).strip())


def seen_before(key: str, session: str, window_s: float, now: float, root: str | None = None) -> bool:
    """True if this exact call was denied within the window; records it otherwise. One small
    JSON file per session; files and entries older than the window are pruned."""
    d = root or rc.state_dir(NAME)
    path = os.path.join(d, rc.session_key(session or "") + ".json")
    entries: dict = {}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        entries = {k: float(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        entries = {}
    if now - entries.get(key, -1e18) < window_s:
        return True
    entries = {k: v for k, v in entries.items() if now - v < window_s}
    entries[key] = now
    rc.atomic_write(path, json.dumps(entries))
    for f in os.listdir(d):
        p = os.path.join(d, f)
        try:
            if f.endswith(".json") and p != path and now - os.path.getmtime(p) > window_s:
                os.unlink(p)
        except OSError:
            pass
    return False


def decide(event: dict, cfg: dict, now: float | None = None, root: str | None = None) -> str | None:
    """The deny reason for this Agent call, or None to let it run."""
    if event.get("tool_name") not in TOOLS:
        return None
    ti = event.get("tool_input")
    if not isinstance(ti, dict):
        return None
    stype = str(ti.get("subagent_type") or "")
    if stype == "fork" or stype not in [str(t) for t in setting(cfg, "gated_types")]:
        return None
    families = setting(cfg, "expensive_models")
    model = str(ti.get("model") or "").strip()
    if model and model != "inherit":
        if not is_expensive(model, families):
            return None
        runs_on = f"`{model}`"
    else:
        last = transcript_tail.last_main_usage(event.get("transcript_path") or "")
        session_model = last["model"] if last else ""
        if session_model and not is_expensive(session_model, families):
            return None
        runs_on = f"the session's model ({session_model})" if session_model else "the session's model"
    desc = str(ti.get("description") or "").strip() or str(ti.get("prompt") or "").strip().split("\n", 1)[0][:200]
    if not readonly(desc, word_regex(setting(cfg, "read_words")), word_regex(setting(cfg, "write_words"))):
        return None
    window = float(setting(cfg, "window_minutes"))
    key = hashlib.sha256(json.dumps([event.get("tool_name"), ti], sort_keys=True, default=str).encode()).hexdigest()[:20]
    if seen_before(key, str(event.get("session_id") or ""), window * 60, time.time() if now is None else now, root):
        return None
    cheap = setting(cfg, "cheap_model")
    return (
        f"roommates agent-model nudge: this helper looks read-only ({desc!r}) and would run on {runs_on}. "
        "Read-only work (checks, reads, audits, sweeps, research, labelling) is usually fine on a cheaper model: "
        f'resend with `model: "{cheap}"`. '
        f"If it really needs {runs_on} (it writes code, or it is a hard judgment call), resend this exact call "
        f"unchanged within {window:g} minutes and it goes through."
    )


def main(event: dict, cfg: dict) -> None:
    reason = decide(event, cfg)
    if reason:
        rc.deny(reason)


if __name__ == "__main__":
    rc.run_hook(NAME, main)
