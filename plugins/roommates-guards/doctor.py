#!/usr/bin/env python3
"""Checks for roommates-guards. Prints one line per check (`ok`, `warn` or `fail`) and exits 1
if any check fails.

  python3 doctor.py

Checks: Python version, python3 on PATH (hooks.json calls it), the config file parses, each
hook's on/off state (config and ROOMMATES_DISABLE), the helper-nudge and context settings, and
that every write-guard rule compiles.
"""

from __future__ import annotations

import os
import shutil
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
sys.path.insert(0, os.path.join(HERE, "hooks"))
import roommates_common as rc  # noqa: E402
import write_rules  # noqa: E402

HOOKS = ["self-match-guard", "agent-model-nudge", "context-nudge", "write-guard"]


def checks() -> list:
    """[(level, check, detail)]"""
    out = []
    v = sys.version_info
    out.append(("ok" if v >= (3, 9) else "fail", "python", f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 9) else " (needs 3.9+)")))
    path = rc.config_path()
    try:
        cfg = rc.load_config()
        config = ("ok", "config", path if os.path.exists(path) else f"{path} (missing: all defaults)")
    except (rc.TomlError, OSError, UnicodeDecodeError) as e:
        config = ("fail", "config", f"{path}: {e}")
        cfg = {}

    py = shutil.which("python3")
    if py:
        out.append(("ok", "python3", py))
    elif rc.hook_enabled("write-guard", cfg):
        out.append(("fail", "python3", "not on PATH, and the write guard is on, so it blocks every Bash command until python3 works"))
    else:
        out.append(("warn", "python3", "not on PATH; the guard hooks need it and are skipped without it (the write guard is off)"))
    out.append(config)

    off = {x.strip() for x in os.environ.get("ROOMMATES_DISABLE", "").split(",") if x.strip()}
    for name in HOOKS:
        on = rc.hook_enabled(name, cfg)
        why = "ROOMMATES_DISABLE" if ("all" in off or name in off) else ("config" if name in (rc.get(cfg, "hooks") or {}) else "default")
        out.append(("ok", f"hook {name}", f"{'on' if on else 'off'} ({why})"))

    am = rc.get(cfg, "guards.agent_model", {})
    if not isinstance(am, dict):
        out.append(("fail", "guards.agent_model", "must be a table"))
    else:
        bad = []
        for key, kind in (
            ("expensive_models", list),
            ("read_words", list),
            ("write_words", list),
            ("gated_types", list),
            ("cheap_model", str),
        ):
            if key in am and not isinstance(am[key], kind):
                bad.append(f"{key} must be a {'list of strings' if kind is list else 'string'}")
        w = am.get("window_minutes", 30)
        if isinstance(w, bool) or not isinstance(w, (int, float)) or w <= 0:
            bad.append("window_minutes must be a positive number")
        out.append(("warn", "guards.agent_model", "; ".join(bad) + " (defaults used)") if bad else ("ok", "guards.agent_model", "valid"))

    ctx = rc.get(cfg, "guards.context", {})
    bad = []
    for key in ("first_tokens", "step_tokens"):
        val = ctx.get(key) if isinstance(ctx, dict) else None
        if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0):
            bad.append(f"{key} must be a positive number")
    out.append(("warn", "guards.context", "; ".join(bad) + " (defaults used)") if bad else ("ok", "guards.context", "valid"))

    try:
        rules = write_rules.load_rules(cfg)
    except write_rules.RuleError as e:
        out.append(("fail", "write rules", f"{e} (the write guard asks on every command until this is fixed)"))
    else:
        on = rc.hook_enabled("write-guard", cfg)
        n = len(rules)
        if on and not n:
            out.append(("warn", "write rules", "write-guard is on but has no rules, so it never prompts"))
        elif not on and n:
            out.append(("ok", "write rules", f"{n} rule(s) compile; not enforced while write-guard is off"))
        else:
            out.append(("ok", "write rules", f"{n} rule(s) compile"))
    return out


def main() -> int:
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        print(__doc__.strip())
        print("\nExit codes: 0 no failures, 1 at least one `fail` line.")
        return 0
    results = checks()
    for level, name, detail in results:
        print(f"{level} {name}: {detail}")
    return 1 if any(level == "fail" for level, _, _ in results) else 0


if __name__ == "__main__":
    sys.exit(main())
