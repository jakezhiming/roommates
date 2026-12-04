"""Shared helpers for every roommates plugin.

This file is the one source of truth. `scripts/sync-common` copies it into each plugin's
`lib/` folder, because Claude Code installs every plugin on its own and plugins cannot import
from one another. Edit it here, run `scripts/sync-common`, commit both. CI fails on drift.

Stdlib only. Runs on Python 3.9 (the python3 macOS ships), so no `tomllib` (3.11), no `match`.

Import it from a plugin script with:

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib"))
    import roommates_common as rc
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import re
import sys
import time

TYPE_CHECKING = False
if TYPE_CHECKING:  # annotations only: importing typing costs every hook start-up
    from collections.abc import Iterator
    from typing import Any, Callable


class _LazyModule:
    """Imports a stdlib module on first attribute access. Every hook imports this file on every
    tool call, and most calls never need subprocess, tempfile and friends."""

    def __init__(self, name: str):
        self._name = name
        self._mod = None

    def __getattr__(self, attr: str) -> Any:
        if self._mod is None:
            self._mod = importlib.import_module(self._name)
        return getattr(self._mod, attr)


_dt = _LazyModule("datetime")
platform = _LazyModule("platform")
shutil = _LazyModule("shutil")
subprocess = _LazyModule("subprocess")
tempfile = _LazyModule("tempfile")

VERSION = "1.2.0"

# ---------------------------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------------------------


def expand(path: str) -> str:
    """`~` and `$VARS` expanded, made absolute."""
    return os.path.abspath(os.path.expandvars(os.path.expanduser(path)))


def xdg_dir(var: str, fallback: str) -> str:
    """An XDG base directory: `$var` when it is an absolute path (the spec ignores relative
    ones), else `fallback` with `~` expanded. xdg_dir("XDG_CONFIG_HOME", "~/.config")"""
    v = os.environ.get(var, "")
    return v if os.path.isabs(v) else os.path.expanduser(fallback)


_xdg = xdg_dir  # the old private name


def contract_home(path: str) -> str:
    """`path` with a leading $HOME shown as `~`, for output and docs (`/home/me/x` -> `~/x`)."""
    home = os.path.expanduser("~").rstrip(os.sep)
    if not home or not path:
        return path
    if path == home or path.startswith(home + os.sep):
        return "~" + path[len(home) :]
    return path


def config_dir() -> str:
    return os.path.join(xdg_dir("XDG_CONFIG_HOME", "~/.config"), "roommates")


def config_path() -> str:
    """The user config file: $ROOMMATES_CONFIG, else ~/.config/roommates/config.toml."""
    return expand(os.environ["ROOMMATES_CONFIG"]) if os.environ.get("ROOMMATES_CONFIG") else os.path.join(config_dir(), "config.toml")


def secrets_path() -> str:
    """The secrets file: $ROOMMATES_SECRETS, else ~/.config/roommates/secrets.env. It doesn't follow
    $ROOMMATES_CONFIG, which often points into a dotfiles repo."""
    if os.environ.get("ROOMMATES_SECRETS"):
        return expand(os.environ["ROOMMATES_SECRETS"])
    return os.path.join(config_dir(), "secrets.env")


def state_dir(*parts: str) -> str:
    """Leases and other state that must survive a reboot-free day: ~/.local/state/roommates/..."""
    d = os.path.join(xdg_dir("XDG_STATE_HOME", "~/.local/state"), "roommates", *parts)
    os.makedirs(d, exist_ok=True)
    return d


def cache_dir(*parts: str) -> str:
    """Logs and throwaway files: ~/.cache/roommates/..."""
    d = os.path.join(xdg_dir("XDG_CACHE_HOME", "~/.cache"), "roommates", *parts)
    os.makedirs(d, exist_ok=True)
    return d


def data_dir(*parts: str) -> str:
    """Installed helpers and the browser profile: ~/.local/share/roommates/..."""
    d = os.path.join(xdg_dir("XDG_DATA_HOME", "~/.local/share"), "roommates", *parts)
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------------------------------------
# TOML (tomllib when present, else a small parser for the subset the config uses)
# ---------------------------------------------------------------------------------------------


class TomlError(ValueError):
    pass


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


class _MiniToml:
    """Tables, arrays of tables, dotted keys, basic and literal strings, integers, floats,
    booleans, arrays (may span lines) and inline tables. No multi-line strings or dates."""

    def __init__(self, text: str):
        self.s = text
        self.i = 0
        self.line = 1

    def err(self, msg: str) -> TomlError:
        return TomlError(f"line {self.line}: {msg}")

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def skip_ws(self, newlines: bool = False) -> None:
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t\r":
                self.i += 1
            elif c == "\n" and newlines:
                self.i += 1
                self.line += 1
            elif c == "#" and newlines:
                while self.i < len(self.s) and self.s[self.i] != "\n":
                    self.i += 1
            else:
                break

    def end_of_line(self) -> None:
        self.skip_ws()
        if self.peek() == "#":
            while self.i < len(self.s) and self.s[self.i] != "\n":
                self.i += 1
        if self.peek() not in ("", "\n"):
            raise self.err(f"unexpected {self.peek()!r}")

    def key_part(self) -> str:
        self.skip_ws()
        c = self.peek()
        if c == '"':
            return self.basic_string()
        if c == "'":
            return self.literal_string()
        m = _BARE_KEY.match(self.s, self.i)
        if not m:
            raise self.err("expected a key")
        self.i = m.end()
        return m.group(0)

    def key(self) -> list:
        parts = [self.key_part()]
        self.skip_ws()
        while self.peek() == ".":
            self.i += 1
            parts.append(self.key_part())
            self.skip_ws()
        return parts

    def basic_string(self) -> str:
        if self.s.startswith('"""', self.i):
            raise self.err("multi-line strings are not supported; use one line")
        self.i += 1
        out = []
        while True:
            c = self.peek()
            if c in ("", "\n"):
                raise self.err("unterminated string")
            self.i += 1
            if c == '"':
                return "".join(out)
            if c == "\\":
                e = self.peek()
                self.i += 1
                if e in _ESCAPES:
                    out.append(_ESCAPES[e])
                elif e in ("u", "U"):
                    n = 4 if e == "u" else 8
                    out.append(chr(int(self.s[self.i : self.i + n], 16)))
                    self.i += n
                else:
                    raise self.err(f"bad escape \\{e}")
            else:
                out.append(c)

    def literal_string(self) -> str:
        if self.s.startswith("'''", self.i):
            raise self.err("multi-line strings are not supported; use one line")
        end = self.s.find("'", self.i + 1)
        nl = self.s.find("\n", self.i + 1)
        if end < 0 or (0 <= nl < end):
            raise self.err("unterminated string")
        v = self.s[self.i + 1 : end]
        self.i = end + 1
        return v

    def value(self) -> Any:
        self.skip_ws()
        c = self.peek()
        if c == '"':
            return self.basic_string()
        if c == "'":
            return self.literal_string()
        if c == "[":
            return self.array()
        if c == "{":
            return self.inline_table()
        m = re.compile(r"true|false|[+-]?(?:inf|nan)|[0-9A-Za-z_.+-]+").match(self.s, self.i)
        if not m:
            raise self.err("expected a value")
        tok = m.group(0)
        self.i = m.end()
        if tok == "true":
            return True
        if tok == "false":
            return False
        t = tok.replace("_", "")
        try:
            if re.fullmatch(r"[+-]?\d+", t):
                return int(t)
            if re.fullmatch(r"0x[0-9a-fA-F]+", t):
                return int(t, 16)
            return float(t)
        except ValueError:
            raise self.err(f"bad value {tok!r} (strings need quotes)") from None

    def array(self) -> list:
        self.i += 1
        out = []
        while True:
            self.skip_ws(newlines=True)
            if self.peek() == "]":
                self.i += 1
                return out
            out.append(self.value())
            self.skip_ws(newlines=True)
            if self.peek() == ",":
                self.i += 1
            elif self.peek() != "]":
                raise self.err("expected , or ] in array")

    def inline_table(self) -> dict:
        self.i += 1
        out: dict = {}
        self.skip_ws()
        if self.peek() == "}":
            self.i += 1
            return out
        while True:
            k = self.key()
            if self.peek() != "=":
                raise self.err("expected =")
            self.i += 1
            self._set(out, k, self.value())
            self.skip_ws()
            if self.peek() == ",":
                self.i += 1
            elif self.peek() == "}":
                self.i += 1
                return out
            else:
                raise self.err("expected , or } in inline table")

    def _set(self, table: dict, key: list, v: Any) -> None:
        for p in key[:-1]:
            table = table.setdefault(p, {})
            if not isinstance(table, dict):
                raise self.err(f"{p} is not a table")
        if key[-1] in table:
            raise self.err(f"duplicate key {'.'.join(key)}")
        table[key[-1]] = v

    def _descend(self, root: dict, key: list, array: bool) -> dict:
        t = root
        for p in key[:-1]:
            t = t.setdefault(p, {})
            if isinstance(t, list):
                t = t[-1]
        last = key[-1]
        if array:
            lst = t.setdefault(last, [])
            if not isinstance(lst, list):
                raise self.err(f"{last} is not an array of tables")
            lst.append({})
            return lst[-1]
        nt = t.setdefault(last, {})
        if not isinstance(nt, dict):
            raise self.err(f"{last} is not a table")
        return nt

    def parse(self) -> dict:
        root: dict = {}
        cur = root
        while True:
            self.skip_ws(newlines=True)
            c = self.peek()
            if c == "":
                return root
            if c == "[":
                array = self.s.startswith("[[", self.i)
                self.i += 2 if array else 1
                k = self.key()
                close = "]]" if array else "]"
                if not self.s.startswith(close, self.i):
                    raise self.err(f"expected {close}")
                self.i += len(close)
                cur = self._descend(root, k, array)
                self.end_of_line()
                continue
            k = self.key()
            if self.peek() != "=":
                raise self.err("expected =")
            self.i += 1
            self._set(cur, k, self.value())
            self.end_of_line()


def parse_toml_subset(text: str) -> dict:
    """Parse TOML text with the subset parser, whatever the Python version. Use it to check that
    a file will also load on 3.9-3.10, where `parse_toml` has no `tomllib` to fall back on."""
    return _MiniToml(text).parse()


def parse_toml(text: str) -> dict:
    """Parse TOML text: `tomllib` on 3.11+, the subset parser otherwise."""
    try:
        import tomllib  # type: ignore[import-not-found]
    except ImportError:
        return parse_toml_subset(text)
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise TomlError(str(e)) from None


# ---------------------------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------------------------

_config_cache: dict = {}


def load_config(path: str | None = None) -> dict:
    """The user config as a dict ({} when the file is missing). Raises TomlError on bad TOML;
    hooks call this inside run_hook, which fails open."""
    p = path or config_path()
    try:
        mtime = os.stat(p).st_mtime
    except OSError:
        return {}
    hit = _config_cache.get(p)
    if hit and hit[0] == mtime:
        return hit[1]
    with open(p, encoding="utf-8") as fh:
        cfg = parse_toml(fh.read())
    _config_cache[p] = (mtime, cfg)
    return cfg


def project_root(start: str | None = None) -> str | None:
    """The directory holding the nearest `.roommates.toml` at or above `start` (default: the
    current directory), or None. The search stops at the enclosing git checkout's root, so a
    file in a folder above the repo never applies to it."""
    d = os.path.abspath(start or os.getcwd())
    while True:
        if os.path.isfile(os.path.join(d, ".roommates.toml")):
            return d
        parent = os.path.dirname(d)
        if os.path.exists(os.path.join(d, ".git")) or parent == d:
            return None
        d = parent


def git_root(start: str | None = None) -> str | None:
    """The nearest directory at or above `start` holding a `.git` folder or file (a checkout, or
    a linked worktree's own root), or None. Read from the file system, without running git."""
    d = os.path.abspath(start or os.getcwd())
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def load_project_config(start: str | None = None) -> dict:
    """`.roommates.toml` from `project_root(start)`, or {} when there is none."""
    root = project_root(start)
    if root is None:
        return {}
    with open(os.path.join(root, ".roommates.toml"), encoding="utf-8") as fh:
        return parse_toml(fh.read())


def get(cfg: dict, dotted: str, default: Any = None) -> Any:
    """get(cfg, "memory.floor_gb", "auto")"""
    cur: Any = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def load_secrets(path: str | None = None) -> dict:
    """KEY=VALUE lines from secrets.env (quotes stripped, `export ` allowed). Never logged."""
    out: dict = {}
    p = path or secrets_path()
    try:
        with open(p, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out


# ---------------------------------------------------------------------------------------------
# Kill switches
# ---------------------------------------------------------------------------------------------

# Hooks that are off until the user turns them on.
OFF_BY_DEFAULT = {"write-guard"}


def hook_enabled(name: str, cfg: dict | None = None) -> bool:
    """False when $ROOMMATES_DISABLE lists the hook (or says `all`), or config sets
    `[hooks] <name> = false`. Hooks in OFF_BY_DEFAULT need `<name> = true`."""
    off = {x.strip() for x in os.environ.get("ROOMMATES_DISABLE", "").split(",") if x.strip()}
    if "all" in off or name in off:
        return False
    if cfg is None:
        try:
            cfg = load_config()
        except Exception:
            cfg = {}
    v = get(cfg, "hooks", {}).get(name) if isinstance(get(cfg, "hooks"), dict) else None
    if v is None:
        return name not in OFF_BY_DEFAULT
    return bool(v)


# ---------------------------------------------------------------------------------------------
# Platform and memory
# ---------------------------------------------------------------------------------------------


def _in_container(root: str = "/") -> bool:
    if os.path.exists(os.path.join(root, ".dockerenv")) or os.path.exists(os.path.join(root, "run/.containerenv")):
        return True
    try:
        with open(os.path.join(root, "proc/1/cgroup"), encoding="utf-8") as fh:
            return any(w in fh.read() for w in ("docker", "containerd", "podman", "kubepods"))
    except OSError:
        return False


def is_wsl(root: str = "/") -> bool:
    """True inside a WSL distro, where Windows programs (powershell.exe, clip.exe) can run.
    A Linux container on a WSL2 kernel also has "microsoft" in /proc/version, but it can't run
    Windows programs, so a container never counts, and the kernel string alone isn't enough:
    WSL's interop entry (or $WSL_DISTRO_NAME) must be there too. `root` is for tests."""
    if sys.platform != "linux" or _in_container(root):
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    binfmt = os.path.join(root, "proc/sys/fs/binfmt_misc")
    return any(os.path.exists(os.path.join(binfmt, n)) for n in ("WSLInterop", "WSLInterop-late"))


def platform_name() -> str:
    """'linux', 'wsl', 'macos' or 'other'."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "wsl" if is_wsl() else "linux"
    return "other"


def _meminfo() -> dict:
    out = {}
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for line in fh:
            k, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                out[k] = int(parts[0]) * 1024
    return out


CGROUP_ROOT = "/sys/fs/cgroup"


def cgroup_memory(root: str | None = None) -> dict | None:
    """This process's cgroup memory limit, when one is set (a container started with --memory):
    {limit, used} in bytes, plus swap_limit and swap_used when cgroup v2 limits swap. `used`
    leaves out inactive file cache, which the kernel reclaims before it hits the limit. None
    when there's no limit (the usual case on a desktop) or it can't be read."""
    root = root or CGROUP_ROOT

    def read(name: str) -> str | None:
        try:
            with open(os.path.join(root, name), encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return None

    def stat(name: str, key: str) -> int:
        for line in (read(name) or "").splitlines():
            k, _, v = line.partition(" ")
            if k == key and v.strip().isdigit():
                return int(v)
        return 0

    limit = read("memory.max")  # cgroup v2
    if limit is not None:
        used = read("memory.current")
        if not limit.isdigit() or not used or not used.isdigit():
            return None  # "max": no limit
        out = {"limit": int(limit), "used": max(0, int(used) - stat("memory.stat", "inactive_file"))}
        swap_max, swap_cur = read("memory.swap.max"), read("memory.swap.current")
        if swap_max and swap_max.isdigit() and swap_cur and swap_cur.isdigit():
            out["swap_limit"], out["swap_used"] = int(swap_max), int(swap_cur)
        return out
    limit = read("memory/memory.limit_in_bytes")  # cgroup v1: a huge number means no limit
    used = read("memory/memory.usage_in_bytes")
    if limit and limit.isdigit() and int(limit) < 2**60 and used and used.isdigit():
        return {"limit": int(limit), "used": max(0, int(used) - stat("memory/memory.stat", "total_inactive_file"))}
    return None


def _sysctl(name: str) -> int:
    return int(subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, check=True).stdout.strip())


def memory() -> dict:
    """Bytes: total, available (what can be used without swapping), swap_total, swap_free.
    Linux and WSL read /proc/meminfo, capped by the cgroup memory limit when there is one (inside
    a container /proc/meminfo shows the host's RAM; `cgroup_limit` is then set); macOS uses
    sysctl and vm_stat (free + inactive + purgeable + speculative pages count as available)."""
    if sys.platform == "darwin":
        total = _sysctl("hw.memsize")
        page = _sysctl("hw.pagesize")
        vm = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True).stdout
        pages = {}
        for line in vm.splitlines():
            m = re.match(r'"?([^:"]+)"?:\s+(\d+)', line)
            if m:
                pages[m.group(1).strip()] = int(m.group(2))
        avail = sum(pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages purgeable", "Pages speculative")) * page
        swap_total = swap_free = 0
        try:
            sw = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, check=True).stdout
            nums = dict(re.findall(r"(total|free) = ([\d.]+)M", sw))
            swap_total = int(float(nums.get("total", 0)) * 2**20)
            swap_free = int(float(nums.get("free", 0)) * 2**20)
        except (OSError, subprocess.CalledProcessError, ValueError):
            pass
        return {"total": total, "available": min(avail, total), "swap_total": swap_total, "swap_free": swap_free}
    mi = _meminfo()
    mem = {
        "total": mi.get("MemTotal", 0),
        "available": mi.get("MemAvailable", mi.get("MemFree", 0)),
        "swap_total": mi.get("SwapTotal", 0),
        "swap_free": mi.get("SwapFree", 0),
    }
    cg = cgroup_memory()
    if cg and cg["limit"] < mem["total"]:
        mem["cgroup_limit"] = cg["limit"]
        mem["total"] = cg["limit"]
        mem["available"] = min(mem["available"], max(0, cg["limit"] - cg["used"]))
        if "swap_limit" in cg:
            mem["swap_total"] = min(mem["swap_total"], cg["swap_limit"])
            mem["swap_free"] = min(mem["swap_free"], max(0, cg["swap_limit"] - cg["swap_used"]))
    return mem


GB = 1024**3


def gb(n: float) -> str:
    """Bytes as '3.4 GB'."""
    return f"{n / GB:.1f} GB"


def scaled_gb(value: Any, fraction: float, minimum: float, total_bytes: int | None = None) -> float:
    """A threshold in GB: `value` when it is a number, else (`"auto"` or missing) `fraction` of
    total RAM, never under `minimum`."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    total = total_bytes if total_bytes is not None else memory()["total"]
    return max(minimum, round(total / GB * fraction, 1))


# ---------------------------------------------------------------------------------------------
# Processes and session identity
# ---------------------------------------------------------------------------------------------


def proc_start(pid: int) -> str | None:
    """An opaque token for when `pid` started, or None if it isn't running. Comparing it with a
    stored token tells a live process from a new one that reused its pid."""
    if pid <= 0:
        return None
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                stat = fh.read()
            return stat[stat.rindex(")") + 2 :].split()[19]
        except (OSError, ValueError, IndexError):
            return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=False).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out or None


def pid_alive(pid: int, start: str | None = None) -> bool:
    """Is `pid` running and (when `start` is given) still the same process?"""
    now = proc_start(pid)
    return now is not None and (start is None or start == now)


def parent_pid(pid: int) -> int:
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                stat = fh.read()
            return int(stat[stat.rindex(")") + 2 :].split()[1])
        except (OSError, ValueError, IndexError):
            return 0
    try:
        return int(
            subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=False).stdout.strip()
            or 0
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def claude_config_dir() -> str:
    """Claude Code's own config folder: $CLAUDE_CONFIG_DIR, else ~/.claude."""
    v = os.environ.get("CLAUDE_CONFIG_DIR", "")
    return expand(v) if v else os.path.expanduser("~/.claude")


def claude_plugins_dir() -> str:
    """Where Claude Code keeps installed plugins and `installed_plugins.json`:
    `<claude_config_dir()>/plugins`."""
    return os.path.join(claude_config_dir(), "plugins")


def claude_session_entry(pid: int) -> dict | None:
    """Claude Code's registry record for a live session process (`<config>/sessions/<pid>.json`),
    or None. The record's `procStart` must match the process now running under `pid`, so a
    reused pid never passes for a session. Where the start token can't be compared (macOS, where
    Claude Code's format isn't known here), a running pid is accepted."""
    if pid <= 0:
        return None
    try:
        with open(os.path.join(claude_config_dir(), "sessions", f"{int(pid)}.json"), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    now = proc_start(pid)
    if now is None:
        return None
    want = d.get("procStart")
    if sys.platform.startswith("linux") and want is not None and str(want) != now:
        return None
    return d


def claude_sessions(live_only: bool = True) -> list:
    """Every record in Claude Code's session registry (only live ones by default)."""
    out = []
    d = os.path.join(claude_config_dir(), "sessions")
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for f in sorted(names):
        if not (f.endswith(".json") and f[:-5].isdigit()):
            continue
        pid = int(f[:-5])
        if live_only:
            e = claude_session_entry(pid)
        else:
            try:
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    e = json.load(fh)
            except (OSError, ValueError):
                e = None
        if isinstance(e, dict):
            out.append(e)
    return out


# ---------------------------------------------------------------------------------------------
# Session identity across agent harnesses
# ---------------------------------------------------------------------------------------------
#
# "Which session am I, and is it still alive?" Claude Code is the reference; the other harnesses
# map onto the same answers:
#
#   harness      session id in a shell command   in a hook's stdin   owner process
#   claude       $CLAUDE_CODE_SESSION_ID         session_id          `claude`, checked against
#                                                                    <config>/sessions/<pid>.json
#   codex        $CODEX_SESSION_ID               session_id          `codex` (CLI or app-server)
#   grok         $GROK_SESSION_ID                session_id          `grok`
#   antigravity  none known                      conversationId      `agy`, or the app
#
# Codex: read from its source (codex-rs/protocol/src/shell_environment.rs, and
# core/src/hook_runtime.rs, where a hook's session_id is that same root-session id). Grok Build:
# seen running (2.0.9, headless). Antigravity: from its docs only, so its process names are
# unverified. docs/harnesses.md has the details.

# (harness, the environment variable that carries the session id into its shell commands)
SESSION_ENV = (("claude", "CLAUDE_CODE_SESSION_ID"), ("codex", "CODEX_SESSION_ID"), ("grok", "GROK_SESSION_ID"))
HARNESSES = ("claude", "codex", "grok", "antigravity")


def harness() -> str:
    """Which agent harness runs this process: 'claude', 'codex', 'grok', 'antigravity', or ''
    outside any. When exactly one session-id variable is set, it decides. Otherwise (none set,
    or one agent started inside another, which inherits the outer one's variables) the nearest
    ancestor process that looks like a harness decides."""
    named = [h for h, v in SESSION_ENV if os.environ.get(v)]
    if len(named) == 1:
        return named[0]
    for p in _ancestors():
        h = process_harness(p)
        if h and (not named or h in named):
            return h
    return named[0] if named else ""


def session_id() -> str:
    """This session's id inside the agent's shell tool, else '' (a plain terminal, or a harness
    that exports no id, such as Antigravity). With only Claude Code's variable set this is
    exactly $CLAUDE_CODE_SESSION_ID, and nothing else is looked at."""
    found = [(h, os.environ.get(v, "")) for h, v in SESSION_ENV]
    found = [(h, v) for h, v in found if v]
    if len(found) <= 1:
        return found[0][1] if found else ""
    return dict(found).get(harness(), found[0][1])


def event_session_id(event: dict) -> str:
    """The session id in a hook's stdin event: `session_id` (Claude Code, Codex, Grok Build, which
    also sends `sessionId`) or `conversationId` (Antigravity), else ''."""
    for k in ("session_id", "sessionId", "conversationId"):
        v = event.get(k)
        if isinstance(v, str) and v:
            return v
    return ""


def session_pid() -> int:
    """The pid of the agent process that owns this shell or hook, else 0.

    Claude Code, and a shell with no harness found: $CLAUDE_PID when set and running, else the
    nearest ancestor with a live entry in Claude Code's session registry, else the nearest
    ancestor whose command line looks like Claude Code. Another harness: its nearest ancestor
    process, since no other harness keeps a registry known here."""
    h = harness()
    if h not in ("", "claude"):
        for p in _ancestors():
            if process_harness(p) == h:
                return p
        return 0
    v = os.environ.get("CLAUDE_PID", "")
    if v.isdigit() and pid_alive(int(v)):
        return int(v)
    chain = _ancestors()
    for p in chain:
        if claude_session_entry(p):
            return p
    for p in chain:
        if process_harness(p) == "claude":
            return p
    return 0


def session_alive(pid: int, start: str | None = None) -> bool:
    """Is the session whose agent process is `pid` still running? `start` is the proc_start()
    token taken when the session was recorded; with it, a reused pid never passes. Without it,
    a pid with a Claude Code registry record must still match that record.

    Codex's app-server and the Antigravity app hold many conversations in one process, so for
    them this says whether the app is up, not whether one conversation is still open."""
    if pid <= 0 or not pid_alive(pid, start):
        return False
    if start is None and os.path.exists(os.path.join(claude_config_dir(), "sessions", f"{int(pid)}.json")):
        return claude_session_entry(pid) is not None
    return True


def current_session() -> dict:
    """Everything above for this process, for `roommates doctor` and bug reports:
    {'harness', 'id', 'key', 'pid', 'start'}."""
    pid = session_pid()
    return {
        "harness": harness(),
        "id": session_id(),
        "key": session_key(),
        "pid": pid,
        "start": proc_start(pid) if pid else None,
    }


def _ancestors(limit: int = 16) -> list:
    """This process's ancestors, nearest first, without init."""
    chain = []
    pid = os.getppid()
    for _ in range(limit):
        if pid <= 1:
            break
        chain.append(pid)
        pid = parent_pid(pid)
    return chain


def _cmdline(pid: int) -> list:
    try:
        if sys.platform.startswith("linux"):
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                return [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        out = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=False)
        return out.stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return []


def process_harness(pid: int) -> str:
    """Which harness `pid` looks like from its command line, or ''. Claude Code's test is the one
    roommates has always used; the others match the executable (or, for a Node launcher, its
    script): `codex` and its `codex-<target>` binary, `grok`, and `agy` or anything under an
    `antigravity` folder."""
    args = _cmdline(pid)
    if not args:
        return ""
    cmd = " ".join(args)
    exe = os.path.basename(args[0])
    if exe == "claude" or "/claude-code/" in cmd or "@anthropic-ai/claude-code" in cmd:
        return "claude"
    launcher = " ".join(args[:2])
    if exe == "codex" or exe.startswith("codex-") or "/@openai/codex/" in launcher:
        return "codex"
    if exe == "grok":
        return "grok"
    if exe == "agy" or "antigravity" in args[0].lower():
        return "antigravity"
    return ""


# A time-ordered UUID (v7) starts with its creation time in milliseconds.
_UUID7 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.IGNORECASE)


def session_key(sid: str | None = None) -> str:
    """Short, filename-safe key for a session: the first 8 characters of its id, or 'manual'
    outside a session. Codex's ids are time-ordered UUIDs whose first 8 characters change only
    every 65 seconds, so two sessions started a minute apart would share them; those ids key on
    their last 8 characters (random) instead."""
    s = sid if sid is not None else session_id()
    if _UUID7.fullmatch(s):
        return s[-8:].lower()
    s = re.sub(r"[^A-Za-z0-9_-]", "", s)[:8]
    return s or "manual"


# ---------------------------------------------------------------------------------------------
# Agent sandboxes that hide other sessions' processes
# ---------------------------------------------------------------------------------------------
#
# Codex runs each command of a sandboxed session in a fresh PID namespace (bubblewrap on Linux,
# with Codex's own `codex-linux-sandbox` helper as PID 1), so only that command's few processes
# are visible: every other session's pid looks dead, and a sweep would remove live leases and
# dev-server entries. The state folders are read-only there and localhost is blocked as well.
#
# A PID namespace other than the kernel's first one is not enough to tell: every WSL2 distro runs
# in its own (Docker's --pid=host shows the same one), and so does every container, and in both
# the agent and its peers share it. What gives the sandbox away is its PID 1. On macOS Codex uses
# Seatbelt instead and sets CODEX_SANDBOX=seatbelt in the commands it runs (not run here).

INITIAL_PID_NS = 0xEFFFFFFC  # 4026531836, PROC_PID_INIT_INO in the kernel's proc_ns.h
# PID 1 of such a sandbox -> its name. Plain bubblewrap is there because it hides the host's
# processes just the same (a Codex that runs the system bwrap, or another agent's sandbox).
SANDBOX_INITS = {"codex-linux-sandbox": "Codex's sandbox", "bwrap": "a bubblewrap sandbox"}
_sandbox: list = []  # cached answer


def sandbox(proc: str = "/proc") -> str:
    """The name of the agent sandbox this process runs in, when it hides the other sessions'
    processes ("Codex's sandbox"), else ''. `proc` is for tests."""
    if proc == "/proc" and _sandbox:
        return _sandbox[0]
    found = ""
    if os.environ.get("CODEX_SANDBOX"):
        found = SANDBOX_INITS["codex-linux-sandbox"]
    elif sys.platform.startswith("linux"):
        try:
            ns = os.stat(os.path.join(proc, "self", "ns", "pid")).st_ino
        except OSError:
            ns = INITIAL_PID_NS
        if ns != INITIAL_PID_NS:
            try:
                with open(os.path.join(proc, "1", "cmdline"), "rb") as fh:
                    init = fh.read().split(b"\0")[0].decode("utf-8", "replace")
            except OSError:
                init = ""
            found = SANDBOX_INITS.get(os.path.basename(init), "")
    if proc == "/proc":
        _sandbox.append(found)
    return found


SANDBOX_HELP = (
    "can't run inside {box}: it hides the other sessions' processes (so their servers, databases and "
    "browser windows would look abandoned), keeps roommates' state folders read-only and blocks localhost. "
    "Run this exact command outside the sandbox: request escalated permissions for it (the user approves), "
    "or ask the user to run it in their own terminal. Don't work around this."
)


def exit_if_sandboxed() -> None:
    """For CLIs that read or change other sessions' leases: exit 1 with SANDBOX_HELP inside an
    agent sandbox, where they can't tell a live session from a dead one."""
    box = sandbox()
    if box:
        die(SANDBOX_HELP.format(box=box))


# ---------------------------------------------------------------------------------------------
# Leases
# ---------------------------------------------------------------------------------------------


class Leases:
    """Per-session claims on a shared resource, one JSON file per key under
    ~/.local/state/roommates/<kind>/. A lease is live while its owner process (pid plus start
    token) runs. Take `with leases.locked():` around read-modify-write sequences.

        leases = Leases("browser")
        with leases.locked():
            for dead in leases.sweep():
                close_window(dead)
            leases.write(rc.session_key(), {"target": target_id})
    """

    def __init__(self, kind: str, root: str | None = None):
        self.dir = os.path.join(root, kind) if root else state_dir(kind)
        os.makedirs(self.dir, exist_ok=True)

    def path(self, key: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", key) or key.startswith("."):
            raise ValueError(f"bad lease key {key!r}")
        return os.path.join(self.dir, key + ".json")

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        import fcntl

        with open(os.path.join(self.dir, ".lock"), "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def read(self, key: str) -> dict | None:
        try:
            with open(self.path(key), encoding="utf-8") as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def write(self, key: str, data: dict, pid: int | None = None, session: str | None = None) -> dict:
        """Create or update a lease. Owner fields are filled from this session unless given;
        `created` is kept from an existing lease."""
        old = self.read(key) or {}
        owner = pid if pid is not None else (old.get("pid") or session_pid())
        d = dict(old)
        d.update(data)
        d["key"] = key
        d["session"] = session if session is not None else (old.get("session") or session_id())
        d["pid"] = owner
        d["pid_start"] = proc_start(owner) if owner else None
        d.setdefault("created", time.time())
        d["updated"] = time.time()
        atomic_write(self.path(key), json.dumps(d, indent=1, sort_keys=True))
        return d

    def remove(self, key: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.path(key))

    def all(self) -> list:
        out = []
        for f in sorted(os.listdir(self.dir)):
            if f.endswith(".json") and not f.startswith("."):
                d = self.read(f[:-5])
                if d is not None:
                    out.append(d)
        return out

    @staticmethod
    def is_live(d: dict) -> bool:
        """pid 0 means 'no owner process' (made outside Claude Code): live until released."""
        pid = int(d.get("pid") or 0)
        return pid == 0 or pid_alive(pid, d.get("pid_start"))

    def live(self) -> list:
        return [d for d in self.all() if self.is_live(d)]

    def sweep(self, on_dead: Callable[[dict], None] | None = None) -> list:
        """Remove leases whose owner is gone; call `on_dead(lease)` first for cleanup (its
        exceptions are swallowed so one bad lease can't block the rest). Returns the dead ones.
        Inside an agent sandbox (see sandbox()) no owner can be judged, so nothing is removed."""
        if sandbox():
            return []
        dead = [d for d in self.all() if not self.is_live(d)]
        for d in dead:
            if on_dead:
                with contextlib.suppress(Exception):
                    on_dead(d)
            self.remove(d["key"])
        return dead


def atomic_write(path: str, text: str, mode: int | None = None) -> None:
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------------------------------------
# Notifications and logs
# ---------------------------------------------------------------------------------------------


# The toast script never contains the text it shows: title and body travel in environment
# variables, so quotes (PowerShell also ends strings on curly quotes), `$(...)`, backticks and
# newlines arrive as data. WSLENV lists them because WSL passes only listed variables to Windows.
_TOAST_PS = (
    "$M = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime];"
    "$t = $M::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
    "$x = $t.GetElementsByTagName('text'); $x.Item(0).AppendChild($t.CreateTextNode($env:RM_TITLE)) > $null;"
    "$x.Item(1).AppendChild($t.CreateTextNode($env:RM_BODY)) > $null;"
    "$n = [Windows.UI.Notifications.ToastNotification]::new($t);"
    "$M::CreateToastNotifier('roommates').Show($n)"
)


def wsl_toast_command(title: str, body: str) -> tuple[list[str], dict[str, str]]:
    """The argv and environment that show a Windows toast from WSL. The text is only in the env."""
    env = dict(os.environ, RM_TITLE=title, RM_BODY=body)
    extra = [v for v in ("RM_TITLE/u", "RM_BODY/u") if v not in env.get("WSLENV", "").split(":")]
    env["WSLENV"] = ":".join([w for w in env.get("WSLENV", "").split(":") if w] + extra)
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TOAST_PS], env


def notify(title: str, body: str, cfg: dict | None = None) -> str:
    """Show a desktop notification. Returns the method used ('notify-send', 'osascript',
    'wsl-toast') or 'none'. Never raises. `[general] notify` picks the method or turns it off."""
    try:
        if cfg is None:
            cfg = load_config()
    except Exception:
        cfg = {}
    method = str(get(cfg, "general.notify", "auto"))
    if method == "none":
        return "none"
    if method == "auto":
        p = platform_name()
        if p == "macos":
            method = "osascript"
        elif p == "wsl" and shutil.which("powershell.exe"):
            method = "wsl-toast"
        elif shutil.which("notify-send"):
            method = "notify-send"
        else:
            return "none"
    title, body = title[:120], body[:400]
    try:
        if method == "notify-send":
            subprocess.run(["notify-send", "-a", "roommates", title, body], timeout=10, check=False, capture_output=True)
        elif method == "osascript":
            script = f"display notification {json.dumps(body)} with title {json.dumps(title)}"
            subprocess.run(["osascript", "-e", script], timeout=10, check=False, capture_output=True)
        elif method == "wsl-toast":
            argv, env = wsl_toast_command(title, body)
            subprocess.run(argv, env=env, timeout=20, check=False, capture_output=True)
        else:
            return "none"
    except (OSError, subprocess.TimeoutExpired):
        return "none"
    return method


def log(name: str, msg: str, max_bytes: int = 1_000_000) -> None:
    """Append a timestamped line to ~/.cache/roommates/<name>.log, keeping one rotated copy."""
    try:
        path = os.path.join(cache_dir(), name + ".log")
        with contextlib.suppress(OSError):
            if os.path.getsize(path) > max_bytes:
                os.replace(path, path + ".1")
        stamp = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {msg}\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------
# Hook I/O
# ---------------------------------------------------------------------------------------------


# Other harnesses' names for the shell tool, as their hook events report it. Grok Build runs a
# `Bash` matcher on its `run_terminal_command` tool but sends the real name, with the command in
# `tool_input.command` as Claude Code does. (Antigravity's `run_command` keeps its command
# elsewhere, so it needs more than a new name.)
SHELL_TOOL_ALIASES = {"run_terminal_command": "Bash"}


def event_harness(event: dict) -> str:
    """Which harness sent this hook event, from its shape alone. (Not from the environment: a
    harness started from another one's shell inherits that one's session variables.) Codex
    always sends `turn_id`, which Claude Code doesn't; Grok Build adds camelCase copies
    (`sessionId`); Antigravity sends `conversationId`. Anything else counts as Claude Code."""
    if "conversationId" in event or "toolCall" in event:
        return "antigravity"
    if "sessionId" in event or "toolName" in event:
        return "grok"
    if "turn_id" in event:
        return "codex"
    return "claude"


# Which harness sent the event read_event() last read: emit() writes what that harness accepts.
_event_harness = "claude"


def read_event(stream: Any = None) -> dict:
    """The hook's JSON event from stdin ({} when empty or not JSON), with another harness's
    shell tool renamed to `Bash` so every hook's `tool_name` check covers it. Also notes which
    harness sent it, for emit()."""
    global _event_harness
    try:
        d = json.loads((stream or sys.stdin).read() or "{}")
    except ValueError:
        return {}
    if not isinstance(d, dict):
        return {}
    _event_harness = event_harness(d)
    alias = SHELL_TOOL_ALIASES.get(d.get("tool_name"))
    if alias:
        d["tool_name"] = alias
    return d


# Added to an `ask` turned into a block under Codex. Keep in step with write_guard.py's copy.
CODEX_ASK = (
    "Codex can't ask the user from a hook, so roommates blocked this command instead. Don't retry it or "
    "work around it: show the user the exact command and why it needs their approval. If they agree, they "
    "can run it themselves by typing `!` and the command in Codex (hooks don't check those)."
)


def for_harness(out: dict, harness_name: str) -> dict:
    """A hook output in Claude Code's shape, changed into what `harness_name` accepts. Claude
    Code and Grok Build take it as it is. Codex rejects two PreToolUse forms, and a rejected
    output lets the original command run, so under Codex:
      - `ask` becomes `deny`, with CODEX_ASK added: a Codex hook has no way to ask the user, and
        blocking is the only answer that never runs the command unseen.
      - a rewrite (`updatedInput` with no decision) gets `permissionDecision: allow`, the only
        form Codex applies. There that allow only swaps the command in; the new command still
        goes through Codex's own sandbox and approval check (codex-rs/core/src/tools/registry.rs).
        In Claude Code the same allow would approve the command outright, so it stays Codex-only."""
    spec = out.get("hookSpecificOutput")
    if harness_name != "codex" or not isinstance(spec, dict) or spec.get("hookEventName") != "PreToolUse":
        return out
    decision = spec.get("permissionDecision")
    if decision == "ask":
        reason = str(spec.get("permissionDecisionReason") or "").strip()
        spec = {**spec, "permissionDecision": "deny", "permissionDecisionReason": f"{reason}\n{CODEX_ASK}".strip()}
    elif decision is None and "updatedInput" in spec:
        spec = {**spec, "permissionDecision": "allow"}
    else:
        return out
    return {**out, "hookSpecificOutput": spec}


def emit(obj: dict) -> None:
    """Write a hook's output, in the form the harness that sent the event accepts."""
    sys.stdout.write(json.dumps(for_harness(obj, _event_harness)) + "\n")
    sys.stdout.flush()


def deny(reason: str, event: str = "PreToolUse") -> None:
    """Block the tool call. The reason goes to Claude, so say what to do instead."""
    emit({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny", "permissionDecisionReason": reason}})


def ask(reason: str, event: str = "PreToolUse") -> None:
    """Put the call in front of the human. Only the write guard uses this: an ask stalls an
    unattended session. Under Codex it blocks instead (see for_harness())."""
    emit({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "ask", "permissionDecisionReason": reason}})


def rewrite(tool_input: dict, new_fields: dict, reason: str, context: str | None = None, decision: str | None = None) -> None:
    """Run the call with changed input. `updatedInput` replaces the whole input object, so the
    unchanged fields are copied over. `context` is told to Claude.

    With no `decision`, the edited command still goes through the user's own permission rules.
    `decision="allow"` would approve it outright, which a guard that only edits a flag must not do.
    (Under Codex, emit() adds the allow Codex needs, which there doesn't approve anything.)"""
    updated = dict(tool_input)
    updated.update(new_fields)
    out: dict = {"hookEventName": "PreToolUse", "updatedInput": updated}
    if decision:
        out["permissionDecision"] = decision
        out["permissionDecisionReason"] = reason
    if context:
        out["additionalContext"] = context
    emit({"hookSpecificOutput": out})


def add_context(text: str, event: str = "UserPromptSubmit") -> None:
    """Add a note to Claude's context (UserPromptSubmit, SessionStart, PreToolUse)."""
    emit({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def run_hook(name: str, fn: Callable[[dict, dict], None]) -> None:
    """Run a hook so that it fails open: kill switch first, then `fn(event, cfg)`. Any
    exception, including a bad config file, is logged to ~/.cache/roommates/hooks.log and the
    hook exits 0 with no output, so Claude Code carries on as if it weren't installed."""
    try:
        cfg = load_config()
    except Exception as e:  # a broken config must not break sessions
        log("hooks", f"{name}: config error, hook skipped: {e}")
        sys.exit(0)
    if not hook_enabled(name, cfg):
        sys.exit(0)
    try:
        fn(read_event(), cfg)
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 - fail open on anything
        log("hooks", f"{name}: {type(e).__name__}: {e}")
    sys.exit(0)


# ---------------------------------------------------------------------------------------------
# Small CLI helpers
# ---------------------------------------------------------------------------------------------


def die(msg: str, code: int = 1) -> None:
    sys.stderr.write(f"{os.path.basename(sys.argv[0])}: {msg}\n")
    sys.exit(code)


def which(name: str) -> str | None:
    return shutil.which(name)


def describe_platform() -> str:
    return f"{platform_name()} ({platform.system()} {platform.release()}, Python {platform.python_version()})"
