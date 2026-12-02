"""`roommates doctor`: run every installed plugin's doctor.py and add the cross-plugin checks
(shims, services, config keys nobody reads)."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import core_config
import core_plugins as cp
import core_services
import core_shims
import roommates_common as rc

LINE = re.compile(r"^(ok|warn|fail) ([^:]+):\s?(.*)$")


def run_doctor(plugin: cp.Plugin, timeout: float) -> dict:
    """{"checks": [{level, check, detail}], "exit": code or None, "note": str}."""
    script = os.path.join(plugin.path, "doctor.py")
    if not os.path.isfile(script):
        return {"checks": [{"level": "warn", "check": "doctor", "detail": "no doctor.py in this plugin"}], "exit": None}
    try:
        proc = subprocess.Popen(
            [sys.executable, script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            # inherit the caller's directory, not the plugin's: some checks are about the project
            # you run doctor in (prompt-lint measures what a session started there loads)
            cwd=None,
            start_new_session=True,  # so a timeout can stop whatever it started too
        )
    except OSError as e:
        return {"checks": [{"level": "fail", "check": "doctor", "detail": f"can't run doctor.py: {e}"}], "exit": None}
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        out, err = proc.communicate()
        checks = parse_lines(out)
        checks.append({"level": "fail", "check": "doctor", "detail": f"doctor.py didn't finish in {timeout:g} s (stopped)"})
        return {"checks": checks, "exit": None}
    checks = parse_lines(out)
    if proc.returncode != 0 and not any(c["level"] == "fail" for c in checks):
        last = (err.strip().splitlines() or ["no output"])[-1]
        checks.append({"level": "fail", "check": "doctor", "detail": f"doctor.py exited {proc.returncode}: {last}"})
    elif not checks:
        checks.append({"level": "warn", "check": "doctor", "detail": "doctor.py printed no checks"})
    return {"checks": checks, "exit": proc.returncode}


def parse_lines(text: str) -> list:
    out = []
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        m = LINE.match(raw.strip())
        if m:
            out.append({"level": m.group(1), "check": m.group(2).strip(), "detail": m.group(3).strip()})
        else:
            out.append({"level": "info", "check": "", "detail": raw.rstrip()})
    return out


def claude_version(timeout: float = 3) -> str:
    exe = rc.which("claude")
    if not exe:
        return "not found on PATH"
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        return f"no answer in {timeout:g} s"
    except OSError as e:
        return f"can't run: {e}"
    return (r.stdout.strip().splitlines() or ["unknown"])[0] if r.returncode == 0 else f"exited {r.returncode}"


def core_checks(plugins: list, cfg: dict | None, sch: core_config.Schema, schema_problems: list) -> list:
    """Checks only the CLI can make, since they look across plugins."""
    out = [("warn", "config examples", p) for p in schema_problems]
    if cfg is None:
        return out
    unknown = core_config.unknown_keys(cfg, sch)
    for k in unknown:
        out.append(("warn", "config", f"{k}: no installed plugin reads it (a typo, or a plugin that isn't installed)"))
    if not unknown and cfg:
        out.append(("ok", "config keys", "every key is read by an installed plugin"))
    try:
        d = core_shims.bin_dir(cfg)
    except ValueError as e:
        return out + [("fail", "bin_dir", str(e))]
    out += core_shims.check(plugins, d)
    services, problems = core_services.load(plugins)
    out += core_services.check(services, problems, cfg, d)
    return out


def doctor(plugins: list, only: str | None = None, timeout: float = 10) -> dict:
    path = rc.config_path()
    cfg_error = None
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    except OSError as e:
        text, cfg_error = "", str(e)
    cfg: dict | None = {}
    if text and not cfg_error:
        try:
            cfg = rc.parse_toml(text)
        except rc.TomlError as e:
            cfg_error, cfg = str(e), None
    if cfg_error:
        cfg = None
    targets = [p for p in plugins if only is None or p.name == only]
    with ThreadPoolExecutor(max_workers=min(8, len(targets) + 1)) as pool:
        version_f = pool.submit(claude_version)
        futures = [(p, pool.submit(run_doctor, p, timeout)) for p in targets]
        results = []
        for p, f in futures:
            r = f.result()
            results.append({**p.as_dict(), "path": cp.contract(p.path), "checks": r["checks"], "exit": r["exit"]})
        claude = version_f.result()
    if only is None or only == cp.CORE:
        sch, sp = core_config.schema(plugins)
        extra = core_checks(plugins, cfg, sch, sp)
        if cfg_error:
            extra.insert(0, ("fail", "config", f"{cp.contract(path)} doesn't parse: {cfg_error}"))
        core = next((r for r in results if r["name"] == cp.CORE), None)
        if core is None:
            core = {"name": cp.CORE, "path": "", "version": "", "source": "", "checks": [], "exit": None}
            results.insert(0, core)
        core["checks"] += [{"level": lv, "check": c, "detail": d} for lv, c, d in extra]
    counts = {"ok": 0, "warn": 0, "fail": 0}
    for r in results:
        for c in r["checks"]:
            if c["level"] in counts:
                counts[c["level"]] += 1
    own = cp.manifest(cp.SELF).get("version") or rc.VERSION
    return {
        "roommates": own,
        "platform": rc.describe_platform(),
        "claude": claude,
        "config": {"path": cp.contract(path), "exists": bool(text) or os.path.exists(path), "error": cfg_error},
        "plugins": results,
        "summary": counts,
    }


def render(report: dict) -> list:
    cfg = report["config"]
    state = (
        f"doesn't parse: {cfg['error']}"
        if cfg["error"]
        else ("parses" if cfg["exists"] else "missing (all defaults; roommates config init)")
    )
    out = [
        f"roommates {report['roommates']} on {report['platform']}",
        f"Claude Code: {report['claude']}",
        f"config: {cfg['path']} {state}",
    ]
    for r in report["plugins"]:
        where = f"  {r['version']}, {r['source']}: {r['path']}" if r["path"] else ""
        out += ["", f"{r['name']}{where}"]
        for c in r["checks"]:
            out.append(f"  {c['detail']}" if c["level"] == "info" else f"  {c['level']} {c['check']}: {c['detail']}")
    s = report["summary"]
    out += ["", f"{s['ok']} ok, {s['warn']} warn, {s['fail']} fail"]
    return out
