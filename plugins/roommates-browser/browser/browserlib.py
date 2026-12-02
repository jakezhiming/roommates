"""Helpers shared by the roommates-browser CLIs (browser-up, browser-mcp, browser-lock) and doctor.

Kept in the plugin rather than in common/ because only this plugin needs them. Import it after
the shared library:

    here = os.path.dirname(os.path.realpath(__file__))
    sys.path[:0] = [os.path.join(here, "..", "lib"), os.path.join(here, "..", "browser")]
    import roommates_common as rc
    import browserlib as bl
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

import roommates_common as rc

# The @playwright/mcp version this plugin is tested with. browser-mcp installs exactly this.
MCP_VERSION = "0.0.86"
# cdp.mjs needs the global WebSocket (Node 22+); @playwright/mcp itself needs Node 20+.
NODE_MIN_MAJOR = 22

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
BROWSER_DIR = os.path.join(PLUGIN_ROOT, "browser")
BIN_DIR = os.path.join(PLUGIN_ROOT, "bin")

DEFAULTS = {
    "cdp_port": 9222,
    "cdp_host": "127.0.0.1",  # Chrome binds its debugging port to IPv4 loopback only
    "mcp_port": 18510,
    "chrome": "",
    "profile_dir": "",
    "wsl_use_linux_chrome": False,
    "node": "",
    "mcp_dir": "",
    "action_cursor": True,
    "action_timeout_ms": 8000,
    "navigation_timeout_ms": 30000,
    "chrome_args": [],
    "mcp_args": [],
}

# Keep covered, minimised or background windows rendering. Without them Chrome marks a covered
# window's page `hidden`: rAF stops, smooth scrolls stall and CDP key presses get dropped.
RENDER_FLAGS = [
    "--disable-features=CalculateNativeWinOcclusion",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling",
]
QUIET_FLAGS = ["--no-first-run", "--no-default-browser-check"]


class ConfigError(ValueError):
    pass


def settings(cfg: dict | None = None) -> dict:
    """The [browser] section with defaults filled in and types checked (ConfigError if wrong)."""
    if cfg is None:
        cfg = rc.load_config()
    sec = rc.get(cfg, "browser", {})
    if not isinstance(sec, dict):
        raise ConfigError("[browser] must be a table")
    out = dict(DEFAULTS)
    for k, v in sec.items():
        if k not in DEFAULTS:
            continue  # unknown keys are ignored (doctor warns)
        want = type(DEFAULTS[k])
        if want is int and (isinstance(v, bool) or not isinstance(v, int)):
            raise ConfigError(f"[browser] {k} must be a whole number, not {v!r}")
        if want is bool and not isinstance(v, bool):
            raise ConfigError(f"[browser] {k} must be true or false, not {v!r}")
        if want is str and not isinstance(v, str):
            raise ConfigError(f"[browser] {k} must be a string, not {v!r}")
        if want is list and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            raise ConfigError(f"[browser] {k} must be a list of strings")
        out[k] = v
    for k in ("cdp_port", "mcp_port"):
        if not 1 <= out[k] <= 65535:
            raise ConfigError(f"[browser] {k} must be a TCP port (1-65535), not {out[k]}")
    return out


def unknown_keys(cfg: dict) -> list:
    sec = rc.get(cfg, "browser", {})
    return sorted(k for k in sec if k not in DEFAULTS) if isinstance(sec, dict) else []


def cdp_url(s: dict) -> str:
    host = s["cdp_host"]
    return f"http://{'[' + host + ']' if ':' in host else host}:{s['cdp_port']}"


def http_json(url: str, timeout: float = 2.0) -> dict | None:
    """GET a JSON document, or None if nothing answers."""
    # Never through a proxy: the CDP port is local, and macOS and $HTTP_PROXY settings would apply.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8") or "null")
            return d if isinstance(d, dict) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def cdp_version(s: dict, timeout: float = 2.0) -> dict | None:
    """Chrome's /json/version (with `browser_id` added), or None when the CDP port is silent."""
    d = http_json(cdp_url(s) + "/json/version", timeout)
    if d is None:
        return None
    ws = str(d.get("webSocketDebuggerUrl", ""))
    d["browser_id"] = ws.rstrip("/").rsplit("/", 1)[-1] if ws else ""
    return d


LOOPBACK = ("localhost", "127.0.0.1", "::1")


def port_answers(host: str, port: int, timeout: float = 1.0) -> bool:
    """Does something accept connections on host:port? For a loopback name, try both 127.0.0.1
    and ::1: `localhost` resolves to either first depending on the machine, and a server bound
    to `localhost` listens on only one of them."""
    import socket

    for h in ("127.0.0.1", "::1") if host in LOOPBACK else (host,):
        try:
            with socket.create_connection((h, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------------------------


def node_version(node: str) -> tuple | None:
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10, check=False).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.match(r"v(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(x) for x in m.groups()) if m else None


def find_node(s: dict) -> tuple:
    """(path, version) of a Node new enough for this plugin, or (None, best_version_seen).

    Order: [browser] node, `node` on PATH, then the newest nvm install (services started by
    systemd or launchd don't load nvm, so PATH alone often has no node there)."""
    candidates = []
    if s.get("node"):
        candidates.append(rc.expand(s["node"]))
    on_path = rc.which("node")
    if on_path:
        candidates.append(on_path)
    nvm = os.environ.get("NVM_DIR") or os.path.expanduser("~/.nvm")

    def key(p: str) -> tuple:
        m = re.search(r"/v(\d+)\.(\d+)\.(\d+)/", p)
        return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)

    candidates += sorted(glob.glob(os.path.join(nvm, "versions", "node", "v*", "bin", "node")), key=key, reverse=True)
    best = None
    for c in candidates:
        v = node_version(c)
        if v is None:
            continue
        if v[0] >= NODE_MIN_MAJOR:
            return c, v
        best = best or v
    return None, best


def node_or_die(s: dict) -> str:
    node, seen = find_node(s)
    if node:
        return node
    if seen:
        rc.die(f"Node {NODE_MIN_MAJOR}+ is needed, found {'.'.join(map(str, seen))}; install a newer Node or set [browser] node")
    rc.die(f"Node {NODE_MIN_MAJOR}+ is needed and none was found; install it or set [browser] node")
    return ""  # unreachable


# ---------------------------------------------------------------------------------------------
# The @playwright/mcp install
# ---------------------------------------------------------------------------------------------


def mcp_dir(s: dict) -> str:
    return rc.expand(s["mcp_dir"]) if s.get("mcp_dir") else rc.data_dir("playwright-mcp")


def mcp_cli(s: dict) -> str:
    return os.path.join(mcp_dir(s), "node_modules", "@playwright", "mcp", "cli.js")


def mcp_installed_version(s: dict) -> str | None:
    try:
        with open(os.path.join(mcp_dir(s), "node_modules", "@playwright", "mcp", "package.json"), encoding="utf-8") as fh:
            return str(json.load(fh).get("version") or "") or None
    except (OSError, ValueError):
        return None


def platform_name() -> str:
    """rc.platform_name(), overridable for tests with $ROOMMATES_PLATFORM."""
    return os.environ.get("ROOMMATES_PLATFORM") or rc.platform_name()


def python_exe() -> str:
    return sys.executable or "python3"
