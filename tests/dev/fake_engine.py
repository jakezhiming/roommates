"""A stand-in for `docker`, run as a script by the test-pg tests (never imported).

State lives in $FAKE_ENGINE_STATE: {name: {"labels": {...}, "running": bool, "dbs": [...], "argv": [...]}}.
Every call is appended to $FAKE_ENGINE_CALLS as a JSON line. $FAKE_ENGINE_NOT_READY makes
pg_isready fail; $FAKE_ENGINE_FAIL_RUN makes `run` fail; $FAKE_ENGINE_EXITS makes the container
stop at once. `image inspect` reports $FAKE_ENGINE_VOLUMES (JSON, default a postgres <= 17 image's
VOLUME) and fails while $FAKE_ENGINE_NO_IMAGE is set and nothing was pulled.
"""

import json
import os
import sys


def load() -> dict:
    try:
        with open(os.environ["FAKE_ENGINE_STATE"], encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save(state: dict) -> None:
    with open(os.environ["FAKE_ENGINE_STATE"], "w", encoding="utf-8") as fh:
        json.dump(state, fh)


def main(argv: list) -> int:
    with open(os.environ["FAKE_ENGINE_CALLS"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(argv) + "\n")
    state = load()
    verb = argv[0] if argv else ""
    if verb == "info":
        print("fake-1.0")
        return 0
    if verb == "ps":
        want = argv[argv.index("--filter") + 1].split("=", 1)[1]
        for name, c in state.items():
            if want in c["labels"]:
                print(name)
        return 0
    if verb == "image" and argv[1:2] == ["inspect"]:
        if os.environ.get("FAKE_ENGINE_NO_IMAGE") and not os.path.exists(os.environ["FAKE_ENGINE_STATE"] + ".pulled"):
            sys.stderr.write("Error: No such image\n")
            return 1
        print(os.environ.get("FAKE_ENGINE_VOLUMES", '{"/var/lib/postgresql/data":{}}'))
        return 0
    if verb == "pull":
        open(os.environ["FAKE_ENGINE_STATE"] + ".pulled", "w").close()
        return 0
    if verb == "inspect":
        args = argv[1:]
        if args[0] == "-f":
            c = state.get(args[2])
            if not c:
                return 1
            print("true" if c["running"] else "false")
            return 0
        found = [
            {"Name": "/" + n, "State": {"Running": state[n]["running"]}, "Config": {"Labels": state[n]["labels"]}}
            for n in args
            if n in state
        ]
        print(json.dumps(found))
        return 0 if len(found) == len(args) else 1
    if verb == "run":
        if os.environ.get("FAKE_ENGINE_FAIL_RUN"):
            sys.stderr.write("Error: image not found\n")
            return 125
        name = argv[argv.index("--name") + 1]
        labels = {}
        for i, a in enumerate(argv):
            if a == "--label":
                k, _, v = argv[i + 1].partition("=")
                labels[k] = v
        state[name] = {"labels": labels, "running": not os.environ.get("FAKE_ENGINE_EXITS"), "dbs": ["postgres"], "argv": argv}
        save(state)
        print("f" * 64)
        return 0
    if verb == "rm":
        state.pop(argv[-1], None)
        save(state)
        return 0
    if verb == "logs":
        print("fake log line")
        return 0
    if verb == "exec":
        name, tool = argv[1], argv[2]
        c = state.get(name)
        if not c or not c["running"]:
            return 1
        if tool == "pg_isready":
            return 1 if os.environ.get("FAKE_ENGINE_NOT_READY") else 0
        if tool == "createdb":
            c["dbs"].append(argv[-1])
        elif tool == "psql":
            sql = argv[argv.index("-c") + 1]
            if sql.startswith("SELECT 1 FROM pg_database"):
                db = sql.split("'")[1]
                if db in c["dbs"]:
                    print("1")
            elif sql.startswith("DROP DATABASE"):
                db = sql.split('"')[1]
                c["dbs"] = [d for d in c["dbs"] if d != db]
        save(state)
        return 0
    sys.stderr.write(f"fake engine: unsupported {verb}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
