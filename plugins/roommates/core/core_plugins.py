"""Find the installed roommates plugins, and resolve a plugin's current install path.

Claude Code copies each plugin into a versioned cache folder
(`~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/`) and records the live one in
`~/.claude/plugins/installed_plugins.json`. The folder changes on every update, so anything
outside a session (a shim, a service) must look it up at run time. `RESOLVER` does that lookup;
the same source runs inside every shim and in-process here, so both always agree.

Codex CLI installs from the same marketplace into `$CODEX_HOME/plugins/cache/<marketplace>/
<plugin>/<version>/` (CODEX_HOME defaults to ~/.codex) and removes that folder on `codex plugin
remove`, so the folder itself is the record. A plugin Claude Code has is used from there; one
only Codex has, from Codex's cache.
"""

from __future__ import annotations

import glob
import json
import os
import re

import roommates_common as rc

MARKETPLACE = "roommates"
CORE = "roommates"
# config init stitches the examples in this order; other roommates* plugins follow, by name.
ORDER = [
    "roommates",
    "roommates-browser",
    "roommates-guards",
    "roommates-memory",
    "roommates-dev",
    "roommates-sessions",
    "roommates-prompt-lint",
]
SELF = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))  # this plugin's folder

# Runs as `python3 -c RESOLVER_MAIN plugin marketplace pinned` inside each shim, so it must stay
# free of single quotes (the shim wraps it in them) and run on Python 3.9 with the stdlib only.
RESOLVER = r"""
import glob, json, os, re, sys


def _vkey(path):
    v = os.path.basename(path.rstrip("/"))
    semver = re.match(r"v?\d+(\.\d+)*", v) is not None
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0
    return (semver, [int(n) for n in re.findall(r"\d+", v)] if semver else [], mtime)


def plugins_root():
    return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "plugins")


def codex_plugins_root():
    return os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), "plugins")


def codex_install(plugin, market="roommates"):
    # The newest version of the plugin in the Codex plugin cache, or None.
    dirs = glob.glob(os.path.join(codex_plugins_root(), "cache", market, plugin, "*", ".claude-plugin", "plugin.json"))
    dirs = [os.path.dirname(os.path.dirname(f)) for f in dirs]
    return max(dirs, key=_vkey).rstrip("/") if dirs else None


def resolve(plugin, market="roommates", pinned=""):
    # Returns (path, None) or (None, why). A pinned path (a checkout) wins; otherwise the
    # install Claude Code recorded, else the newest version folder in its cache, else the Codex one.
    if pinned:
        if os.path.isfile(os.path.join(pinned, ".claude-plugin", "plugin.json")):
            return pinned, None
        return None, plugin + " was linked from " + pinned + ", which is gone; run roommates link again"
    root = plugins_root()
    key = plugin + "@" + market
    try:
        with open(os.path.join(root, "installed_plugins.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = None
    table = data.get("plugins") if isinstance(data, dict) else None
    if isinstance(table, dict):
        entries = table.get(key)
        if isinstance(entries, dict):
            entries = [entries]
        if not entries:
            codex = codex_install(plugin, market)
            if codex:
                return codex, None
            return None, (
                plugin + " is not installed (" + key + " is not in installed_plugins.json, nor in Codex). Install it with: "
                "claude plugin install " + key + ", or remove the shims with: roommates link --remove"
            )
        live = [e for e in entries if isinstance(e, dict) and os.path.isdir(str(e.get("installPath") or ""))]
        live.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
        if live:
            return live[0]["installPath"].rstrip("/"), None
    dirs = [d for d in glob.glob(os.path.join(root, "cache", market, plugin, "*")) if os.path.isdir(d)]
    if dirs:
        return max(dirs, key=_vkey).rstrip("/"), None
    codex = codex_install(plugin, market)
    if codex:
        return codex, None
    return None, (
        plugin + " is not installed (nothing in " + os.path.join(root, "cache", market, plugin) + " or "
        + os.path.join(codex_plugins_root(), "cache", market, plugin) + ")"
    )
"""

RESOLVER_MAIN = (
    RESOLVER
    + """
p, why = resolve(*sys.argv[1:4])
if why:
    sys.stderr.write("roommates shim: " + why + "\\n")
    sys.exit(127)
print(p)
"""
)

_ns: dict = {}
exec(compile(RESOLVER, "<roommates resolver>", "exec"), _ns)
resolve = _ns["resolve"]
plugins_root = _ns["plugins_root"]
codex_plugins_root = _ns["codex_plugins_root"]
version_key = _ns["_vkey"]


class Plugin:
    """One roommates plugin folder. `source`: installed | cache | codex | dir | checkout | self."""

    def __init__(self, name: str, path: str, version: str = "", source: str = "installed", market: str = MARKETPLACE):
        self.name = name
        self.path = os.path.abspath(path)
        self.version = version or manifest(path).get("version", "") or os.path.basename(self.path)
        self.source = source
        self.market = market

    @property
    def pinned(self) -> bool:
        """Linked from a fixed folder (a checkout or --plugin-dir), not from Claude Code's cache."""
        return self.source in ("dir", "checkout") or (self.source == "self" and is_checkout())

    def clis(self) -> list:
        d = os.path.join(self.path, "bin")
        try:
            names = sorted(os.listdir(d))
        except OSError:
            return []
        return [n for n in names if not n.startswith(".") and os.path.isfile(os.path.join(d, n)) and os.access(os.path.join(d, n), os.X_OK)]

    def example(self) -> str | None:
        try:
            with open(os.path.join(self.path, "config.example.toml"), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return None

    def service_files(self) -> list:
        return sorted(glob.glob(os.path.join(self.path, "services", "*.json")))

    def as_dict(self) -> dict:
        return {"name": self.name, "path": self.path, "version": self.version, "source": self.source}

    def __repr__(self) -> str:
        return f"Plugin({self.name!r}, {self.path!r}, {self.source!r})"


def manifest(path: str) -> dict:
    try:
        with open(os.path.join(path, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def is_roommates(name: str) -> bool:
    return name == CORE or name.startswith(CORE + "-")


def checkout_plugins_dir() -> str | None:
    """`plugins/` of the repo checkout this CLI runs from, or None when it runs from an install."""
    parent = os.path.dirname(SELF)
    if os.path.basename(parent) == "plugins" and os.path.isfile(
        os.path.join(os.path.dirname(parent), ".claude-plugin", "marketplace.json")
    ):
        return parent
    return None


def is_checkout() -> bool:
    return checkout_plugins_dir() is not None


def from_installed_json(root: str | None = None) -> list | None:
    """Plugins listed in installed_plugins.json under the roommates marketplace, or None when the
    file is missing or unreadable (callers then scan the cache)."""
    root = root or plugins_root()
    try:
        with open(os.path.join(root, "installed_plugins.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    table = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        return None
    out = []
    for key in sorted(table):
        name, _, market = key.rpartition("@")
        if market != MARKETPLACE or not is_roommates(name):
            continue
        path, _ = resolve(name, market)
        if path:
            entries = table[key] if isinstance(table[key], list) else [table[key]]
            version = next(
                (
                    str(e.get("version") or "")
                    for e in entries
                    if isinstance(e, dict) and str(e.get("installPath") or "").rstrip("/") == path
                ),
                "",
            )
            out.append(Plugin(name, path, version, "installed", market))
    return out


def from_cache(root: str | None = None) -> list:
    """The newest cached version of every roommates* plugin, any marketplace (the roommates one
    first when a name appears twice)."""
    root = root or plugins_root()
    best: dict = {}
    for d in glob.glob(os.path.join(root, "cache", "*", "roommates*", "*")):
        if not os.path.isdir(d):
            continue
        name = os.path.basename(os.path.dirname(d))
        market = os.path.basename(os.path.dirname(os.path.dirname(d)))
        if not is_roommates(name) or manifest(d).get("name", name) != name:
            continue
        rank = (market == MARKETPLACE, version_key(d))
        if name not in best or rank > best[name][0]:
            best[name] = (rank, d, market)
    return [Plugin(n, d, "", "cache", m) for n, (_, d, m) in sorted(best.items())]


def from_codex(root: str | None = None) -> list:
    """The newest version of every roommates* plugin in Codex's plugin cache, roommates
    marketplace only (the one a shim looks in)."""
    root = root or codex_plugins_root()
    best: dict = {}
    for f in glob.glob(os.path.join(root, "cache", MARKETPLACE, "roommates*", "*", ".claude-plugin", "plugin.json")):
        d = os.path.dirname(os.path.dirname(f))
        name = os.path.basename(os.path.dirname(d))
        if not is_roommates(name) or manifest(d).get("name", name) != name:
            continue
        if name not in best or version_key(d) > version_key(best[name]):
            best[name] = d
    return [Plugin(n, d, "", "codex") for n, d in sorted(best.items())]


def from_dir(d: str, source: str = "dir") -> list:
    """A plugin folder, or a folder of plugin folders (a checkout's plugins/)."""
    d = os.path.abspath(os.path.expanduser(d))
    if os.path.isfile(os.path.join(d, ".claude-plugin", "plugin.json")):
        name = manifest(d).get("name") or os.path.basename(d)
        return [Plugin(name, d, "", source)] if is_roommates(name) else []
    out = []
    for sub in sorted(glob.glob(os.path.join(d, "*", ".claude-plugin", "plugin.json"))):
        p = os.path.dirname(os.path.dirname(sub))
        name = manifest(p).get("name") or os.path.basename(p)
        if is_roommates(name):
            out.append(Plugin(name, p, "", source))
    return out


def discover(plugin_dirs: list | None = None, from_checkout: bool = False, include_self: bool = True) -> list:
    """Every roommates plugin to act on, in ORDER. Installed ones (installed_plugins.json, else the
    cache), then those only Codex has installed, then --plugin-dir and --from-checkout folders,
    which win on a name clash. This plugin itself is always included, so the core works from a
    checkout with nothing installed."""
    found: dict = {}
    listed = from_installed_json()
    for p in listed if listed is not None else from_cache():
        found[p.name] = p
    for p in from_codex():
        found.setdefault(p.name, p)
    if from_checkout:
        d = checkout_plugins_dir()
        if d is None:
            raise ValueError("--from-checkout: this roommates runs from an installed plugin, not a repo checkout")
        for p in from_dir(d, "checkout"):
            found[p.name] = p
    for d in plugin_dirs or []:
        got = from_dir(d)
        if not got:
            raise ValueError(f"--plugin-dir {d}: no roommates plugin there (looked for .claude-plugin/plugin.json)")
        for p in got:
            found[p.name] = p
    if include_self and CORE not in found:
        found[CORE] = Plugin(CORE, SELF, "", "self")
    return sorted(found.values(), key=order_key)


def order_key(p) -> tuple:
    name = p if isinstance(p, str) else p.name
    return (ORDER.index(name), "") if name in ORDER else (len(ORDER), name)


def short(name: str) -> str:
    """'roommates-browser' -> 'browser'; 'roommates' stays."""
    return name[len(CORE) + 1 :] if name.startswith(CORE + "-") else name


def full(name: str) -> str:
    """'browser' -> 'roommates-browser'."""
    return name if is_roommates(name) else f"{CORE}-{name}"


contract = rc.contract_home  # a path with $HOME shown as ~, for output


_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def safe_name(s: str) -> bool:
    return bool(_SAFE_NAME.fullmatch(s))
