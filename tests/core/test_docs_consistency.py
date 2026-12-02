"""What the docs and skills tell people to type matches what the plugins accept."""

from __future__ import annotations

import glob
import os
import re

import core_config as cc
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEXT = sorted(
    glob.glob(os.path.join(ROOT, "docs", "**", "*.md"), recursive=True)
    + glob.glob(os.path.join(ROOT, "plugins", "*", "skills", "*", "SKILL.md"))
    + glob.glob(os.path.join(ROOT, "plugins", "*", "doctor.py"))
    + glob.glob(os.path.join(ROOT, "*.md"))
)


def lines():
    for f in TEXT:
        with open(f, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                yield f"{os.path.relpath(f, ROOT)}:{n}", line


def real_hook_names() -> set:
    names = set()
    for f in glob.glob(os.path.join(ROOT, "plugins", "*", "hooks", "*.py")):
        with open(f, encoding="utf-8") as fh:
            names.update(re.findall(r'^NAME = "([a-z-]+)"', fh.read(), re.M))
    return names


def test_services_install_always_names_what_to_install():
    """`roommates services install` with no names or --all only prints an error."""
    bad = [
        where
        for where, line in lines()
        for m in re.finditer(r"roommates services install([^`\n#]*)", line)
        if not re.search(r"[a-z<]", m.group(1))
    ]
    assert bad == []


def test_node_version_is_22_everywhere():
    """The browser module needs Node 22+ (the built-in WebSocket)."""
    bad = [where for where, line in lines() if re.search(r"\bNode(?:\.js)? ?(?:≥|>=)? ?(1\d|20|21)\b\+?", line)]
    assert bad == []


def test_hook_names_match_the_hooks():
    real = real_hook_names()
    assert real == set(cc.HOOK_OWNERS)  # core's map of which plugin owns which switch
    off = set()
    for where, line in lines():
        for m in re.finditer(r"ROOMMATES_DISABLE=([a-z,-]+)", line):
            off |= {(where, h) for h in m.group(1).split(",") if h and h != "all"}
        for m in re.finditer(r"`\[hooks\] ([a-z-]+)", line):
            off.add((where, m.group(1)))
    assert sorted((w, h) for w, h in off if h not in real) == []


@pytest.mark.parametrize("f", sorted(glob.glob(os.path.join(ROOT, "plugins", "*", "config.example.toml"))))
def test_example_hook_switches_are_real_hooks(f):
    sch = cc.Schema()
    with open(f, encoding="utf-8") as fh:
        sch.add_example(fh.read())
    switches = {k[6:] for k in sch.known if k.startswith("hooks.")}
    assert switches <= real_hook_names()
