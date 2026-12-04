#!/usr/bin/env python3
"""roommates-browser checks, one line each: `ok|warn|fail <check>: <detail>`. Exit 1 on any fail.

Run it on its own (`python3 doctor.py`) or through `roommates doctor`. Talks to localhost only.
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [os.path.join(HERE, "lib"), os.path.join(HERE, "browser"), os.path.join(HERE, "bin")]
import browserlib as bl  # noqa: E402
import roommates_common as rc  # noqa: E402

FILES = [
    "browser/overlay.js",
    "browser/init-page.js",
    "browser/cdp.mjs",
    "bin/browser-lock",
    "bin/browser-up",
    "bin/browser-mcp",
    ".mcp.json",
]


def checks() -> list:
    out = []

    def add(level: str, name: str, detail: str) -> None:
        out.append((level, name, detail))

    v = sys.version_info
    add("ok" if v >= (3, 9) else "fail", "python", f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 9) else " (3.9+ needed)"))

    try:
        cfg = rc.load_config()
        s = bl.settings(cfg)
        extra = bl.unknown_keys(cfg)
        add("warn" if extra else "ok", "config", f"[browser] unknown keys: {', '.join(extra)}" if extra else "[browser] valid")
    except (bl.ConfigError, rc.TomlError, OSError) as e:
        add("fail", "config", str(e))
        s = bl.settings({})

    node, seen = bl.find_node(s)
    if node:
        add("ok", "node", f"{'.'.join(map(str, bl.node_version(node) or ()))} at {node}")
    else:
        found = f"found {'.'.join(map(str, seen))}" if seen else "none found"
        add("fail", "node", f"Node {bl.NODE_MIN_MAJOR}+ needed ({found}); install it or set [browser] node")

    missing = [f for f in FILES if not os.path.exists(os.path.join(HERE, f))]
    if missing:
        add("fail", "files", "missing " + ", ".join(missing))
    else:
        add("ok", "files", "overlay, init page, CDP helper and CLIs present")

    import importlib.machinery  # browser-up has no .py suffix: load it by path
    import importlib.util

    chrome = None
    try:
        loader = importlib.machinery.SourceFileLoader("browser_up", os.path.join(HERE, "bin", "browser-up"))
        spec = importlib.util.spec_from_loader("browser_up", loader)
        up = importlib.util.module_from_spec(spec)
        loader.exec_module(up)
        plat = bl.platform_name()
        chrome = up.find_chrome(s, plat)
        if chrome:
            add("ok", "chrome", chrome)
        else:
            add("warn", "chrome", up.not_found_message())
        if up.display_problem(s, plat, headless=False):
            add("warn", "display", "no display: use browser-up --headless (DISPLAY and WAYLAND_DISPLAY are unset)")
    except Exception as e:  # noqa: BLE001 - a doctor check must not crash the doctor
        add("warn", "chrome", f"couldn't check: {e}")

    ver = bl.cdp_version(s, timeout=1)
    if ver:
        add("ok", "cdp", f"{ver.get('Browser', 'Chrome')} answers on {bl.cdp_url(s)}")
    else:
        # Not running is the normal state between uses: the browser skill runs browser-up when a
        # session needs it. It is only worth a warning when there is no Chrome to start.
        state = "ok" if chrome else "warn"
        add(state, "cdp", f"nothing answers on {bl.cdp_url(s)} yet; browser-up starts Chrome when a session needs it")

    installed = bl.mcp_installed_version(s)
    if installed == bl.MCP_VERSION:
        add("ok", "playwright-mcp", f"@playwright/mcp {installed} in {bl.mcp_dir(s)}")
    elif installed:
        add("warn", "playwright-mcp", f"@playwright/mcp {installed} installed, pinned {bl.MCP_VERSION}: run browser-mcp --install")
    else:
        add("warn", "playwright-mcp", f"not installed: run browser-mcp --install (pinned {bl.MCP_VERSION})")

    port = s["mcp_port"]
    if bl.port_answers("localhost", port):
        add("ok", "mcp-server", f"answering on http://localhost:{port}/mcp")
    else:
        hint = "start the roommates-browser-mcp service or run browser-mcp"
        add("warn", "mcp-server", f"nothing answers on http://localhost:{port}/mcp; {hint}")

    env_port = os.environ.get("ROOMMATES_BROWSER_MCP_PORT", "18510")
    if str(port) != env_port:
        add("warn", "mcp-port", f"config mcp_port = {port} but sessions connect to {env_port} (export ROOMMATES_BROWSER_MCP_PORT={port})")
    return out


def main() -> int:
    results = checks()
    for level, name, detail in results:
        print(f"{level} {name}: {detail}")
    return 1 if any(level == "fail" for level, _, _ in results) else 0


if __name__ == "__main__":
    sys.exit(main())
