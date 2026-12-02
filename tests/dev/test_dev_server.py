"""dev-server: real child processes (tests/dev/tiny_server.py on free ports), private state dirs."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys


def leases(denv) -> list:
    d = denv.state("dev-servers")
    if not os.path.isdir(d):
        return []
    out = []
    for f in sorted(os.listdir(d)):
        if f.endswith(".json"):
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                out.append(json.load(fh))
    return out


def ls_json(denv, **kw) -> dict:
    r = denv.run("dev-server", "ls", "--json", **kw)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_run_ls_wait_logs_stop(denv, servers, h):
    port = h.free_port()
    p = servers("web", port, args=("--env", "API_URL=http://localhost:1"))
    assert denv.run("dev-server", "wait", str(port), "--timeout", "10").returncode == 0

    data = ls_json(denv)
    [s] = data["servers"]
    assert (s["name"], s["port"], s["session"], s["this_session"], s["listening"]) == ("web", port, h.SESSION[:8], True, True)
    assert s["env"] == {"API_URL": "http://localhost:1"}
    assert "web" in denv.run("dev-server", "ls").stdout

    logs = denv.run("dev-server", "logs", "web", "-n", "5")
    assert logs.returncode == 0 and "GET / " in logs.stdout

    r = denv.run("dev-server", "stop", "web")
    assert r.returncode == 0 and r.stdout.startswith("stopped: web")
    assert p.wait(10) == 128 + signal.SIGTERM or p.returncode is not None
    assert not h.port_open(port)
    assert leases(denv) == []
    assert ls_json(denv)["servers"] == []


def test_port_taken_by_another_session_names_it(denv, servers, h):
    port = h.free_port()
    servers("web", port, session="otherses0000")
    r = denv.run("dev-server", "run", "web", "--port", str(port), "--", "true")
    assert r.returncode == 3
    assert "dev-server 'web' from session otherses" in r.stderr
    assert "Pick another port" in r.stderr


def test_same_name_twice_in_one_session_is_refused(denv, servers, h):
    servers("web", h.free_port())
    r = denv.run("dev-server", "run", "web", "--port", str(h.free_port()), "--", "true")
    assert r.returncode == 3 and "already runs 'web'" in r.stderr


def test_port_taken_by_untracked_process_names_pid(denv, tmp_path, h):
    port = h.free_port()
    proc = subprocess.Popen(
        [sys.executable, h.TINY_SERVER, str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert h.wait_for(lambda: h.port_open(port))
        r = denv.run("dev-server", "run", "web", "--port", str(port), "--", "true")
        assert r.returncode == 3
        assert "not started by dev-server" in r.stderr
        if os.path.exists("/proc/net/tcp") or shutil.which("lsof"):  # /proc on Linux, lsof on macOS
            assert f"pid {proc.pid} (" in r.stderr

        denv.config(f"[dev]\nwatch_ports = [{port}]\n")
        data = ls_json(denv)
        assert data["servers"] == []
        assert [u["port"] for u in data["untracked"]] == [port]
        assert "untracked" in denv.run("dev-server", "ls").stdout

        # Never stopped, however it's asked.
        for args in (("stop",), ("stop", "--all"), ("stop", "--cwd", str(tmp_path))):
            r = denv.run("dev-server", *args)
            assert r.returncode == 0 and "nothing to stop" in r.stdout
        assert proc.poll() is None and h.port_open(port)
    finally:
        proc.kill()
        proc.wait()


def test_stop_cwd_stops_only_servers_under_it(denv, servers, tmp_path, h):
    a, b = tmp_path / "wt-a", tmp_path / "wt-b"
    (a / "sub").mkdir(parents=True)
    b.mkdir()
    pa, pb = h.free_port(), h.free_port()
    ra = servers("a", pa, args=("--cwd", str(a / "sub")), session="sessionA0000")
    servers("b", pb, args=("--cwd", str(b)), session="sessionB0000")
    r = denv.run("dev-server", "stop", "--cwd", str(a), "--dry-run")
    assert "would stop a " in r.stdout and h.port_open(pa)
    r = denv.run("dev-server", "stop", "--cwd", str(a))
    assert r.returncode == 0 and "stopped: a " in r.stdout and "b (" not in r.stdout
    ra.wait(10)
    assert not h.port_open(pa) and h.port_open(pb)
    assert [d["name"] for d in leases(denv)] == ["b"]


def test_stop_without_names_only_touches_this_session(denv, servers, h):
    mine, theirs = h.free_port(), h.free_port()
    servers("mine", mine)
    servers("theirs", theirs, session="sessionB0000")
    r = denv.run("dev-server", "stop")
    assert "stopped: mine" in r.stdout and "theirs" not in r.stdout
    assert h.wait_for(lambda: not h.port_open(mine)) and h.port_open(theirs)
    r = denv.run("dev-server", "stop", "theirs")
    assert r.returncode == 1 and "no server named 'theirs'" in r.stderr
    r = denv.run("dev-server", "stop", "--all", "--dry-run")
    assert "would stop theirs" in r.stdout and h.port_open(theirs)
    r = denv.run("dev-server", "stop", "--all")
    assert "stopped: theirs" in r.stdout


def test_child_env_strips_agent_markers_and_layers_values(denv, tmp_path, h):
    envfile = tmp_path / "app.env"
    envfile.write_text("FROM_FILE=1\nOVERRIDDEN=file\nexport QUOTED='q v'\n")
    dump = tmp_path / "env.json"
    code = f"import json,os; json.dump(dict(os.environ), open({str(dump)!r}, 'w'))"
    extra = {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_PID": "1", "AI_AGENT": "x", "KEEP_ME": "yes"}
    r = denv.run(
        "dev-server", "run", "dumper", "--port", str(h.free_port()), "--env-file", str(envfile),
        "--env-file", str(tmp_path / "missing.env"), "--env", "OVERRIDDEN=cli", "--",
        sys.executable, "-c", code, env=extra,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    assert "missing.env not found, skipped" in r.stderr
    env = json.loads(dump.read_text())
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "AI_AGENT"):
        assert k not in env
    assert env["KEEP_ME"] == "yes" and env["FROM_FILE"] == "1" and env["QUOTED"] == "q v"
    assert env["OVERRIDDEN"] == "cli"
    assert env["PORT"].isdigit()
    assert leases(denv) == []  # the entry went when the child exited

    r = denv.run("dev-server", "run", "dumper", "--port", "1", "--env", "PORT=4321", "--", sys.executable, "-c", code)
    assert r.returncode == 0 and json.loads(dump.read_text())["PORT"] == "4321"


def test_env_file_values_never_recorded(denv, servers, tmp_path, h):
    envfile = tmp_path / "secret.env"
    envfile.write_text("API_TOKEN=very-secret-value\n")
    servers("web", h.free_port(), args=("--env-file", str(envfile)))
    [d] = leases(denv)
    assert "very-secret-value" not in json.dumps(d)
    assert "very-secret-value" not in denv.run("dev-server", "ls", "--json").stdout


def test_child_exit_code_and_registry_cleanup(denv):
    r = denv.run("dev-server", "run", "job", "--", sys.executable, "-c", "print('hello'); raise SystemExit(7)")
    assert r.returncode == 7
    assert "hello" in r.stdout and "job exited (7)" in r.stderr
    assert leases(denv) == []


def test_sigterm_to_runner_stops_the_group(denv, servers, h):
    port = h.free_port()
    p = servers("web", port)
    [d] = leases(denv)
    p.send_signal(signal.SIGTERM)
    assert p.wait(15) == 128 + signal.SIGTERM
    assert h.wait_for(lambda: not h.pid_running(d["pid"]))
    assert leases(denv) == []


def test_server_outlives_a_killed_runner_and_stays_tracked(denv, servers, h):
    port = h.free_port()
    p = servers("web", port)
    [d] = leases(denv)
    p.kill()  # the runner dies without cleaning up; the server keeps going
    p.wait()
    assert h.port_open(port)
    [s] = ls_json(denv)["servers"]
    assert s["pid"] == d["pid"]
    r = denv.run("dev-server", "stop", "web")
    assert "stopped: web" in r.stdout
    assert h.wait_for(lambda: not h.port_open(port))
    assert leases(denv) == []


def test_dead_entries_are_swept(denv, servers, h):
    port = h.free_port()
    p = servers("web", port)
    [d] = leases(denv)
    p.kill()
    p.wait()
    os.killpg(d["pgid"], signal.SIGKILL)
    assert h.wait_for(lambda: not h.pid_running(d["pid"]))
    assert ls_json(denv)["servers"] == []
    assert leases(denv) == []


def test_wait_timeout_tcp_and_http(denv, h):
    port = h.free_port()
    r = denv.run("dev-server", "wait", str(port), "--timeout", "0.5")
    assert r.returncode == 1 and "not up after" in r.stderr

    srv = socket.socket()
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    try:
        assert denv.run("dev-server", "wait", str(port), "--tcp", "--timeout", "2").returncode == 0
    finally:
        srv.close()


def test_project_defaults_from_roommates_toml(denv, tmp_path, h):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    port = h.free_port()
    (repo / ".roommates.toml").write_text(
        f'[dev_server.web]\ncmd = "echo hi from $PORT"\nport = {port}\ncwd = "apps/web"\nenv = {{ MODE = "dev" }}\n'
    )
    r = denv.run("dev-server", "run", "web", "--dry-run", cwd=str(repo))
    assert r.returncode == 0, r.stderr
    assert "would run: /bin/sh -c 'echo hi from $PORT'" in r.stdout
    assert f"cwd {os.path.realpath(repo / 'apps' / 'web')}" in r.stdout
    assert f"MODE=dev PORT={port}" in r.stdout
    assert leases(denv) == []
    r = denv.run("dev-server", "run", "web", cwd=str(repo))
    assert r.returncode == 0 and f"hi from {port}" in r.stdout


def test_usage_errors(denv):
    assert denv.run("dev-server").returncode == 2
    r = denv.run("dev-server", "run", "web")
    assert r.returncode == 2 and "no command" in r.stderr
    r = denv.run("dev-server", "run", "web", "--env", "NOEQUALS", "--", "true")
    assert r.returncode == 2
    r = denv.run("dev-server", "run", "../evil", "--", "true")
    assert r.returncode == 2
    r = denv.run("dev-server", "stop", "a", "--all")
    assert r.returncode == 2
    r = denv.run("dev-server", "logs", "nope")
    assert r.returncode == 1 and "no log" in r.stderr
    assert "exit codes" in denv.run("dev-server", "--help").stdout


def test_bad_config_is_a_clear_error(denv):
    denv.config("[dev\n")
    r = denv.run("dev-server", "ls")
    assert r.returncode == 1 and "bad config" in r.stderr


# --- in-process units -------------------------------------------------------------------------


def test_child_env_order(load_cli, tmp_path):
    ds = load_cli("dev-server")
    f = tmp_path / "e.env"
    f.write_text("A=file\nB=file\n")
    env, removed = ds.child_env({"A": "base", "CLAUDE_CODE_X": "1", "Z": "z"}, ds.DEFAULT_STRIP_ENV, [str(f)], {"B": "cli"}, 3000)
    assert env == {"A": "file", "B": "cli", "Z": "z", "PORT": "3000"}
    assert removed == ["CLAUDE_CODE_X"]


def test_entry_alive_rejects_dead_and_reused_pids(load_cli):
    ds = load_cli("dev-server")
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert not ds.entry_alive({"pid": p.pid, "pgid": p.pid, "pid_start": "1"})
    assert not ds.entry_alive({"pid": os.getpid(), "pgid": os.getpid(), "pid_start": "not-my-start"})
    assert not ds.entry_alive({"pid": 0})


def test_listeners_finds_own_socket(load_cli, h):
    ds = load_cli("dev-server")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        found = ds.listeners(s.getsockname()[1])
        assert found
        if os.path.exists("/proc/net/tcp"):
            assert found[0]["pid"] == os.getpid()
    finally:
        s.close()
    assert ds.listeners(h.free_port()) == []


def test_leftovers_in_the_group_are_stopped_when_the_main_process_exits(denv, h):
    port = h.free_port()
    py = f'"{sys.executable}"'
    probe = f"import socket; socket.create_connection(('127.0.0.1', {port}), 0.2)"
    # Start a server in the background, wait until it listens, then let the main process exit.
    script = f'{py} "{h.TINY_SERVER}" {port} >/dev/null 2>&1 & until {py} -c "{probe}" 2>/dev/null; do sleep 0.1; done'
    r = denv.run("dev-server", "run", "web", "--", "/bin/sh", "-c", script, timeout=30)
    assert r.returncode == 0, r.stderr
    assert h.wait_for(lambda: not h.port_open(port), 5)
    assert leases(denv) == []


def test_bare_stop_outside_a_session_refuses_and_lists(denv, servers, h):
    outside, inside = h.free_port(), h.free_port()
    servers("by-hand", outside, session="")
    servers("agent", inside, session="sessionB0000")
    no_session = {"CLAUDE_CODE_SESSION_ID": ""}

    r = denv.run("dev-server", "stop", env=no_session)
    assert r.returncode == 2
    assert "not in a Claude Code session" in r.stderr
    listed = r.stderr.split("Servers started outside a session:")[1].split("Name them")[0]
    assert "by-hand (pid " in listed and f"port {outside}" in listed and "agent" not in listed
    assert "--cwd DIR or --all" in r.stderr
    assert h.port_open(outside) and h.port_open(inside)

    r = denv.run("dev-server", "stop", "by-hand", env=no_session)
    assert r.returncode == 0 and "stopped: by-hand" in r.stdout
    assert h.wait_for(lambda: not h.port_open(outside)) and h.port_open(inside)

    r = denv.run("dev-server", "stop", env=no_session)
    assert r.returncode == 2 and "No servers were started outside a session" in r.stderr
    r = denv.run("dev-server", "stop", "--all", env=no_session)
    assert r.returncode == 0 and "stopped: agent" in r.stdout


def test_bare_stop_inside_a_session_is_unchanged(denv, servers, h):
    servers("web", h.free_port())
    r = denv.run("dev-server", "stop")
    assert r.returncode == 0 and "stopped: web" in r.stdout


def test_listeners_without_proc_use_lsof(load_cli, monkeypatch, tmp_path, h):
    """macOS-shaped: no /proc socket tables, so owners come from `lsof -F` and `ps`."""
    ds = load_cli("dev-server")
    monkeypatch.setattr(ds, "_listeners_proc", lambda port: None)
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "lsof").write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  *'-d cwd'*) printf 'p4242\\nfcwd\\nn/Users/demo/app\\n' ;;\n"
        "  *-iTCP:5555*) printf 'p4242\\nf7\\np4242\\nf9\\n' ;;\n"  # IPv4 and IPv6 sockets, one process
        "esac\n"
    )
    (fake / "ps").write_text("#!/bin/sh\necho 'node server.js'\n")
    for f in ("lsof", "ps"):
        (fake / f).chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    assert ds.listeners(5555) == [{"pid": 4242, "cmd": "node server.js", "cwd": "/Users/demo/app"}]
    assert ds.listeners(h.free_port()) == []
    assert "pid 4242 (node server.js), cwd /Users/demo/app: not started by dev-server" in ds.owner_text(5555, [])
