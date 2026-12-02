"""Every `ps` call that reads command lines must ask for unlimited width (`ww`).

Without it, procps cuts each line to $COLUMNS (CI sets it), so a flag or a path at the end of a
long command line silently disappears: browser-up couldn't see Chrome's flags, and worktree-sweep
could miss a process using a worktree.
"""

import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PS_CALL = re.compile(r'\[\s*"ps"\s*,([^\]]*)\]')


def sources():
    pats = ["common/*.py", "plugins/*/bin/*", "plugins/*/hooks/*.py", "plugins/*/*/*.py", "plugins/*/doctor.py", "tests/*/*.py"]
    for pat in pats:
        for f in glob.glob(os.path.join(ROOT, pat)):
            if os.path.isfile(f) and "/lib/" not in f:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    yield os.path.relpath(f, ROOT), fh.read()


def test_ps_calls_that_read_command_lines_ask_for_full_width():
    bad = []
    for rel, text in sources():
        for m in PS_CALL.finditer(text):
            args = m.group(1)
            if re.search(r"(command|args)=", args) and "ww" not in args:
                bad.append(f"{rel}: [ps,{args.strip()}]")
    assert not bad, "add ww to these ps calls:\n" + "\n".join(bad)
