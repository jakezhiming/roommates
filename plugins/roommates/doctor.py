#!/usr/bin/env python3
"""Checks for the roommates core plugin. Prints `ok|warn|fail <check>: <detail>` per line and
exits 1 if any check fails.

  python3 doctor.py

Checks: Python version, python3 on PATH (the shims call it), the config file parses, and that
[general] bin_dir (where `roommates link` puts the shims) is on PATH. `roommates doctor` runs this
and then the checks that look across plugins.
"""

from __future__ import annotations

import os
import shutil
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
import roommates_common as rc  # noqa: E402


def checks() -> list:
    out = []
    v = sys.version_info
    out.append(("ok" if v >= (3, 9) else "fail", "python", f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 9) else " (needs 3.9+)")))
    py = shutil.which("python3")
    out.append(("ok", "python3", py) if py else ("fail", "python3", "not on PATH; the hooks, CLIs and shims all run python3"))
    path = rc.config_path()
    shown = path.replace(os.path.expanduser("~"), "~", 1) if os.path.expanduser("~") not in ("", "/") else path
    try:
        cfg = rc.load_config()
    except (rc.TomlError, OSError, UnicodeDecodeError) as e:
        out.append(("fail", "config", f"{shown}: {e}"))
        cfg = {}
    else:
        out.append(("ok", "config", shown if os.path.exists(path) else f"{shown} (missing: all defaults; roommates config init writes it)"))
    raw = rc.get(cfg, "general.bin_dir", "~/.local/bin")
    if not isinstance(raw, str) or not raw.strip():
        out.append(("fail", "bin_dir", f"[general] bin_dir must be a path, not {raw!r}"))
        return out
    d = os.path.realpath(rc.expand(raw))
    on_path = any(e and os.path.realpath(os.path.expanduser(e)) == d for e in os.environ.get("PATH", "").split(os.pathsep))
    if on_path:
        out.append(("ok", "bin_dir", f"{raw} is on PATH"))
    else:
        out.append(("warn", "bin_dir", f"{raw} is not on PATH; the shims from `roommates link` work for services but not in your terminal"))
    return out


def main() -> int:
    res = checks()
    for level, name, detail in res:
        print(f"{level} {name}: {detail}")
    return 1 if any(level == "fail" for level, _, _ in res) else 0


if __name__ == "__main__":
    sys.exit(main())
