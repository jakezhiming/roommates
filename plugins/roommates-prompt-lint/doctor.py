#!/usr/bin/env python3
"""Checks for roommates-prompt-lint. One line per check: `ok|warn|fail <check>: <detail>`.

  python3 doctor.py            checks for the current directory's project
  python3 doctor.py DIR        checks for DIR

Exit codes: 0 no check failed (warnings are fine), 1 a check failed.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
import roommates_common as rc  # noqa: E402


def load_cli():
    path = os.path.join(HERE, "bin", "prompt-budget")
    loader = importlib.machinery.SourceFileLoader("prompt_budget", path)
    spec = importlib.util.spec_from_loader("prompt_budget", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def checks(project: str) -> list:
    out = []
    v = sys.version_info
    if v >= (3, 9):
        out.append(("ok", "python", f"{v.major}.{v.minor}.{v.micro}"))
    else:
        out.append(("fail", "python", f"{v.major}.{v.minor} is too old; prompt-budget needs 3.9 or newer"))
        return out
    pb = load_cli()
    where = pb.tilde(rc.config_path())
    try:
        cfg = rc.load_config()
    except (rc.TomlError, OSError) as e:
        out.append(("fail", "config", f"{where}: {e}"))
        return out
    s, errors = pb.load_settings(cfg)
    if errors:
        out.append(("fail", "config", f"{where}: " + "; ".join(errors)))
        return out
    has = isinstance(cfg.get("prompt_lint"), dict)
    out.append(("ok", "config", f"[prompt_lint] in {where} is valid" if has else "no [prompt_lint] section, using the defaults"))
    try:
        rep = pb.analyse(project, s)
    except Exception as e:  # a doctor check must report, not crash
        out.append(("warn", "budget", f"could not measure {pb.tilde(project)}: {type(e).__name__}: {e}"))
        return out
    t = rep["totals"]
    summary = f"~{t['total_tokens']:,} tokens always loaded in {pb.tilde(project)}"
    if rep["over"]:
        names = [it.get("name") or it["what"] for it in rep["items"] if it["status"] == "over"]
        names += ["skill listing"] * (t["skill_listing_status"] == "over") + ["total"] * (t["total_status"] == "over")
        out.append(("warn", "budget", f"{rep['over']} over budget ({', '.join(names)}); {summary}; run prompt-budget"))
    else:
        warn = f", {rep['warnings']} warning{'s' if rep['warnings'] != 1 else ''} (run prompt-budget)" if rep["warnings"] else ""
        out.append(("ok", "budget", f"everything within budget, {summary}{warn}"))
    return out


def main(argv: list | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    project = os.path.abspath(os.path.expanduser(args[0])) if args else os.getcwd()
    results = checks(project)
    for status, name, detail in results:
        print(f"{status} {name}: {detail}")
    return 1 if any(r[0] == "fail" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
