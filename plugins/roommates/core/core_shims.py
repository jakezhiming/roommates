"""`roommates link`: stable shims in bin_dir for every roommates CLI.

A shim is a few lines of POSIX sh. It asks the resolver (core_plugins.RESOLVER, inlined) for the
plugin's current install folder and execs the CLI there, so a systemd unit or your own terminal
keeps working after Claude Code moves the plugin to a new version folder.
"""

from __future__ import annotations

import json
import os
import re

import core_plugins as cp
import roommates_common as rc

MARK = "# roommates-shim "
DEFAULT_BIN_DIR = "~/.local/bin"


def bin_dir(cfg: dict, override: str | None = None) -> str:
    v = override or rc.get(cfg, "general.bin_dir", DEFAULT_BIN_DIR)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"[general] bin_dir must be a path, not {v!r}")
    return rc.expand(v)


def sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def render(plugin: cp.Plugin, cli: str) -> str:
    meta = {"plugin": plugin.name, "market": plugin.market, "cli": cli, "pinned": plugin.path if plugin.pinned else ""}
    return (
        "#!/bin/sh\n"
        f"{MARK}{json.dumps(meta, sort_keys=True)}\n"
        "# Written by `roommates link`; remove with `roommates link --remove`. It finds the plugin's\n"
        "# current install at run time, so it keeps working across plugin updates.\n"
        f"plugin={sh_quote(meta['plugin'])}\n"
        f"market={sh_quote(meta['market'])}\n"
        f"pinned={sh_quote(meta['pinned'])}\n"
        f'dir=$(python3 -c \'{cp.RESOLVER_MAIN}\' "$plugin" "$market" "$pinned") || exit 127\n'
        f'exec "$dir/bin/"{sh_quote(cli)} "$@"\n'
    )


def read_meta(path: str) -> dict | None:
    """The shim's metadata, or None when `path` isn't a roommates shim."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(4096)
    except OSError:
        return None
    lines = head.split("\n", 2)
    if len(lines) < 2 or lines[0] != "#!/bin/sh" or not lines[1].startswith(MARK):
        return None
    try:
        meta = json.loads(lines[1][len(MARK) :])
    except ValueError:
        return None
    return meta if isinstance(meta, dict) and meta.get("plugin") and meta.get("cli") else None


def _scan(d: str) -> tuple:
    """({filename: meta} for the shims roommates manages in `d`, [(filename, meta)] for files that
    only look like one). A managed shim is a regular file directly in `d` named after the CLI its
    header names, as `link` writes it. A renamed copy (`test-pg.bak`) or a symlink to a shim is
    someone's own file: left alone."""
    ours, copies = {}, []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return ours, copies
    for n in names:
        path = os.path.join(d, n)
        meta = read_meta(path)
        if meta is None:
            continue
        if n == meta["cli"] and not os.path.islink(path) and os.path.isfile(path):
            ours[n] = meta
        else:
            copies.append((n, meta))
    return ours, copies


def existing(d: str) -> dict:
    """{filename: meta} for every roommates shim in `d` that roommates manages."""
    return _scan(d)[0]


def left_alone(d: str) -> list:
    """Lines naming the files that look like shims but aren't ours to change."""
    return [
        f"leave   {cp.contract(os.path.join(d, n))} alone (a copy of the {meta['cli']} shim under another name or a link; "
        "delete it yourself if you don't need it)"
        for n, meta in _scan(d)[1]
    ]


def wanted(plugins: list) -> tuple:
    """({cli: plugin}, [clash messages]). The first plugin in order wins a clash."""
    out: dict = {}
    clashes = []
    for p in plugins:
        for cli in p.clis():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", cli):
                clashes.append(f"skip {p.name}/bin/{cli}: not a safe file name")
            elif cli in out:
                clashes.append(f"skip {p.name}/bin/{cli}: {out[cli].name} already provides {cli}")
            else:
                out[cli] = p
    return out, clashes


def on_path(d: str, path_env: str | None = None) -> bool:
    entries = (path_env if path_env is not None else os.environ.get("PATH", "")).split(os.pathsep)
    real = os.path.realpath(d)
    return any(e and os.path.realpath(os.path.expanduser(e)) == real for e in entries)


def link(plugins: list, d: str, dry_run: bool = False) -> tuple:
    """Write or refresh shims; remove our shims that no longer point at a CLI. Returns
    (lines, problems): what was (or would be) done, and errors such as a foreign file."""
    lines, problems = [], []
    want, clashes = wanted(plugins)
    problems += clashes
    have = existing(d)
    verb = "would " if dry_run else ""
    if not dry_run and want:
        os.makedirs(d, exist_ok=True)
    for cli, p in sorted(want.items()):
        target = os.path.join(d, cli)
        text = render(p, cli)
        if os.path.lexists(target) and cli not in have:
            problems.append(f"skip {cp.contract(target)}: exists and isn't a roommates shim (move it away, then run roommates link again)")
            continue
        try:
            with open(target, encoding="utf-8") as fh:
                same = fh.read() == text
        except OSError:
            same = False
        if same and os.access(target, os.X_OK):
            lines.append(f"ok      {cli} -> {p.name}")
            continue
        lines.append(
            f"{verb}{'update' if cli in have else 'link'}  {cp.contract(target)} -> {p.name}"
            + (f" (pinned to {cp.contract(p.path)})" if p.pinned else "")
        )
        if not dry_run:
            rc.atomic_write(target, text, 0o755)
    for name, meta in sorted(have.items()):
        if name not in want:
            lines.append(f"{verb}remove {cp.contract(os.path.join(d, name))} ({meta['plugin']} no longer provides {meta['cli']})")
            if not dry_run:
                os.unlink(os.path.join(d, name))
    return lines + left_alone(d), problems


def unlink_all(d: str, dry_run: bool = False) -> list:
    lines = []
    for name in sorted(existing(d)):
        lines.append(f"{'would ' if dry_run else ''}remove {cp.contract(os.path.join(d, name))}")
        if not dry_run:
            os.unlink(os.path.join(d, name))
    return lines + left_alone(d) if lines else lines


def check(plugins: list, d: str) -> list:
    """Doctor checks: [(level, check, detail)]."""
    out = []
    want, _ = wanted(plugins)
    have = existing(d)
    if not have:
        return [("ok", "shims", f"none in {cp.contract(d)} (only needed outside sessions: services and your terminal; roommates link)")]
    broken = []
    for name, meta in sorted(have.items()):
        path, why = cp.resolve(meta["plugin"], meta.get("market") or cp.MARKETPLACE, meta.get("pinned") or "")
        if why:
            broken.append(f"{name} ({why})")
        elif not os.path.isfile(os.path.join(path, "bin", meta["cli"])):
            broken.append(f"{name} ({meta['plugin']} has no bin/{meta['cli']} any more)")
    missing = [c for c in sorted(want) if c not in have]
    foreign = [c for c in sorted(want) if c not in have and os.path.lexists(os.path.join(d, c))]
    for b in broken:
        out.append(("fail", "shims", f"broken: {b}; run roommates link"))
    if foreign:
        out.append(("warn", "shims", f"not roommates shims, left alone: {', '.join(cp.contract(os.path.join(d, c)) for c in foreign)}"))
    missing = [c for c in missing if c not in foreign]
    if missing:
        out.append(("warn", "shims", f"not linked yet: {', '.join(missing)} (roommates link)"))
    if not broken:
        out.append(("ok", "shims", f"{len(have)} in {cp.contract(d)}, all resolve to a live install"))
    return out  # bin_dir on PATH is doctor.py's check
