#!/usr/bin/env python3
"""Wall time each roommates-guards hook adds to one tool call.

Runs every hook as hooks.json does (a fresh `python3` process, or `sh` for the write guard's
entry script; the event JSON on stdin) N times
with a throwaway HOME and config, and prints the median per hook. Nothing outside a temp
directory is read or written.

  python3 bench/guards/hook_latency.py          # 20 runs per case
  python3 bench/guards/hook_latency.py -n 50
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HOOKS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "plugins", "roommates-guards", "hooks")
BASH = {"tool_name": "Bash", "tool_input": {"command": "until ! pgrep -f job.py; do sleep 1; done"}}
LS = {"tool_name": "Bash", "tool_input": {"command": "ls -la"}}
AGENT = {"tool_name": "Agent", "tool_input": {"description": "Fix it"}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=20, help="runs per case (default 20)")
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="roommates-bench-")
    try:
        env = dict(os.environ)
        env.pop("ROOMMATES_DISABLE", None)
        for k in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            env[k] = os.path.join(tmp, k.lower())
            os.makedirs(env[k])
        cfg = os.path.join(tmp, "config.toml")
        env["ROOMMATES_CONFIG"] = cfg
        transcript = os.path.join(tmp, "t.jsonl")
        with open(transcript, "w") as fh:
            rec = {"type": "assistant", "message": {"model": "m", "usage": {"input_tokens": 1, "cache_read_input_tokens": 120000}}}
            for _ in range(2000):
                fh.write(json.dumps(rec) + "\n")
        rules = "[hooks]\nwrite-guard = true\n" + "".join(f"[[guards.write.rules]]\nmatch = 'rule{i}\\b'\n" for i in range(10))
        cases = [
            ("self-match-guard, ls", "self_match_guard.py", LS, ""),
            ("self-match-guard, pgrep -f (deny)", "self_match_guard.py", BASH, ""),
            ("write-guard, off (default)", "write_guard.sh", LS, ""),
            ("write-guard, on with 10 rules", "write_guard.sh", LS, rules),
            ("agent-model-nudge, writing helper", "agent_model_nudge.py", AGENT, ""),
            ("context-nudge, 2000-record transcript", "context_nudge.py", {"session_id": "b", "transcript_path": transcript}, ""),
        ]
        print(f"{platform.system()} {platform.machine()}, Python {platform.python_version()}, {args.n} runs per case, median wall time")
        for name, script, event, config in cases:
            with open(cfg, "w") as fh:
                fh.write(config)
            data = json.dumps(event)
            times = []
            for _ in range(args.n):
                t = time.perf_counter()
                cmd = ["sh" if script.endswith(".sh") else sys.executable, os.path.join(HOOKS, script)]
                subprocess.run(cmd, input=data, capture_output=True, text=True, env=env, check=False)
                times.append((time.perf_counter() - t) * 1000)
            print(f"  {name:40s} {statistics.median(times):6.1f} ms")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
