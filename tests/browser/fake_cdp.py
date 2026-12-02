#!/usr/bin/env python3
"""A stand-in for browser/cdp.mjs, used by the Python tests through $ROOMMATES_BROWSER_CDP_HELPER.

It keeps a pretend Chrome in the JSON file named by $FAKE_CDP_STATE:
    {"up": true, "browser": "b1", "next": 1, "pages": [{"target", "window", "url", "title"}], "calls": [...]}
and answers the same commands with the same JSON and exit codes (3 = Chrome not answering).
"""

import json
import os
import sys


def main() -> int:
    path = os.environ["FAKE_CDP_STATE"]
    with open(path, encoding="utf-8") as fh:
        st = json.load(fh)
    args = sys.argv[1:]
    if args[:1] == ["--cdp"]:
        args = args[2:]
    st.setdefault("calls", []).append(args)
    opts = {args[i][2:]: args[i + 1] for i in range(1, len(args) - 1) if args[i].startswith("--")}
    cmd = args[0] if args else ""

    def save():
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh)
        os.replace(tmp, path)

    if not st.get("up", True):
        save()
        sys.stderr.write("cdp.mjs: Chrome isn't answering on http://localhost:0 (ECONNREFUSED)\n")
        return 3
    if st.get("fail") == cmd:
        save()
        sys.stderr.write(f"cdp.mjs: {cmd}: simulated failure\n")
        return 1
    pages = st.setdefault("pages", [])
    if cmd == "version":
        out = {"browser": st["browser"], "product": "FakeChrome/1"}
    elif cmd == "pages":
        out = {"browser": st["browser"], "pages": pages}
    elif cmd == "open":
        n = st.get("next", 1)
        st["next"] = n + 1
        page = {"target": f"T{n}", "window": 100 + n, "url": "data:text/html,marker", "title": opts["title"]}
        pages.append(page)
        out = {"browser": st["browser"], "target": page["target"], "window": page["window"]}
    elif cmd == "close-window":
        win = int(opts["window"])
        mine = [p for p in pages if p["window"] == win]
        windows = {p["window"] for p in pages}
        if mine and len(windows) <= 1:
            mine[0]["url"] = "about:blank"
            st["pages"] = [p for p in pages if p not in mine[1:]]
            out = {"closed": len(mine) - 1, "blanked": True}
        else:
            st["pages"] = [p for p in pages if p["window"] != win]
            out = {"closed": len(mine), "blanked": False}
    elif cmd == "retitle":
        for p in pages:
            if p["target"] == opts["target"]:
                p["title"] = opts["title"]
        out = {"target": opts["target"]}
    else:
        save()
        sys.stderr.write(f"cdp.mjs: unknown command: {cmd}\n")
        return 2
    save()
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
