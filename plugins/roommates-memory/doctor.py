#!/usr/bin/env python3
"""Checks for roommates-memory. Prints `ok|warn|fail <check>: <detail>` per line; exit 1 on any fail.

python3 doctor.py
"""

from __future__ import annotations

import os
import re
import shutil
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(_HERE, "lib"))
sys.path.insert(0, os.path.join(_HERE, "mem"))
import roommates_common as rc  # noqa: E402

THRESHOLDS = ("floor_gb", "warn_gb", "reap_gb", "kill_gb")
NUMBERS = (
    "jest_max_workers",
    "max_parallel",
    "wait_seconds",
    "poll_seconds",
    "booking_max_seconds",
    "booking_grace_seconds",
    "kill_min_job_gb",
    "notify_every_minutes",
    "pressure_idle_minutes",
    "idle_minutes",
)
SWITCHES = ("cap_workers", "deny_fanout", "hold_heavy")
HOOK_TIMEOUT = 120


def config_problems(cfg: dict) -> list:
    """Human-readable problems with the [memory] section (empty when fine)."""
    out = []
    mem = rc.get(cfg, "memory", {})
    if not isinstance(mem, dict):
        return ["[memory] is not a table"]
    for k in THRESHOLDS:
        v = mem.get(k, "auto")
        if v != "auto" and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
            out.append(f'memory.{k} must be "auto" or a positive number, not {v!r}')
    for k in NUMBERS:
        v = mem.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
            out.append(f"memory.{k} must be a positive number, not {v!r}")
    for k in SWITCHES:
        if k in mem and not isinstance(mem[k], bool):
            out.append(f"memory.{k} must be true or false")
    wait = mem.get("wait_seconds", 100)
    if isinstance(wait, (int, float)) and wait >= HOOK_TIMEOUT - 5:
        out.append(f"memory.wait_seconds ({wait}) must stay 5 s under the hook timeout ({HOOK_TIMEOUT} s), or the hook is killed mid-wait")
    costs = mem.get("costs", {})
    if not isinstance(costs, dict) or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in costs.values()):
        out.append("[memory.costs] values must be numbers (GB)")
    for i, r in enumerate(mem.get("heavy", []) or []):
        if not isinstance(r, dict) or not isinstance(r.get("match"), str):
            out.append(f"[[memory.heavy]] #{i + 1} needs match = '<regex>'")
            continue
        try:
            re.compile(r["match"])
        except re.error as e:
            out.append(f"[[memory.heavy]] #{i + 1} match is not a valid regex: {e}")
    return out


def checks() -> list:
    res = []
    v = sys.version_info
    res.append(("ok" if v >= (3, 9) else "fail", "python", f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 9) else " (needs 3.9+)")))
    plat = rc.platform_name()
    res.append(("ok" if plat in ("linux", "wsl", "macos") else "fail", "platform", rc.describe_platform()))
    if plat in ("linux", "wsl"):
        cg = rc.cgroup_memory()
        source = "/proc/meminfo" + (f", capped by the cgroup limit ({rc.gb(cg['limit'])})" if cg else "")
        res.append(("ok" if os.access("/proc/meminfo", os.R_OK) else "fail", "memory source", source))
    elif plat == "macos":
        missing = [t for t in ("vm_stat", "sysctl", "ps") if not shutil.which(t)]
        res.append(("fail" if missing else "ok", "memory source", f"missing {', '.join(missing)}" if missing else "vm_stat, sysctl, ps"))
    try:
        cfg = rc.load_config()
    except rc.TomlError as e:
        res.append(("fail", "config", f"{rc.config_path()}: {e}"))
        cfg = {}
    else:
        problems = config_problems(cfg)
        res += [("fail", "config", p) for p in problems] or [("ok", "config", "[memory] valid" if cfg else "no config file; defaults")]
    try:
        import memcore

        mem = rc.memory()
        t = memcore.thresholds(cfg, mem["total"])
        res.append(
            (
                "ok",
                "thresholds",
                f"{rc.gb(mem['total'])} RAM: heavy commands leave {t['floor_gb']:.1f} GB, warn < {t['warn_gb']:.1f}, "
                f"stop idle sessions < {t['reap_gb']:.1f}, stop an agent job < {t['kill_gb']:.1f} GB RAM",
            )
        )
    except Exception as e:  # noqa: BLE001 - a doctor reports, it doesn't crash
        res.append(("fail", "thresholds", f"can't read memory: {e}"))
    method = str(rc.get(cfg, "general.notify", "auto"))
    if method == "none":
        res.append(("warn", "notifications", 'turned off ([general] notify = "none"): mem-watch acts silently'))
    elif method == "auto":
        found = {"macos": "osascript", "wsl": "powershell.exe"}.get(plat, "notify-send")
        if plat == "wsl" and not shutil.which(found):
            found = "notify-send"
        ok = plat == "macos" or bool(shutil.which(found))
        res.append(("ok" if ok else "warn", "notifications", found if ok else "no notify-send (or powershell.exe on WSL): no alerts"))
    else:
        res.append(("ok", "notifications", method))
    if plat in ("linux", "wsl"):
        has = shutil.which("earlyoom") or os.path.exists("/usr/bin/earlyoom")
        res.append(("ok" if has else "warn", "earlyoom", "installed" if has else "not installed (optional: system/earlyoom.conf.example)"))
    on = rc.hook_enabled("heavy-cmd-guard", cfg)
    res.append(("ok" if on else "warn", "hook", "heavy-cmd-guard " + ("on" if on else "off (kill switch)")))
    return res


def main() -> int:
    res = checks()
    for status, name, detail in res:
        print(f"{status} {name}: {detail}")
    return 1 if any(s == "fail" for s, _, _ in res) else 0


if __name__ == "__main__":
    sys.exit(main())
