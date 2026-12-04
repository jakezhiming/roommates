"""test-pg against a fake engine (tests/dev/fake_engine.py); the real-Docker run is in
test_integration.py."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time

NAME = "roommates-test-pg-sessaaaa"


def port_range(denv, h, width: int = 6) -> int:
    """Configure a test-pg port range that is free right now; returns its first port."""
    for _ in range(50):
        base = h.free_port()
        if base + width < 65000 and all(_free(p) for p in range(base, base + width)):
            denv.config(f"[dev.test_pg]\nport_min = {base}\nport_max = {base + width - 1}\nready_timeout_seconds = 2\n")
            return base
    raise AssertionError("no free port range")


def _free(port: int) -> bool:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def last_line(out: str) -> str:
    return out.strip().splitlines()[-1]


def test_start_creates_labelled_tmpfs_container_and_prints_dsn(denv, fake_engine, h):
    base = port_range(denv, h)
    r = denv.run("test-pg", "start")
    assert r.returncode == 0, r.stderr
    assert last_line(r.stdout) == f"DSN=postgresql://postgres:postgres@127.0.0.1:{base}/test"
    c = fake_engine.containers()[NAME]
    labels = c["labels"]
    assert labels["roommates.test-pg"] == "1"
    assert labels["roommates.test-pg.session"] == h.SESSION
    assert labels["roommates.test-pg.port"] == str(base)
    assert abs(int(labels["roommates.test-pg.created"]) - time.time()) < 60
    argv = " ".join(c["argv"])
    assert f"-p 127.0.0.1:{base}:5432" in argv
    assert "--tmpfs /var/lib/postgresql/data" in argv and "--memory 1g" in argv
    assert "postgres:17-alpine" in argv and "fsync=off" in argv
    assert "test" in c["dbs"]
    with open(denv.state("test-pg", NAME + ".json")) as fh:
        lease = json.load(fh)
    assert lease["port"] == base and lease["db"] == "test"


def test_start_again_reuses_the_container(denv, fake_engine, h):
    port_range(denv, h)
    first = denv.run("test-pg", "start")
    second = denv.run("test-pg", "start")
    assert second.returncode == 0 and "reusing it" in second.stderr
    assert last_line(first.stdout) == last_line(second.stdout)
    assert fake_engine.verbs().count("run") == 1
    assert fake_engine.verbs().count("exec createdb") == 1


def test_fresh_drops_and_recreates(denv, fake_engine, h):
    port_range(denv, h)
    denv.run("test-pg", "start")
    r = denv.run("test-pg", "start", "--fresh", "--db", "other_db")
    assert r.returncode == 0 and last_line(r.stdout).endswith("/other_db")
    sql = [c for c in fake_engine.calls() if c[0] == "exec" and c[2] == "psql"]
    assert any('DROP DATABASE IF EXISTS "other_db"' in " ".join(c) for c in sql)


def test_port_skips_listeners_and_other_containers(denv, fake_engine, h):
    base = port_range(denv, h)
    fake_engine.save(
        {
            "roommates-test-pg-other": {
                "labels": {
                    "roommates.test-pg": "1",
                    "roommates.test-pg.port": str(base),
                    "roommates.test-pg.created": str(int(time.time())),
                },
                "running": True,
                "dbs": [],
                "argv": [],
            }
        }
    )
    busy = socket.socket()
    busy.bind(("127.0.0.1", base + 1))
    busy.listen(1)
    try:
        r = denv.run("test-pg", "start")
    finally:
        busy.close()
    assert r.returncode == 0, r.stderr
    assert f":{base + 2}/" in last_line(r.stdout)


def test_no_free_port(denv, fake_engine, h):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    denv.config(f"[dev.test_pg]\nport_min = {port}\nport_max = {port}\n")
    try:
        r = denv.run("test-pg", "start")
    finally:
        s.close()
    assert r.returncode == 1 and "no free port" in r.stderr


def test_migrate_runs_from_project_root_with_pg_env(denv, fake_engine, h, tmp_path):
    base = port_range(denv, h)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    out = tmp_path / "migrate.json"
    keys = ("DATABASE_URL", "PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE")
    code = f"import json,os; d={{k: os.environ[k] for k in {keys!r}}}; d['cwd']=os.getcwd(); json.dump(d, open({str(out)!r}, 'w'))"
    (repo / ".roommates.toml").write_text(
        f'[test_pg]\nmigrate = {json.dumps(sys.executable + " -c " + json.dumps(code))}\ndb = "app_test"\n'
    )
    r = denv.run("test-pg", "start", cwd=str(repo / "src"))
    assert r.returncode == 0, r.stderr
    got = json.loads(out.read_text())
    assert got["cwd"] == str(repo)
    assert got["DATABASE_URL"] == f"postgresql://postgres:postgres@127.0.0.1:{base}/app_test"
    assert (got["PGHOST"], got["PGPORT"], got["PGUSER"], got["PGPASSWORD"], got["PGDATABASE"]) == (
        "127.0.0.1",
        str(base),
        "postgres",
        "postgres",
        "app_test",
    )
    assert "migrated in" in r.stderr


def test_migrate_failure_exits_1(denv, fake_engine, h):
    port_range(denv, h)
    r = denv.run("test-pg", "start", "--migrate", "exit 4")
    assert r.returncode == 1 and "migration failed with exit code 4" in r.stderr
    assert not r.stdout.strip().startswith("DSN=")


def test_reaps_old_containers_and_ended_sessions(denv, fake_engine, h):
    port_range(denv, h)
    old = {"roommates.test-pg": "1", "roommates.test-pg.port": "1", "roommates.test-pg.created": str(int(time.time() - 13 * 3600))}
    young = dict(old, **{"roommates.test-pg.created": str(int(time.time()))})
    fake_engine.save(
        {
            "roommates-test-pg-old": {"labels": old, "running": True, "dbs": [], "argv": []},
            "roommates-test-pg-ended": {"labels": young, "running": True, "dbs": [], "argv": []},
            "roommates-test-pg-alive": {"labels": young, "running": True, "dbs": [], "argv": []},
        }
    )
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    state = denv.state("test-pg")
    os.makedirs(state, exist_ok=True)
    for name, pid in (("roommates-test-pg-ended", dead.pid), ("roommates-test-pg-alive", os.getpid())):
        with open(os.path.join(state, name + ".json"), "w") as fh:
            json.dump({"key": name, "container": name, "pid": pid, "pid_start": "x" if pid == dead.pid else None}, fh)
    r = denv.run("test-pg", "start")
    assert r.returncode == 0, r.stderr
    left = set(fake_engine.containers())
    assert left == {NAME, "roommates-test-pg-alive"}
    assert "older than 12 h" in r.stderr and "session has ended" in r.stderr


def test_dsn_ls_stop(denv, fake_engine, h):
    base = port_range(denv, h)
    r = denv.run("test-pg", "dsn")
    assert r.returncode == 1 and "not running" in r.stderr
    assert denv.run("test-pg", "ls").stdout.strip() == "no test-pg containers"
    denv.run("test-pg", "start", "--db", "app")
    assert denv.run("test-pg", "dsn").stdout.strip() == f"postgresql://postgres:postgres@127.0.0.1:{base}/app"
    [row] = json.loads(denv.run("test-pg", "ls", "--json").stdout)
    assert (row["name"], row["port"], row["db"], row["running"], row["this_session"]) == (NAME, base, "app", True, True)
    assert NAME in denv.run("test-pg", "ls").stdout

    r = denv.run("test-pg", "stop", "--dry-run")
    assert f"would run: fake-docker rm -f {NAME}" in r.stdout and NAME in fake_engine.containers()
    r = denv.run("test-pg", "stop")
    assert r.returncode == 0 and f"removed {NAME}" in r.stdout
    assert fake_engine.containers() == {} and not os.path.exists(denv.state("test-pg", NAME + ".json"))
    assert "is not running" in denv.run("test-pg", "stop").stdout


def test_named_and_stop_all(denv, fake_engine, h):
    port_range(denv, h)
    denv.run("test-pg", "start", "--name", "billing")
    denv.run("test-pg", "start")
    assert set(fake_engine.containers()) == {NAME, "roommates-test-pg-billing"}
    assert denv.run("test-pg", "dsn", "--name", "billing").returncode == 0
    r = denv.run("test-pg", "stop", "--all", "--dry-run")
    assert r.stdout.count("would run: fake-docker rm -f") == 2 and "removed" not in r.stdout
    r = denv.run("test-pg", "stop", "--all")
    assert r.stdout.count("removed") == 2 and fake_engine.containers() == {}
    for extra in ((), ("--dry-run",)):
        r = denv.run("test-pg", "stop", "--all", *extra)
        assert r.returncode == 0 and r.stdout.strip() == "no test-pg containers to stop"


def test_dry_run_changes_nothing(denv, fake_engine, h):
    port_range(denv, h)
    r = denv.run("test-pg", "start", "--dry-run", "--migrate", "echo hi")
    assert r.returncode == 0
    assert "would run: fake-docker run -d" in r.stdout and "would migrate: echo hi" in r.stdout
    # It says what it would do, never that it happened.
    assert "test-pg: would start roommates-test-pg-" in r.stderr and "ready" not in r.stderr
    assert "DSN=" not in r.stdout and "would be ready at: postgresql://postgres:postgres@127.0.0.1:" in r.stdout
    assert fake_engine.containers() == {}
    assert set(fake_engine.verbs()) <= {"ps", "image"}  # read-only: listing, the image's volumes
    assert not os.path.exists(denv.state("test-pg", NAME + ".json"))


def test_not_ready_shows_logs(denv, fake_engine, h):
    port_range(denv, h)
    r = denv.run("test-pg", "start", env={"FAKE_ENGINE_NOT_READY": "1"})
    assert r.returncode == 1 and "did not become ready" in r.stderr and "fake log line" in r.stderr


def test_container_that_exits_says_so(denv, fake_engine, h):
    port_range(denv, h)
    r = denv.run("test-pg", "start", env={"FAKE_ENGINE_EXITS": "1"})
    assert r.returncode == 1 and "exited before it was ready" in r.stderr and "fake log line" in r.stderr
    assert "within" not in r.stderr


def test_tmpfs_follows_the_image_volumes(denv, fake_engine, h):
    # postgres 18+ images declare /var/lib/postgresql and refuse to start with .../data mounted.
    port_range(denv, h)
    r = denv.run("test-pg", "start", env={"FAKE_ENGINE_VOLUMES": '{"/var/lib/postgresql":{}}'})
    assert r.returncode == 0, r.stderr
    argv = fake_engine.containers()[NAME]["argv"]
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--tmpfs"]
    assert mounts == ["/var/lib/postgresql"]


def test_missing_image_is_pulled_before_reading_its_volumes(denv, fake_engine, h):
    port_range(denv, h)
    r = denv.run("test-pg", "start", env={"FAKE_ENGINE_NO_IMAGE": "1"})
    assert r.returncode == 0, r.stderr
    verbs = fake_engine.verbs()
    assert verbs.index("pull") < verbs.index("run")
    argv = fake_engine.containers()[NAME]["argv"]
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--tmpfs"] == ["/var/lib/postgresql", "/var/lib/postgresql/data"]


def test_engine_failure_is_one_line(denv, fake_engine, h):
    port_range(denv, h)
    r = denv.run("test-pg", "start", env={"FAKE_ENGINE_FAIL_RUN": "1"})
    assert r.returncode == 1 and "fake-docker run failed" in r.stderr


def test_no_engine_installed(denv, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    r = denv.run("test-pg", "ls", env={"PATH": str(empty)})
    assert r.returncode == 1 and "neither docker nor podman" in r.stderr
    denv.config('[dev.test_pg]\nengine = "podman"\n')
    r = denv.run("test-pg", "ls", env={"PATH": str(empty)})
    assert r.returncode == 1 and "'podman' not found" in r.stderr


def test_usage_errors(denv, fake_engine):
    assert denv.run("test-pg").returncode == 2
    assert denv.run("test-pg", "start", "--db", "bad-name;").returncode == 2
    assert denv.run("test-pg", "stop", "--name", "x", "--all").returncode == 2
    denv.config("[dev.test_pg]\nport_min = 10\nport_max = 5\n")
    r = denv.run("test-pg", "ls")
    assert r.returncode == 1 and "port range" in r.stderr
    assert "exit codes" in denv.run("test-pg", "--help").stdout


def test_bare_stop_outside_a_session_refuses_and_lists(denv, fake_engine, h):
    port_range(denv, h)
    no_session = {"CLAUDE_CODE_SESSION_ID": ""}
    assert denv.run("test-pg", "start", env=no_session).returncode == 0
    denv.run("test-pg", "start")  # one from a session, which must not be listed
    assert set(fake_engine.containers()) == {"roommates-test-pg-manual", NAME}

    r = denv.run("test-pg", "stop", env=no_session)
    assert r.returncode == 2 and "not in a Claude Code session" in r.stderr
    assert "  roommates-test-pg-manual\n" in r.stderr and NAME not in r.stderr
    assert "--name N" in r.stderr and "--all" in r.stderr
    assert set(fake_engine.containers()) == {"roommates-test-pg-manual", NAME}
    assert "rm" not in fake_engine.verbs()

    r = denv.run("test-pg", "stop", "--name", "manual", env=no_session)
    assert r.returncode == 0 and "removed roommates-test-pg-manual" in r.stdout
    r = denv.run("test-pg", "stop", "--all", env=no_session)
    assert r.returncode == 0 and f"removed {NAME}" in r.stdout


def test_bare_stop_inside_a_session_is_unchanged(denv, fake_engine, h):
    port_range(denv, h)
    denv.run("test-pg", "start")
    r = denv.run("test-pg", "stop")
    assert r.returncode == 0 and f"removed {NAME}" in r.stdout


# --- memory kills: the data and WAL live in RAM, inside the container's memory cap -------------


def set_oom(fake_engine, name: str = NAME, **fields) -> None:
    state = fake_engine.containers()
    state[name].update(fields)
    fake_engine.save(state)


def cgroup_reads(fake_engine) -> int:
    return fake_engine.verbs().count("exec cat")


def test_start_caps_the_wal_and_takes_the_project_memory(denv, fake_engine, h, tmp_path):
    port_range(denv, h)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".roommates.toml").write_text('[test_pg]\nmemory = "4g"\n')
    assert denv.run("test-pg", "start", cwd=str(repo)).returncode == 0
    argv = " ".join(fake_engine.containers()[NAME]["argv"])
    assert "--memory 4g" in argv and "-c max_wal_size=128MB -c min_wal_size=32MB" in argv


def test_ls_shows_memory_kills_v2_and_v1(denv, fake_engine, h):
    port_range(denv, h)
    denv.run("test-pg", "start")
    denv.run("test-pg", "start", "--name", "old")
    set_oom(fake_engine, oom_kills=2, oom_killed=True)
    set_oom(fake_engine, "roommates-test-pg-old", oom_kills=1, cgroup="v1")
    before = cgroup_reads(fake_engine)
    r = denv.run("test-pg", "ls")
    assert r.returncode == 0, r.stderr
    assert cgroup_reads(fake_engine) - before == 2  # one read per running container
    row = next(ln for ln in r.stdout.splitlines() if ln.startswith(NAME))
    assert row.endswith("running, 2 killed for memory")
    assert "outgrew its memory cap" in r.stderr and "[dev.test_pg] memory" in r.stderr
    rows = {x["name"]: x for x in json.loads(denv.run("test-pg", "ls", "--json").stdout)}
    assert (rows[NAME]["oom_kills"], rows[NAME]["oom_killed"], rows[NAME]["memory"]) == (2, True, "1g")
    assert rows["roommates-test-pg-old"]["oom_kills"] == 1


def test_no_kills_and_unreadable_cgroups_stay_quiet(denv, fake_engine, h):
    port_range(denv, h)
    denv.run("test-pg", "start")
    for fields, want in (({"oom_kills": 0}, 0), ({"oom_kills": None}, None), ({"oom_kills": 3, "exec_fails": True}, None)):
        set_oom(fake_engine, **fields)
        r = denv.run("test-pg", "ls")
        assert r.returncode == 0 and r.stderr == "" and r.stdout.splitlines()[-1].endswith(" running")
        [row] = json.loads(denv.run("test-pg", "ls", "--json").stdout)
        assert row["oom_kills"] == want and row["oom_killed"] is False
        d = denv.run("test-pg", "dsn")
        assert d.returncode == 0 and d.stderr == "" and d.stdout.startswith("postgresql://")
    set_oom(fake_engine, oom_kills=None, exec_fails=False)
    r = denv.run("test-pg", "start")
    assert r.returncode == 0 and "memory" not in r.stderr


def test_dsn_and_reusing_start_warn_once_each(denv, fake_engine, h):
    port_range(denv, h)
    denv.run("test-pg", "start")
    set_oom(fake_engine, oom_kills=2, oom_killed=True)
    before = cgroup_reads(fake_engine)
    r = denv.run("test-pg", "dsn")
    assert r.returncode == 0 and r.stdout.startswith("postgresql://") and "\n" not in r.stdout.strip()
    assert cgroup_reads(fake_engine) - before == 1
    assert f"postgres in {NAME} was killed for memory 2 times (cap 1g)" in r.stderr
    assert "server closed the connection unexpectedly" in r.stderr and "test-pg stop and start again" in r.stderr
    r = denv.run("test-pg", "start")
    assert r.returncode == 0 and "reusing it" in r.stderr and "killed for memory 2 times" in r.stderr
    assert r.stderr.count("killed for memory") == 1
    set_oom(fake_engine, oom_kills=1)
    assert "killed for memory once" in denv.run("test-pg", "dsn").stderr


def test_engine_flag_alone_still_warns(denv, fake_engine, h):
    # The cgroup can't be read, but the engine saw a kill (Docker sets OOMKilled for any of them).
    port_range(denv, h)
    denv.run("test-pg", "start")
    set_oom(fake_engine, oom_killed=True)
    r = denv.run("test-pg", "dsn")
    assert r.returncode == 0 and f"a process in {NAME} was killed for memory (cap 1g)" in r.stderr
    assert denv.run("test-pg", "ls").stdout.splitlines()[-1].endswith("running, killed for memory")


def test_start_replaces_a_container_stopped_for_memory(denv, fake_engine, h):
    port_range(denv, h)
    denv.run("test-pg", "start")
    set_oom(fake_engine, running=False, oom_killed=True)
    assert denv.run("test-pg", "ls").stdout.splitlines()[-1].endswith("stopped, killed for memory")
    before = cgroup_reads(fake_engine)
    r = denv.run("test-pg", "start")
    assert r.returncode == 0, r.stderr
    assert f"{NAME} was stopped by the kernel for memory (cap 1g)" in r.stderr and "starting a new one" in r.stderr
    assert cgroup_reads(fake_engine) == before  # nothing to read in a stopped container
    assert fake_engine.containers()[NAME]["running"]


def test_container_killed_for_memory_before_ready(denv, fake_engine, h):
    port_range(denv, h)
    r = denv.run("test-pg", "start", env={"FAKE_ENGINE_EXITS": "oom"})
    assert r.returncode == 1 and "was killed for memory before it was ready" in r.stderr
