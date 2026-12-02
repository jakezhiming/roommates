"""The `roommates` command line. bin/roommates calls main()."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys

import core_config
import core_doctor
import core_plugins as cp
import core_services
import core_shims
import roommates_common as rc

EXIT_CODES = """\
Exit codes: 0 done (doctor: no check failed), 1 a check failed or the action couldn't be done,
2 bad arguments."""

MAIN_HELP = f"""\
Set up and check the roommates plugins: one config file, stable shims for the CLIs, and the
background services the plugins offer.

  roommates doctor                     check every installed roommates plugin
  roommates config init --dry-run      show the commented config it would write
  roommates link                       put shims for every roommates CLI in ~/.local/bin
  roommates services list              the background services the plugins offer
  roommates services install mem-watch --dry-run
  roommates version

Run `roommates <command> --help` for each command's options. Inside a Claude Code session the
plugins' bin/ folders are already on PATH; `link` is for services and your own terminal.

Which plugins: the ones Claude Code installed from the roommates marketplace
(installed_plugins.json, else the newest version in its plugin cache), plus --plugin-dir and
--from-checkout folders, which win over an installed plugin of the same name.

{EXIT_CODES}
"""


def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--plugin-dir", action="append", default=[], metavar="DIR", help="also use the plugin(s) in DIR (repeatable)")
    p.add_argument("--from-checkout", action="store_true", help="use the plugins/ of the repo checkout this command runs from")
    return p


def _parser() -> argparse.ArgumentParser:
    common = _common()
    fmt = argparse.RawDescriptionHelpFormatter
    ap = argparse.ArgumentParser(prog="roommates", description=MAIN_HELP, formatter_class=fmt)
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND")

    d = sub.add_parser(
        "doctor",
        parents=[common],
        formatter_class=fmt,
        help="check every installed roommates plugin",
        description=f"""\
Run each installed roommates plugin's doctor.py and show its checks grouped by plugin, then the
checks only this command can make: shims linked and pointing at live installs, services
installed, enabled and running, and config keys that no installed plugin reads.

  roommates doctor
  roommates doctor --plugin browser
  roommates doctor --json | jq '.summary'

{EXIT_CODES}""",
    )
    d.add_argument("--plugin", metavar="NAME", help="only this plugin (browser or roommates-browser)")
    d.add_argument("--json", action="store_true", help="machine-readable report")
    d.add_argument("--timeout", type=float, default=10, metavar="S", help="stop a plugin's doctor.py after S seconds (default 10)")

    c = sub.add_parser(
        "config",
        parents=[common],
        formatter_class=fmt,
        help="write, show, validate or edit the config file",
        description=f"""\
The config file is ~/.config/roommates/config.toml ($ROOMMATES_CONFIG overrides it).

  roommates config path                 print the path
  roommates config init --dry-run       show the commented file `init` would write
  roommates config init                 write it (refuses when the file exists)
  roommates config init --force         replace it; the old one is kept as config.toml.bak-<time>
  roommates config show                 every key in effect, and whether it is a default
  roommates config validate             parse it as Python 3.9 would and check key types
  roommates config edit                 open it in $VISUAL or $EDITOR, then validate

`init` stitches every installed plugin's config.example.toml together in a fixed order, under a
header that explains the kill switches, and writes an empty secrets.env (mode 600) where the
plugins read it: ~/.config/roommates/secrets.env, or $ROOMMATES_SECRETS.

{EXIT_CODES}""",
    )
    csub = c.add_subparsers(dest="action", metavar="ACTION")
    csub.add_parser("path", parents=[common], help="print the config path")
    csub.add_parser("show", parents=[common], help="print the effective config")
    ci = csub.add_parser("init", parents=[common], help="write the commented config")
    ci.add_argument("--force", action="store_true", help="replace an existing file (it is backed up first)")
    ci.add_argument("--dry-run", action="store_true", help="print what would be written; write nothing")
    cv = csub.add_parser("validate", parents=[common], help="check the config")
    cv.add_argument("file", nargs="?", help="a config file other than the usual one")
    csub.add_parser("edit", parents=[common], help="open the config in your editor")

    lk = sub.add_parser(
        "link",
        parents=[common],
        formatter_class=fmt,
        help="put shims for every roommates CLI in bin_dir",
        description=f"""\
Write a small sh shim into bin_dir ([general] bin_dir, default ~/.local/bin) for every CLI in
every installed roommates plugin's bin/. A shim looks up the plugin's current install when it
runs and execs the CLI from there, so services and your terminal keep working after a plugin
update moves it to a new folder. A file in bin_dir that isn't a roommates shim is never touched.

  roommates link --dry-run
  roommates link
  roommates link --bin-dir ~/bin
  roommates link --remove               delete every roommates shim in bin_dir

Shims for --plugin-dir / --from-checkout plugins point at that folder instead.

{EXIT_CODES}""",
    )
    lk.add_argument("--bin-dir", metavar="DIR", help="where to write the shims (default: [general] bin_dir)")
    lk.add_argument("--dry-run", action="store_true", help="print what would change; change nothing")
    lk.add_argument("--remove", action="store_true", help="remove every roommates shim from bin_dir")

    s = sub.add_parser(
        "services",
        parents=[common],
        formatter_class=fmt,
        help="list, install, uninstall or check background services",
        description=f"""\
Each plugin can offer services in services/*.json: daemons (kept running) and timers (run every
N seconds). `install` turns them into systemd user units on Linux and WSL
(~/.config/systemd/user) or launchd agents on macOS (~/Library/LaunchAgents) that call the shims
in bin_dir, never a versioned plugin folder. Nothing is installed unless you name it.

  roommates services list
  roommates services install mem-watch --dry-run      show the files and commands
  roommates services install mem-watch worktree-sweep
  roommates services install --all
  roommates services status
  roommates services uninstall --all                  everything roommates installed

A service with instances_from (e.g. one Postgres MCP server per [[dev.databases]] entry) becomes
a systemd template unit with one instance per entry, or one launchd agent per entry.
WSL needs systemd turned on; `install` says how when it isn't.

{EXIT_CODES}""",
    )
    ssub = s.add_subparsers(dest="action", metavar="ACTION")
    sl = ssub.add_parser("list", parents=[common], help="services the installed plugins offer")
    sl.add_argument("--json", action="store_true")
    for name, helptext in (("install", "install and start services"), ("uninstall", "stop and remove services")):
        x = ssub.add_parser(name, parents=[common], help=helptext)
        x.add_argument("names", nargs="*", metavar="NAME", help="service name, e.g. mem-watch or roommates-mem-watch")
        x.add_argument("--all", action="store_true", help="every service" + (" offered" if name == "install" else " roommates installed"))
        x.add_argument("--dry-run", action="store_true", help="print the files and commands; change nothing")
    st = ssub.add_parser("status", parents=[common], help="installed / enabled / running, per service")
    st.add_argument("--json", action="store_true")
    st.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)  # status changes nothing anyway

    sub.add_parser("version", parents=[common], help="print the version")
    return ap


def _plugins(args) -> list:
    try:
        return cp.discover(args.plugin_dir, args.from_checkout)
    except ValueError as e:
        rc.die(str(e))
    return []


def _cfg(strict: bool = True) -> dict:
    try:
        return rc.load_config()
    except (rc.TomlError, OSError, UnicodeDecodeError) as e:
        if strict:
            rc.die(f"{cp.contract(rc.config_path())} doesn't parse: {e} (roommates config validate)")
        return {}


def cmd_doctor(args) -> int:
    plugins = _plugins(args)
    only = None
    if args.plugin:
        only = cp.full(args.plugin)
        if only not in {p.name for p in plugins}:
            rc.die(f"{only} isn't installed; installed: {', '.join(p.name for p in plugins)}")
    report = core_doctor.doctor(plugins, only, args.timeout)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("\n".join(core_doctor.render(report)))
    return 1 if report["summary"]["fail"] else 0


def cmd_config(args, ap) -> int:
    path = rc.config_path()
    if args.action == "path":
        print(path)
        return 0
    if args.action is None:
        ap.parse_args(["config", "--help"])
    plugins = _plugins(args)
    sch, problems = core_config.schema(plugins)
    for p in problems:
        print(f"warning: {p}", file=sys.stderr)
    if args.action == "init":
        try:
            lines = core_config.init(plugins, path, args.force, args.dry_run)
        except FileExistsError as e:
            rc.die(str(e))
        except rc.TomlError as e:
            rc.die(f"the stitched examples don't parse ({e}); a plugin's config.example.toml is broken")
        print("\n".join(lines))
        return 0
    if args.action == "show":
        print("\n".join(core_config.show(_cfg(), sch, path)))
        return 0
    if args.action == "validate":
        return _validate(args.file or path, sch)
    if args.action == "edit":
        if not os.path.exists(path):
            print("\n".join(core_config.init(plugins, path)))
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ("vi" if rc.which("vi") else "nano")
        try:
            subprocess.run(shlex.split(editor) + [path], check=False)
        except OSError as e:
            rc.die(f"can't start {editor!r}: {e} (set $EDITOR)")
        return _validate(path, sch)
    return 2


def _validate(path: str, sch) -> int:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        rc.die(f"can't read {cp.contract(path)}: {e.strerror or e}")
    errors, warnings, _, notes = core_config.validate_text(text, sch)
    for n in notes:
        print(f"note {n}")
    for w in warnings:
        print(f"warn {w}")
    for e in errors:
        print(f"error {e}")
    if errors:
        print(f"{cp.contract(path)}: {len(errors)} error(s)")
        return 1
    print(f"{cp.contract(path)}: valid" + (f", {len(warnings)} warning(s)" if warnings else ""))
    return 0


def cmd_link(args) -> int:
    cfg = _cfg()
    try:
        d = core_shims.bin_dir(cfg, args.bin_dir)
    except ValueError as e:
        rc.die(str(e))
    if args.remove:
        lines = core_shims.unlink_all(d, args.dry_run)
        print("\n".join(lines) if lines else f"no roommates shims in {cp.contract(d)}")
        return 0
    lines, problems = core_shims.link(_plugins(args), d, args.dry_run)
    print("\n".join(lines))
    for p in problems:
        print(p, file=sys.stderr)
    if not core_shims.on_path(d):
        shown = cp.contract(d)
        export = "$HOME" + shown[1:] if shown.startswith("~") else shown
        print(f"note: {shown} is not on your PATH. Add it to use these in your terminal, e.g.")
        print(f'  export PATH="{export}:$PATH"')
    return 1 if any(p.startswith("skip ") and "isn't a roommates shim" in p for p in problems) else 0


def cmd_services(args, ap) -> int:
    if args.action is None:
        ap.parse_args(["services", "--help"])
    plugins = _plugins(args)
    services, problems = core_services.load(plugins)
    for p in problems:
        print(f"warning: {p}", file=sys.stderr)
    cfg = _cfg()
    if args.action == "list":
        return _services_list(services, cfg, args.json)
    mgr = core_services.manager()
    note = None
    if mgr.startswith("no:"):
        # Without systemd, a dry run still shows the units it would write (the setup skill shows
        # them before asking), and `uninstall --all` with nothing installed has nothing to do.
        linux = rc.platform_name() in ("linux", "wsl")
        nothing_installed = args.action == "uninstall" and args.all and not core_services.installed_names("systemd")
        if not (linux and args.action in ("install", "uninstall") and (args.dry_run or nothing_installed)):
            rc.die(mgr[3:])
        note, mgr = mgr[3:], "systemd"
    if args.action == "status":
        rows = core_services.status(services, cfg, mgr)
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        if not rows:
            print("no services offered or installed")
            return 0
        print(f"{'SERVICE':<40} {'KIND':<7} {'INSTALLED':<10} {'ENABLED':<8} ACTIVE")
        yn = {True: "yes", False: "no", None: "?"}
        for r in rows:
            gone = "" if r["plugin"] else "  (its plugin is gone)"
            en = yn[r["enabled"]] if r["installed"] else "-"
            ac = yn[r["active"]] if r["installed"] else "-"
            print(f"{r['unit']:<40} {r['kind']:<7} {yn[r['installed']]:<10} {en:<8} {ac}{gone}")
        return 0
    if not args.names and not args.all:
        rc.die(f"name the services to {args.action} (roommates services list), or pass --all")
    try:
        bin_dir = core_shims.bin_dir(cfg)
        if args.action == "install":
            chosen = services if args.all else core_services.select(services, args.names)
            plan = core_services.plan_install(chosen, cfg, bin_dir, core_services.service_path(bin_dir), mgr)
        else:
            on_disk = core_services.installed_names(mgr)
            if args.all:
                names = on_disk
            else:
                names = []
                for n in args.names:
                    full = n if n.startswith("roommates-") else f"roommates-{n}"
                    if full not in on_disk:
                        rc.die(f"{full} isn't installed (roommates services status)")
                    names.append(full)
            plan = core_services.plan_uninstall(names, mgr)
    except ValueError as e:
        rc.die(str(e))
    for n in plan.notes:
        print(n)
    if not plan.writes and not plan.deletes and not plan.cmds:
        print("nothing to do")
        if note:
            print(f"note: {note}")
        return 0
    if args.dry_run:
        print("\n".join(plan.show()))
        if note:
            print(f"note: {note}")
        return 0
    lines, ok = plan.apply()
    print("\n".join(lines))
    if not ok:
        print(f"roommates: {args.action} stopped at the failed command above", file=sys.stderr)
    return 0 if ok else 1


def _services_list(services: list, cfg: dict, as_json: bool) -> int:
    plat = rc.platform_name()
    rows = []
    for s in services:
        d = s.as_dict()
        try:
            d["instances"] = s.instances(cfg) if s.instances_from else None
        except ValueError as e:
            d["instances"], d["error"] = [], str(e)
        d["offered_here"] = plat in s.platforms
        rows.append(d)
    if as_json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("the installed roommates plugins offer no services")
        return 0
    for d in rows:
        when = f"every {d['interval_seconds']} s" if d["kind"] == "timer" else "kept running"
        extra = "" if d["offered_here"] else f"  (not offered on {plat})"
        print(f"{d['name']}  [{d['plugin']}]  {d['kind']}, {when}{extra}")
        if d["description"]:
            print(f"    {d['description']}")
        print(f"    runs: {' '.join(d['command'])}")
        if d["instances_from"]:
            inst = ", ".join(d["instances"]) or f"none yet (add [[{d['instances_from']}]] entries)"
            print(f"    one per [[{d['instances_from']}]]: {inst}")
        if d.get("error"):
            print(f"    error: {d['error']}")
    return 0


def main(argv: list | None = None) -> int:
    ap = _parser()
    args = ap.parse_args(argv)
    if args.cmd is None:
        ap.print_help()
        return 2
    if args.cmd == "version":
        print(f"roommates {cp.manifest(cp.SELF).get('version') or rc.VERSION}")
        return 0
    if args.cmd == "doctor":
        return cmd_doctor(args)
    if args.cmd == "config":
        return cmd_config(args, ap)
    if args.cmd == "link":
        return cmd_link(args)
    if args.cmd == "services":
        return cmd_services(args, ap)
    return 2
