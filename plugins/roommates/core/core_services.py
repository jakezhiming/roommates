"""`roommates services`: turn each plugin's services/*.json into systemd user units (Linux, WSL)
or launchd agents (macOS) that run the stable shims in bin_dir.

A service file:

    {"name": "roommates-mem-watch", "description": "...", "command": ["mem-watch", "--quiet"],
     "kind": "timer", "interval_seconds": 60, "platforms": ["linux", "wsl", "macos"],
     "instances_from": "dev.databases"}       # optional: one instance per [[dev.databases]] entry,
                                              # with {name} in command replaced by its name

Any other key is an error, so a setting the core doesn't apply can't pass for one it does.

A service is named roommates-<word>. systemd units keep that name (roommates-mem-watch.timer,
roommates-pg-mcp@app-dev.service); launchd labels drop the repeated prefix
(dev.roommates.mem-watch, dev.roommates.pg-mcp.app-dev).
"""

from __future__ import annotations

import contextlib
import json
import os
import plistlib
import re
import subprocess

import core_plugins as cp
import core_shims
import roommates_common as rc

MARK = "# roommates-service"
LABEL_PREFIX = "dev.roommates."
PLATFORMS = ("linux", "wsl", "macos")
KEYS = {"name", "description", "command", "kind", "interval_seconds", "platforms", "instances_from"}
WSL_HOWTO = """systemd isn't running in this WSL distro, so there is nothing to install user services into.
Turn it on once (needs sudo), then restart WSL:
  1. add to /etc/wsl.conf:
       [boot]
       systemd=true
  2. from Windows (PowerShell or cmd): wsl.exe --shutdown
  3. open the distro again and re-run this command."""
NO_SYSTEMD = (
    "systemd isn't running here (/run/systemd/system is missing), and roommates only writes systemd user units "
    "on Linux. Run the commands from `roommates services list` with your own init system or a cron job."
)


class Service:
    def __init__(self, d: dict, plugin: cp.Plugin, source: str):
        self.name = d["name"]
        self.description = d.get("description", "")
        self.command = list(d["command"])
        self.kind = d["kind"]
        self.interval = int(d.get("interval_seconds") or 0)
        self.platforms = list(d.get("platforms") or PLATFORMS)
        self.instances_from = d.get("instances_from") or ""
        self.plugin = plugin
        self.source = source

    @property
    def cli(self) -> str:
        return self.command[0]

    def instances(self, cfg: dict) -> list:
        """Instance names from the config array `instances_from` ([] when it has none)."""
        if not self.instances_from:
            return []
        items = rc.get(cfg, self.instances_from, [])
        if not isinstance(items, list):
            raise ValueError(f"{self.name}: [{self.instances_from}] must be an array of tables ([[{self.instances_from}]])")
        names = []
        for i, it in enumerate(items):
            n = it.get("name") if isinstance(it, dict) else None
            if not isinstance(n, str) or not cp.safe_name(n):
                raise ValueError(f'{self.name}: [[{self.instances_from}]] entry {i + 1} needs name = "..." (letters, digits, - _ .)')
            if n in names:
                raise ValueError(f"{self.name}: [[{self.instances_from}]] has two entries named {n!r}")
            names.append(n)
        return names

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "plugin": self.plugin.name,
            "description": self.description,
            "command": self.command,
            "kind": self.kind,
            "interval_seconds": self.interval or None,
            "platforms": self.platforms,
            "instances_from": self.instances_from or None,
        }


def parse(d, plugin: cp.Plugin, source: str) -> Service:
    """Validate one services/*.json document. Raises ValueError with a readable reason."""
    where = f"{plugin.name}/services/{os.path.basename(source)}"
    if not isinstance(d, dict):
        raise ValueError(f"{where}: not a JSON object")
    name = d.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"roommates-[a-z0-9][a-z0-9-]*", name):
        raise ValueError(f"{where}: name must look like roommates-<word> (lowercase, digits, -)")
    cmd = d.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) and a for a in cmd):
        raise ValueError(f"{where}: command must be a non-empty list of strings")
    if cmd[0] not in plugin.clis():
        raise ValueError(f"{where}: command[0] {cmd[0]!r} is not a CLI in {plugin.name}/bin/")
    if d.get("kind") not in ("daemon", "timer"):
        raise ValueError(f'{where}: kind must be "daemon" or "timer"')
    iv = d.get("interval_seconds")
    if d["kind"] == "timer" and (isinstance(iv, bool) or not isinstance(iv, int) or iv < 1):
        raise ValueError(f"{where}: a timer needs interval_seconds, a whole number of seconds >= 1")
    plats = d.get("platforms", list(PLATFORMS))
    if not isinstance(plats, list) or not all(p in PLATFORMS for p in plats):
        raise ValueError(f"{where}: platforms must be a list of {', '.join(PLATFORMS)}")
    inst = d.get("instances_from")
    if inst is not None and (not isinstance(inst, str) or not re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*", inst)):
        raise ValueError(f'{where}: instances_from must be a dotted config key such as "dev.databases"')
    if inst and not any("{name}" in a for a in cmd):
        raise ValueError(f"{where}: instances_from needs {{name}} somewhere in command")
    unknown = sorted(set(d) - KEYS)
    if unknown:
        raise ValueError(f"{where}: unknown key(s) {', '.join(unknown)} (known: {', '.join(sorted(KEYS))})")
    return Service(d, plugin, source)


def load(plugins: list) -> tuple:
    """([Service], [problem]) from every plugin's services/*.json; the first name wins a clash."""
    out, problems, seen = [], [], {}
    for p in plugins:
        for f in p.service_files():
            try:
                with open(f, encoding="utf-8") as fh:
                    svc = parse(json.load(fh), p, f)
            except (OSError, ValueError) as e:
                problems.append(
                    str(e) if isinstance(e, ValueError) and p.name in str(e) else f"{p.name}/services/{os.path.basename(f)}: {e}"
                )
                continue
            if svc.name in seen:
                problems.append(f"{p.name}: service {svc.name} is already defined by {seen[svc.name]}")
                continue
            seen[svc.name] = p.name
            out.append(svc)
    return out, problems


def select(services: list, names: list) -> list:
    """Services by full or short name ('mem-watch' finds 'roommates-mem-watch')."""
    by = {s.name: s for s in services}
    out = []
    for n in names:
        s = by.get(n) or by.get(f"roommates-{n}")
        if s is None:
            raise ValueError(f"no service named {n!r}; `roommates services list` shows them")
        if s not in out:
            out.append(s)
    return out


# ---------------------------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------------------------


def service_path(bin_dir: str, path_env: str | None = None) -> str:
    """PATH for the services: bin_dir first, then this shell's PATH without the versioned plugin
    folders (they change on update) and without entries systemd can't quote safely."""
    plugins_root = os.path.realpath(cp.plugins_root())
    out = [bin_dir]
    for e in (path_env if path_env is not None else os.environ.get("PATH", "")).split(os.pathsep):
        if not e or not os.path.isabs(e) or any(c in e for c in '%$"\\\n'):
            continue
        if os.path.realpath(e).startswith(plugins_root + os.sep) or e in out:
            continue
        out.append(e)
    for e in ("/usr/local/bin", "/usr/bin", "/bin"):
        if e not in out:
            out.append(e)
    return os.pathsep.join(out)


def sd_quote(arg: str) -> str:
    """One ExecStart= word: % and $ escaped, quoted when it holds anything unusual. `{name}`
    becomes %i, the instance name of a template unit."""
    a = arg.replace("%", "%%").replace("$", "$$").replace("{name}", "%i")
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", a):
        return a
    return '"' + a.replace("\\", "\\\\").replace('"', '\\"') + '"'


def systemd_units(svc: Service, bin_dir: str, path_env: str) -> dict:
    """{filename: text} for one service: <name>.service (+ .timer), or the <name>@ templates."""
    at = "@" if svc.instances_from else ""
    suffix = " (%i)" if at else ""
    head = (
        f"{MARK}: written by `roommates services install` from {svc.plugin.name}/services/{os.path.basename(svc.source)}.\n"
        f"# Remove it with `roommates services uninstall {svc.name}`. Edits here are overwritten on the next install.\n"
    )
    exec_start = " ".join(sd_quote(a) for a in [os.path.join(bin_dir, svc.cli)] + svc.command[1:])
    env = f"Environment={sd_quote('PATH=' + path_env)}\nEnvironment=PYTHONUNBUFFERED=1\n"
    desc = f"Description=roommates: {svc.description or svc.name}{suffix}\n"
    if svc.kind == "daemon":
        unit = (
            f"{head}[Unit]\n{desc}StartLimitIntervalSec=60\nStartLimitBurst=10\n\n"
            f"[Service]\nType=simple\nExecStart={exec_start}\n{env}Restart=always\nRestartSec=2\n\n"
            "[Install]\nWantedBy=default.target\n"
        )
        return {f"{svc.name}{at}.service": unit}
    unit = f"{head}[Unit]\n{desc}\n[Service]\nType=oneshot\nExecStart={exec_start}\n{env}"
    first = min(60, svc.interval)
    accuracy = max(1, min(60, svc.interval // 10))
    timer = (
        f"{head}[Unit]\nDescription=roommates timer (every {svc.interval} s): {svc.description or svc.name}{suffix}\n\n"
        f"[Timer]\nOnActiveSec={first}s\nOnUnitActiveSec={svc.interval}s\nAccuracySec={accuracy}s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return {f"{svc.name}{at}.service": unit, f"{svc.name}{at}.timer": timer}


def systemd_targets(svc: Service, instances: list) -> list:
    """The units `enable` acts on: the timer for timers, else the service; one per instance."""
    ext = "timer" if svc.kind == "timer" else "service"
    if svc.instances_from:
        return [f"{svc.name}@{i}.{ext}" for i in instances]
    return [f"{svc.name}.{ext}"]


def launchd_label(svc_name: str, instance: str = "") -> str:
    """dev.roommates.mem-watch, dev.roommates.pg-mcp.app-dev: the service name without its
    `roommates-` prefix, then the instance."""
    short = svc_name[len("roommates-") :] if svc_name.startswith("roommates-") else svc_name
    return f"{LABEL_PREFIX}{short}" + (f".{instance}" if instance else "")


def launchd_plist(svc: Service, bin_dir: str, path_env: str, instance: str = "") -> bytes:
    label = launchd_label(svc.name, instance)
    logs = rc.cache_dir()
    d: dict = {
        "Label": label,
        "ProgramArguments": [os.path.join(bin_dir, svc.cli)] + [a.replace("{name}", instance) for a in svc.command[1:]],
        "EnvironmentVariables": {"PATH": path_env, "PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": os.path.join(logs, label[len(LABEL_PREFIX) :] + ".log"),
        "StandardErrorPath": os.path.join(logs, label[len(LABEL_PREFIX) :] + ".log"),
    }
    if svc.kind == "daemon":
        d["KeepAlive"] = True
    else:
        d["StartInterval"] = svc.interval
    return plistlib.dumps(d, sort_keys=True)


# ---------------------------------------------------------------------------------------------
# Platform plumbing
# ---------------------------------------------------------------------------------------------


def manager() -> str:
    """'systemd', 'launchd', or a reason string starting with 'no:'."""
    plat = rc.platform_name()
    if plat == "macos":
        return "launchd"
    if plat in ("linux", "wsl"):
        if systemd_booted():
            return "systemd"
        return "no:" + (WSL_HOWTO if plat == "wsl" else NO_SYSTEMD)
    return f"no:roommates services supports Linux, WSL and macOS, not {plat}"


def systemd_booted() -> bool:
    return os.path.isdir("/run/systemd/system")


def unit_dir() -> str:
    return os.path.join(rc.xdg_dir("XDG_CONFIG_HOME", "~/.config"), "systemd", "user")


def agents_dir() -> str:
    return os.path.expanduser("~/Library/LaunchAgents")


def run(cmd: list, timeout: float = 30) -> tuple:
    """(exit code, combined output). 127 when the program is missing."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(cmd)}: no answer in {timeout:g} s"
    return r.returncode, (r.stdout + r.stderr).strip()


class Plan:
    """Files to write or delete and commands to run, shown verbatim with --dry-run."""

    def __init__(self):
        self.writes: list = []  # (path, bytes|str, mode)
        self.deletes: list = []
        self.cmds: list = []  # (argv, must_succeed)
        self.notes: list = []
        self.systemd = {"reload": False, "enable": [], "restart": [], "disable": []}

    def show(self) -> list:
        out = []
        for path, data, _ in self.writes:
            text = data.decode() if isinstance(data, bytes) else data
            out.append(f"would write {cp.contract(path)}:")
            out += ["    " + ln if ln else "" for ln in text.rstrip("\n").split("\n")]
        out += [f"would delete {cp.contract(p)}" for p in self.deletes]
        out += ["would run: " + " ".join(c) for c, _ in self.cmds]
        return out

    def apply(self) -> tuple:
        """(lines, ok). Stops at the first failed must-succeed command."""
        out = []
        for path, data, mode in self.writes:
            rc.atomic_write(path, data.decode() if isinstance(data, bytes) else data, mode)
            out.append(f"wrote {cp.contract(path)}")
        for p in self.deletes:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(p)
            out.append(f"deleted {cp.contract(p)}")
        for cmd, must in self.cmds:
            code, text = run(cmd)
            out.append(f"ran: {' '.join(cmd)}" + (f"  (exit {code})" if code else ""))
            if code and must:
                out.append(f"  {text}" if text else "  (no output)")
                return out, False
        return out, True


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def _ours(path: str) -> bool:
    text = _read(path)
    return text is not None and text.startswith(MARK)


def enabled_instances(name: str, d: str | None = None) -> list:
    """Units like roommates-pg-mcp@app-dev.service that `enable` linked into a *.wants folder."""
    d = d or unit_dir()
    found = set()
    with contextlib.suppress(OSError):
        for wants in os.listdir(d):
            if wants.endswith(".wants"):
                for f in os.listdir(os.path.join(d, wants)):
                    if f.startswith(name + "@") and re.fullmatch(re.escape(name) + r"@[^/]+\.(service|timer)", f):
                        found.add(f)
    return sorted(found)


def plan_install(services: list, cfg: dict, bin_dir: str, path_env: str, mgr: str) -> Plan:
    plan = Plan()
    plat = rc.platform_name()
    for svc in services:
        if plat not in svc.platforms:
            plan.notes.append(f"skip {svc.name}: not offered on {plat} (platforms: {', '.join(svc.platforms)})")
            continue
        instances = svc.instances(cfg)
        if svc.instances_from and not instances:
            plan.notes.append(f"skip {svc.name}: no [[{svc.instances_from}]] entries in the config, so no instances to run")
            continue
        shim = os.path.join(bin_dir, svc.cli)
        if not os.path.exists(shim):
            plan.notes.append(f"warning: {cp.contract(shim)} doesn't exist yet; run `roommates link` first or {svc.name} won't start")
        elif core_shims.read_meta(shim) is None:
            plan.notes.append(
                f"warning: {cp.contract(shim)} isn't a roommates shim; {svc.name} will run that file instead of {svc.plugin.name}'s"
            )
        if mgr == "systemd":
            ud = unit_dir()
            files = systemd_units(svc, bin_dir, path_env)
            changed = []
            for fn, text in files.items():
                path = os.path.join(ud, fn)
                if _read(path) != text:
                    plan.writes.append((path, text, 0o644))
                    changed.append(fn)
            targets = systemd_targets(svc, instances)
            stale = [u for u in enabled_instances(svc.name, ud) if u not in targets]
            plan.systemd["reload"] |= bool(changed)
            plan.systemd["enable"] += targets
            if changed:
                # a changed unit file only takes effect on restart; try-restart leaves stopped units alone
                plan.systemd["restart"] += targets
            plan.systemd["disable"] += stale
        else:
            ad = agents_dir()
            uid = str(os.getuid())
            for inst in instances or [""]:
                label = launchd_label(svc.name, inst)
                path = os.path.join(ad, label + ".plist")
                data = launchd_plist(svc, bin_dir, path_env, inst)
                fresh = _read(path) != data.decode()
                if fresh:
                    plan.writes.append((path, data, 0o644))
                plan.cmds.append((["launchctl", "enable", f"gui/{uid}/{label}"], True))
                if fresh:
                    plan.cmds.append((["launchctl", "bootout", f"gui/{uid}/{label}"], False))
                    plan.cmds.append((["launchctl", "bootstrap", f"gui/{uid}", path], True))
                else:
                    plan.cmds.append((["launchctl", "bootstrap", f"gui/{uid}", path], False))
    sd = plan.systemd
    if sd["enable"]:
        if sd["disable"]:
            plan.cmds.append((["systemctl", "--user", "disable", "--now"] + sd["disable"], False))
        if sd["reload"]:
            plan.cmds.append((["systemctl", "--user", "daemon-reload"], True))
        plan.cmds.append((["systemctl", "--user", "enable", "--now"] + sd["enable"], True))
        if sd["restart"]:
            plan.cmds.append((["systemctl", "--user", "try-restart"] + sd["restart"], True))
    return plan


def installed_names(mgr: str) -> list:
    """Every service roommates installed, found on disk (works after its plugin is gone)."""
    names = set()
    if mgr == "systemd":
        with contextlib.suppress(OSError):
            for f in os.listdir(unit_dir()):
                m = re.fullmatch(r"(roommates-[a-z0-9-]+)@?\.(service|timer)", f)
                if m and _ours(os.path.join(unit_dir(), f)):
                    names.add(m.group(1))
    elif mgr == "launchd":
        with contextlib.suppress(OSError):
            for f in os.listdir(agents_dir()):
                m = re.fullmatch(re.escape(LABEL_PREFIX) + r"([a-z0-9][a-z0-9-]*)(\..+)?\.plist", f)
                if m:
                    names.add("roommates-" + m.group(1))
    return sorted(names)


def plan_uninstall(names: list, mgr: str) -> Plan:
    plan = Plan()
    if mgr == "systemd":
        ud = unit_dir()
        targets, files = [], []
        for n in names:
            for fn in (f"{n}.service", f"{n}.timer", f"{n}@.service", f"{n}@.timer"):
                if _ours(os.path.join(ud, fn)):
                    files.append(os.path.join(ud, fn))
            if os.path.exists(os.path.join(ud, f"{n}.timer")):
                targets.append(f"{n}.timer")
            if os.path.exists(os.path.join(ud, f"{n}.service")):
                targets.append(f"{n}.service")
            targets += enabled_instances(n, ud)
        if not files:
            return plan
        plan.cmds.append((["systemctl", "--user", "disable", "--now"] + targets, False))
        plan.deletes += files
        plan.cmds.append((["systemctl", "--user", "daemon-reload"], True))
        plan.cmds.append((["systemctl", "--user", "reset-failed"] + targets, False))
    elif mgr == "launchd":
        ad = agents_dir()
        uid = str(os.getuid())
        for n in names:
            with contextlib.suppress(OSError):
                for f in sorted(os.listdir(ad)):
                    label = launchd_label(n)
                    if f == f"{label}.plist" or (f.startswith(f"{label}.") and f.endswith(".plist")):
                        plan.cmds.append((["launchctl", "bootout", f"gui/{uid}/{f[:-6]}"], False))
                        plan.deletes.append(os.path.join(ad, f))
    return plan


def status(services: list, cfg: dict, mgr: str) -> list:
    """[{name, unit, kind, installed, enabled, active, plugin}] for every service (and instance),
    plus installed services whose plugin is gone (plugin None)."""
    rows = []
    known = {s.name for s in services}
    for svc in services:
        try:
            instances = svc.instances(cfg)
        except ValueError:
            instances = []
        rows += _status_rows(svc.name, svc.kind, svc.instances_from, instances, mgr, svc.plugin.name)
    for n in installed_names(mgr):
        if n not in known:
            ud = unit_dir()
            kind = "timer" if any(os.path.exists(os.path.join(ud, f)) for f in (f"{n}.timer", f"{n}@.timer")) else "daemon"
            tmpl = os.path.exists(os.path.join(ud, f"{n}@.service"))
            rows += _status_rows(n, kind, "?" if tmpl else "", [], mgr, None)
    _fill_state(rows, mgr)
    return rows


def _status_rows(name, kind, instances_from, instances, mgr, plugin) -> list:
    rows = []
    if mgr == "systemd":
        ud = unit_dir()
        ext = "timer" if kind == "timer" else "service"
        if instances_from:
            units = sorted(set([f"{name}@{i}.{ext}" for i in instances] + enabled_instances(name, ud)))
            installed = os.path.exists(os.path.join(ud, f"{name}@.service"))
            if not units:
                rows.append({"name": name, "unit": f"{name}@.{ext}", "kind": kind, "installed": installed, "plugin": plugin})
            for u in units:
                rows.append({"name": name, "unit": u, "kind": kind, "installed": installed, "plugin": plugin})
        else:
            rows.append(
                {
                    "name": name,
                    "unit": f"{name}.{ext}",
                    "kind": kind,
                    "installed": os.path.exists(os.path.join(ud, f"{name}.{ext}")),
                    "plugin": plugin,
                }
            )
    else:
        ad = agents_dir()
        for inst in instances or ([""] if not instances_from else []):
            label = launchd_label(name, inst)
            rows.append(
                {
                    "name": name,
                    "unit": label,
                    "kind": kind,
                    "installed": os.path.exists(os.path.join(ad, label + ".plist")),
                    "plugin": plugin,
                }
            )
        if instances_from and not instances:
            rows.append({"name": name, "unit": launchd_label(name, "*"), "kind": kind, "installed": False, "plugin": plugin})
    return rows


def _fill_state(rows: list, mgr: str) -> None:
    for r in rows:
        r["enabled"] = r["active"] = None
    real = [r for r in rows if r["installed"] and "@." not in r["unit"] and not r["unit"].endswith(".*")]
    if not real:
        return
    if mgr == "systemd":
        units = [r["unit"] for r in real]
        for field, verb in (("enabled", "is-enabled"), ("active", "is-active")):
            code, out = run(["systemctl", "--user", verb] + units, timeout=5)
            answers = out.split("\n") if out else []
            if len(answers) != len(units):
                continue  # no user bus, or systemctl missing: leave unknown
            for r, a in zip(real, answers):
                a = a.strip()
                r[field] = a in ("enabled", "enabled-runtime", "static", "linked") if field == "enabled" else a == "active"
    else:
        uid = str(os.getuid())
        for r in real:
            code, out = run(["launchctl", "print", f"gui/{uid}/{r['unit']}"], timeout=5)
            r["enabled"] = code == 0
            r["active"] = code == 0 and (r["kind"] == "timer" or "state = running" in out)


def check(services: list, problems: list, cfg: dict, bin_dir: str) -> list:
    """Doctor checks for services: [(level, check, detail)]."""
    out = [("warn", "services", p) for p in problems]
    mgr = manager()
    if mgr.startswith("no:"):
        if installed_names("systemd"):
            out.append(("warn", "services", "unit files are installed but systemd isn't running, so they never start"))
        return out
    rows = status(services, cfg, mgr)
    not_installed = sorted({r["name"] for r in rows if not r["installed"] and r["plugin"]})
    by_name = {s.name: s for s in services}
    for r in rows:
        if not r["installed"]:
            continue
        label = f"service {r['unit']}"
        if r["plugin"] is None:
            out.append(("warn", label, f"installed, but no installed plugin offers {r['name']} (roommates services uninstall {r['name']})"))
            continue
        svc = by_name[r["name"]]
        shim = os.path.join(bin_dir, svc.cli)
        if not os.path.exists(shim):
            out.append(("fail", label, f"runs {cp.contract(shim)}, which is missing (roommates link)"))
        elif core_shims.read_meta(shim) is None:
            out.append(("warn", label, f"runs {cp.contract(shim)}, which isn't a roommates shim, so not {svc.plugin.name}'s {svc.cli}"))
        elif r["enabled"] is None:
            out.append(("warn", label, "installed; can't tell whether it runs (no answer from the service manager)"))
        elif not r["enabled"]:
            out.append(("warn", label, "installed but not enabled (roommates services install " + r["name"] + ")"))
        elif not r["active"]:
            out.append(("fail" if r["kind"] == "daemon" else "warn", label, "enabled but not running"))
        else:
            out.append(("ok", label, "installed, enabled, " + ("running" if r["kind"] == "daemon" else "scheduled")))
    if not_installed:
        out.append(("ok", "services", "not installed (optional): " + ", ".join(not_installed)))
    return out
