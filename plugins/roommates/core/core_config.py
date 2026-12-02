"""`roommates config`: write the commented config from every installed plugin's example, show
what is in effect, and validate a config file.

Each plugin documents its keys in `config.example.toml`. Two conventions are read from them:
an uncommented `key = value` is a default; a commented `# key = value` is a known key, and also
its default when its table has no uncommented keys (the guards example comments out every line).
"""

from __future__ import annotations

import json
import os
import re
import time

import core_plugins as cp
import roommates_common as rc

NOTIFY = ("auto", "notify-send", "osascript", "wsl-toast", "none")

HEADER = """\
# roommates config. Written by `roommates config init` from the installed plugins' examples.
#
# Every key is optional: a missing key, or a missing file, means the default shown. Each plugin's
# part below lists what it reads. `roommates config validate` checks this file and
# `roommates config show` prints what is in effect.
#
# Kill switches: every hook has an on/off switch under [hooks]. To turn hooks off for one shell
# or session without editing this file, set ROOMMATES_DISABLE to a comma-separated list of hook
# names, or to `all`:
#     ROOMMATES_DISABLE=heavy-cmd-guard claude
#
# Secrets never go here. Database URLs and tokens go in ~/.config/roommates/secrets.env (or
# $ROOMMATES_SECRETS), mode 600, and this file names the variable, e.g.
# url_env = "APP_DEV_DATABASE_URL".
"""

SECRETS_HEADER = """\
# roommates secrets: KEY=VALUE lines, read by the plugins that need them (mode 600).
# The config names a variable (url_env = "APP_DEV_DATABASE_URL"); its value lives here.
# APP_DEV_DATABASE_URL=postgresql://user:password@localhost:5432/app_dev
"""

_HEADER_RE = re.compile(r"^\s*(#\s*)?(\[\[?)\s*([A-Za-z0-9_.\"'-]+?)\s*(\]\]?)\s*(#.*)?$")
_KEY_RE = re.compile(r"^\s*#\s*([A-Za-z0-9_-]+)\s*=\s*(\S.*)$")


def _split_key(k: str) -> list:
    return [p.strip().strip("\"'") for p in k.split(".")]


class Schema:
    """What the installed plugins' examples say about the config."""

    def __init__(self):
        self.defaults: dict = {}  # dotted key -> default value
        self.known: set = set()  # dotted keys and tables
        self.arrays: set = set()  # dotted names of arrays of tables ([[x]]): any keys inside
        self.owner: dict = {}  # dotted key -> plugin name
        self.plugins: set = set()  # names of the plugins whose examples were read

    def add_example(self, text: str, plugin: str = "") -> None:
        parsed = rc.parse_toml(text)
        self._walk(parsed, [], plugin)
        with_values = {_parent(k) for k in flatten(parsed)}
        table: list = []
        array = False
        for line in text.splitlines():
            m = _HEADER_RE.match(line)
            if m and len(m.group(2)) == len(m.group(4)):
                table = _split_key(m.group(3))
                array = m.group(2) == "[["
                self._know(".".join(table), plugin)
                if array:
                    self.arrays.add(".".join(table))
                continue
            m = _KEY_RE.match(line)
            if not m or array:
                continue
            key = ".".join(table + [m.group(1)])
            self._know(key, plugin)
            if ".".join(table) in with_values:
                continue  # the table has real defaults; its commented lines are optional extras
            try:
                v = rc.parse_toml(f"v = {m.group(2)}")["v"]
            except (rc.TomlError, ValueError):
                continue  # a value that spans lines: the key is known, its default isn't
            self.defaults.setdefault(key, v)

    def _know(self, key: str, plugin: str) -> None:
        parts = key.split(".")
        for i in range(1, len(parts) + 1):
            self.known.add(".".join(parts[:i]))
        self.owner.setdefault(key, plugin)

    def _walk(self, d: dict, path: list, plugin: str) -> None:
        for k, v in d.items():
            key = ".".join(path + [k])
            self._know(key, plugin)
            if isinstance(v, dict):
                self._walk(v, path + [k], plugin)
            elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                self.arrays.add(key)
            else:
                self.defaults[key] = v

    def is_known(self, key: str) -> bool:
        if key in self.known:
            return True
        parts = key.split(".")
        return any(".".join(parts[:i]) in self.arrays for i in range(1, len(parts)))


def _parent(key: str) -> str:
    return key.rpartition(".")[0]


def schema(plugins: list) -> tuple:
    """(Schema, [problems]) from every plugin's config.example.toml."""
    s = Schema()
    s.plugins = {p.name for p in plugins}
    problems = []
    for p in plugins:
        text = p.example()
        if text is None:
            continue
        try:
            s.add_example(text, p.name)
        except rc.TomlError as e:
            problems.append(f"{p.name}/config.example.toml doesn't parse: {e}")
    return s, problems


# ---------------------------------------------------------------------------------------------
# init: stitch the examples
# ---------------------------------------------------------------------------------------------


def _blocks(text: str) -> tuple:
    """(preamble lines, [(header name or None for [[arrays]], lines)]). A block runs from an
    uncommented table header to the next one."""
    pre: list = []
    blocks: list = []
    for line in text.rstrip("\n").split("\n"):
        m = _HEADER_RE.match(line)
        if m and m.group(1) is None:
            name = None if m.group(2) == "[[" else ".".join(_split_key(m.group(3)))
            blocks.append([name, [line]])
        elif blocks:
            blocks[-1][1].append(line)
        else:
            pre.append(line)
    return pre, blocks


def stitch(plugins: list) -> tuple:
    """(text, [notes]): the header, then each plugin's example in ORDER. A plain [table] that
    several examples use (e.g. [hooks]) is written once, where it first appears, with the later
    examples' lines added to it, so the result stays valid TOML."""
    parts: list = []  # [(plugin, preamble, blocks)]
    notes = []
    for p in sorted(plugins, key=cp.order_key):
        text = p.example()
        if text is None:
            notes.append(f"{p.name}: no config.example.toml")
            continue
        pre, blocks = _blocks(text)
        if any(ln.strip() and not ln.lstrip().startswith("#") for ln in pre):
            notes.append(f"{p.name}: config.example.toml has keys before its first [table]; left out")
            continue
        parts.append((p, pre, blocks))
    first: dict = {}  # table -> block (list) that holds it
    for p, _, blocks in parts:
        keep = []
        for b in blocks:
            name, lines = b
            if name is not None and name in first:
                body = lines[1:]
                while body and not body[-1].strip():
                    body.pop()
                first[name][1] += [f"# ({p.name})"] + body + [""]
                continue
            if name is not None:
                first[name] = b
            keep.append(b)
        blocks[:] = keep
    out = [HEADER]
    for p, pre, blocks in parts:
        rule = "# " + "=" * 93
        out.append(f"{rule}\n# {p.name}\n{rule}")
        body = "\n".join(pre + [ln for _, lines in blocks for ln in lines]).strip("\n")
        out.append(body + "\n")
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    rc.parse_toml(text)  # raises TomlError: never write a file that doesn't parse
    rc.parse_toml_subset(text)
    return text, notes


def init(plugins: list, path: str, force: bool = False, dry_run: bool = False) -> list:
    """Write the stitched config (and an empty secrets.env where the plugins read it, when
    missing). Returns output lines. Raises FileExistsError without --force."""
    text, notes = stitch(plugins)
    lines = [f"note: {n}" for n in notes]
    exists = os.path.exists(path)
    if exists and not force:
        raise FileExistsError(f"{cp.contract(path)} already exists; `roommates config init --force` replaces it and keeps a backup")
    backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}" if exists else None
    secrets = rc.secrets_path()  # not next to a $ROOMMATES_CONFIG file: nothing reads it there
    if dry_run:
        if backup:
            lines.append(f"would back up {cp.contract(path)} to {cp.contract(backup)}")
        lines.append(f"would write {cp.contract(path)} (mode 644):")
        lines += ["    " + ln if ln else "" for ln in text.rstrip("\n").split("\n")]
        if not os.path.exists(secrets):
            lines.append(f"would write {cp.contract(secrets)} (mode 600, comments only)")
        return lines
    if backup:
        os.replace(path, backup)
        lines.append(f"backed up the old config to {cp.contract(backup)}")
    rc.atomic_write(path, text, 0o644)
    lines.append(f"wrote {cp.contract(path)}")
    if not os.path.exists(secrets):
        rc.atomic_write(secrets, SECRETS_HEADER, 0o600)
        lines.append(f"wrote {cp.contract(secrets)} (mode 600; put database URLs and tokens here yourself)")
    return lines


# ---------------------------------------------------------------------------------------------
# validate and show
# ---------------------------------------------------------------------------------------------


def flatten(d: dict, path: list | None = None) -> dict:
    """{dotted key: value} for every leaf; arrays of tables stay one value."""
    out = {}
    for k, v in d.items():
        key = ".".join((path or []) + [k])
        if isinstance(v, dict):
            out.update(flatten(v, (path or []) + [k]))
        else:
            out[key] = v
    return out


def _type_name(v) -> str:
    if isinstance(v, bool):
        return "true or false"
    if isinstance(v, (int, float)):
        return "a number"
    if isinstance(v, str):
        return "a string"
    if isinstance(v, list):
        return "a list"
    return "a table"


def _type_ok(v, default) -> bool:
    if isinstance(default, bool):
        return isinstance(v, bool)
    if isinstance(default, (int, float)):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if isinstance(default, str):
        # a string default such as "auto" usually stands in for a number
        return isinstance(v, str) or (isinstance(v, (int, float)) and not isinstance(v, bool))
    if isinstance(default, list):
        return isinstance(v, list)
    return True


# Which plugin reads each top-level table and each [hooks] switch. A key whose plugin isn't
# installed is then summarised once instead of reported as a typo. The tests check these maps
# against the plugins' config.example.toml files.
TABLE_OWNERS = {
    "general": "roommates",
    "browser": "roommates-browser",
    "guards": "roommates-guards",
    "memory": "roommates-memory",
    "dev": "roommates-dev",
    "dev_server": "roommates-dev",
    "test_pg": "roommates-dev",
    "sessions": "roommates-sessions",
    "prompt_lint": "roommates-prompt-lint",
}
HOOK_OWNERS = {
    "browser-session-end": "roommates-browser",
    "self-match-guard": "roommates-guards",
    "agent-model-nudge": "roommates-guards",
    "context-nudge": "roommates-guards",
    "write-guard": "roommates-guards",
    "heavy-cmd-guard": "roommates-memory",
}


def owner_of(key: str) -> str | None:
    """The roommates plugin that reads `key` (installed or not), or None for a key no plugin
    reads."""
    top, _, rest = key.partition(".")
    if top == "hooks":
        return HOOK_OWNERS.get(rest)
    return TABLE_OWNERS.get(top)


def unknown_report(cfg: dict, sch: Schema) -> tuple:
    """(warnings, notes) about keys no installed plugin reads. A key that no plugin claims, or
    whose plugin is installed, is likely a typo: one warning each. Keys for plugins that aren't
    installed can't be checked: one note for all of them."""
    warnings, missing = [], {}  # plugin -> [table labels]
    for key in sorted(k for k in flatten(cfg) if not sch.is_known(k)):
        owner = owner_of(key)
        if owner and owner not in sch.plugins:
            top, _, rest = key.partition(".")
            label = f"[hooks] {rest}" if top == "hooks" else f"[{top}]"
            if label not in missing.setdefault(owner, []):
                missing[owner].append(label)
        elif key.startswith("hooks."):
            warnings.append(f"{key}: no installed plugin has a hook named {key[6:]!r}")
        else:
            warnings.append(f"{key}: no installed plugin reads it (a typo, or a plugin that isn't installed)")
    notes = []
    by_plugin = sorted(missing.items(), key=lambda kv: cp.order_key(kv[0]))
    if missing and not sch.plugins - {cp.CORE}:
        hint = "; in a repo checkout, add --from-checkout to check against its plugins" if cp.is_checkout() else ""
        tables = ", ".join(t for _, ts in by_plugin for t in ts)
        notes.append(f"only the core roommates plugin is installed, so {tables} weren't checked{hint}")
    elif missing:
        notes.append("not checked, " + "; ".join(f"{', '.join(ts)}: {p} not installed" for p, ts in by_plugin))
    return warnings, notes


def validate_text(text: str, sch: Schema) -> tuple:
    """(errors, warnings, parsed or None, notes)."""
    try:
        cfg = rc.parse_toml_subset(text)
    except rc.TomlError as e:
        try:
            rc.parse_toml(text)
        except rc.TomlError:
            return [f"not valid TOML: {e}"], [], None, []
        return [f"valid TOML, but Python 3.9's parser can't read it ({e}); the plugins would fail on macOS's python3"], [], None, []
    errors = []
    flat = flatten(cfg)
    gen = cfg.get("general", {})
    if isinstance(gen, dict):
        if "notify" in gen and gen["notify"] not in NOTIFY:
            errors.append(f"general.notify must be one of {', '.join(NOTIFY)}, not {gen['notify']!r}")
        if "bin_dir" in gen and (not isinstance(gen["bin_dir"], str) or not gen["bin_dir"].strip()):
            errors.append("general.bin_dir must be a path")
    hooks = cfg.get("hooks", {})
    if not isinstance(hooks, dict):
        errors.append("[hooks] must be a table of hook-name = true/false")
    else:
        for k, v in hooks.items():
            if not isinstance(v, bool):
                errors.append(f"hooks.{k} must be true or false, not {v!r}")
    for key, v in sorted(flat.items()):
        if key.startswith(("general.notify", "general.bin_dir", "hooks.")):
            continue
        if sch.is_known(key) and key in sch.defaults and not _type_ok(v, sch.defaults[key]):
            errors.append(f"{key} must be {_type_name(sch.defaults[key])} like its default ({_toml(sch.defaults[key])}), not {_toml(v)}")
    warnings, notes = unknown_report(cfg, sch)
    return errors, warnings, cfg, notes


def _toml(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_toml(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_toml(x)}" for k, x in v.items()) + " }"
    return json.dumps(str(v))


def _key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def show(cfg: dict, sch: Schema, path: str) -> list:
    """The effective config, table by table: each key's value and where it came from."""
    flat = flatten(cfg)
    rows: dict = {}  # table -> {key: (value, source)}
    for key, v in sch.defaults.items():
        rows.setdefault(_parent(key), {})[key.rpartition(".")[2]] = (v, "default")
    arrays = {}
    for key, v in flat.items():
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            arrays[key] = v
            continue
        src = "config" if sch.is_known(key) else "config, unknown key"
        rows.setdefault(_parent(key), {})[key.rpartition(".")[2]] = (v, src)
    out = [f"# effective config: plugin defaults, then {cp.contract(path)}" + ("" if os.path.exists(path) else " (missing)")]
    off = os.environ.get("ROOMMATES_DISABLE", "").strip()
    if off:
        out.append(f"# ROOMMATES_DISABLE={off} turns those hooks off in this shell, whatever [hooks] says")
    for table in sorted(rows, key=lambda t: (t != "general", t != "hooks", t)):
        out.append("")
        if table:
            out.append(f"[{table}]")
        width = max(len(_key(k)) + 3 + len(_toml(v)) for k, (v, _) in rows[table].items())
        for k, (v, src) in sorted(rows[table].items()):
            item = f"{_key(k)} = {_toml(v)}"
            out.append(f"{item:<{width}}  # {src}")
    for key, items in sorted(arrays.items()):
        for it in items:
            out += ["", f"[[{key}]]"] + [f"{_key(k)} = {_toml(x)}" for k, x in it.items()]
    return out
