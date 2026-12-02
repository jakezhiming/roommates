"""Tests for scripts/check-links."""

from __future__ import annotations

import http.server
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "check-links")


def _load():
    loader = importlib.machinery.SourceFileLoader("check_links", SCRIPT)
    spec = importlib.util.spec_from_loader("check_links", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cl = _load()


def write(base, rel, text):
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def check(tmp_path, external=False):
    return cl.run([str(tmp_path)], str(tmp_path), external=external)


@pytest.mark.parametrize(
    "heading, slug",
    [
        ("Kill switches and failure modes", "kill-switches-and-failure-modes"),
        ("Browser (`roommates-browser`) — the headline", "browser-roommates-browser--the-headline"),
        ("Why `pgrep -f` matches itself", "why-pgrep--f-matches-itself"),
        ("Hello _World_ and my_var", "hello-world-and-my_var"),
        ("**Bold** move", "bold-move"),
        ("[Linked](other.md) heading", "linked-heading"),
        ("C++ & Rust!", "c--rust"),
        ("Ünïcode heading", "ünïcode-heading"),
        ("  trailing spaces  ", "trailing-spaces"),
    ],
)
def test_slugify_matches_github(heading, slug):
    assert cl.slugify(heading) == slug


def test_clean_tree_passes(tmp_path):
    write(tmp_path, "docs/guide.md", "# Guide\n\n## Setup steps\n\nSee [below](#setup-steps) and [readme](../README.md#top-level).\n")
    write(tmp_path, "README.md", "# Top level\n\n![logo](docs/logo.png)\n[guide](docs/guide.md)\n[root](/docs/guide.md#guide)\n")
    write(tmp_path, "docs/logo.png", "")
    assert check(tmp_path) == []


def test_missing_file_is_reported_with_line(tmp_path):
    write(tmp_path, "README.md", "# Title\n\nline two\n[gone](docs/missing.md)\n")
    assert check(tmp_path) == ["README.md:4: docs/missing.md: no such file docs/missing.md"]


def test_missing_anchor_in_same_and_other_file(tmp_path):
    write(tmp_path, "a.md", "# A\n\n[self](#nope)\n[other](b.md#also-nope)\n[ok](b.md#real-one)\n")
    write(tmp_path, "b.md", "# B\n\n## Real one\n")
    assert check(tmp_path) == [
        "a.md:3: #nope: no heading #nope in this file",
        "a.md:4: b.md#also-nope: no heading #also-nope in b.md",
    ]


def test_duplicate_headings_get_numbered(tmp_path):
    write(tmp_path, "a.md", "# Notes\n\n## Example\n\n## Example\n\n[first](#example) [second](#example-1) [third](#example-2)\n")
    assert check(tmp_path) == ["a.md:7: #example-2: no heading #example-2 in this file"]


def test_setext_headings_and_html_ids(tmp_path):
    write(
        tmp_path,
        "a.md",
        'Big title\n=========\n\nSmaller\n-------\n\n<a id="custom-spot"></a>\n\n[a](#big-title) [b](#smaller) [c](#custom-spot)\n',
    )
    assert check(tmp_path) == []


def test_links_in_code_are_ignored(tmp_path):
    text = "# T\n\n```md\n[broken](nowhere.md)\n```\n\n~~~\n[also](gone.md)\n~~~\n\nInline `[x](missing.md)` too.\n"
    write(tmp_path, "a.md", text)
    assert check(tmp_path) == []


def test_headings_inside_code_blocks_are_not_anchors(tmp_path):
    write(tmp_path, "a.md", "# T\n\n```\n# not a heading\n```\n\n[x](#not-a-heading)\n")
    assert check(tmp_path) == ["a.md:7: #not-a-heading: no heading #not-a-heading in this file"]


def test_reference_definitions_html_links_and_angle_brackets(tmp_path):
    text = (
        '# T\n\n[ref]: missing-ref.md\n<a href="missing-a.md">x</a>\n<img src="missing.png">\n[spaced](<my file.md>)\n[enc](my%20file.md)\n'
    )
    write(tmp_path, "a.md", text)
    write(tmp_path, "my file.md", "# M\n")
    assert check(tmp_path) == [
        "a.md:3: missing-ref.md: no such file missing-ref.md",
        "a.md:4: missing-a.md: no such file missing-a.md",
        "a.md:5: missing.png: no such file missing.png",
    ]


def test_links_with_titles_and_directories(tmp_path):
    write(tmp_path, "docs/x.md", "# X\n")
    write(tmp_path, "a.md", '# A\n\n[t](docs/x.md "Title") [dir](docs/) [q](docs/x.md?plain=1)\n')
    assert check(tmp_path) == []


def test_anchor_on_non_markdown_target_is_not_checked(tmp_path):
    write(tmp_path, "script.py", "print(1)\n")
    write(tmp_path, "a.md", "# A\n\n[line](script.py#L1)\n")
    assert check(tmp_path) == []


def test_empty_target_is_broken(tmp_path):
    write(tmp_path, "a.md", "# A\n\n[nothing]()\n")
    assert check(tmp_path) == ["a.md:3: empty link target"]


def test_skipped_dirs_are_not_scanned(tmp_path):
    write(tmp_path, "node_modules/pkg/README.md", "[x](gone.md)\n")
    write(tmp_path, ".claude/worktrees/w/README.md", "[x](gone.md)\n")
    write(tmp_path, "a.md", "# A\n")
    assert check(tmp_path) == []


def test_external_links_skipped_by_default(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used without --external")

    monkeypatch.setattr(cl.urllib.request, "urlopen", boom)
    write(tmp_path, "a.md", "# A\n\n[site](https://example.invalid/page) [mail](mailto:someone@example.com)\n")
    assert check(tmp_path) == []


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_HEAD(self):
        if self.path == "/no-head":
            self.send_response(405)
        else:
            self.send_response(200 if self.path in ("/ok", "/get-only") else 404)
        self.end_headers()

    def do_GET(self):
        self.send_response(200 if self.path in ("/ok", "/no-head") else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def local_site():
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_external_links_checked_when_asked(tmp_path, local_site):
    text = f"# A\n\n[ok]({local_site}/ok) [fallback]({local_site}/no-head) [bad]({local_site}/missing) [again]({local_site}/missing#x)\n"
    write(tmp_path, "a.md", text)
    problems = check(tmp_path, external=True)
    assert problems == [f"a.md:3: {local_site}/missing: HTTP 404", f"a.md:3: {local_site}/missing#x: HTTP 404"]


def run_cli(*args, cwd=None):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, cwd=cwd)


def test_cli_exit_codes(tmp_path):
    write(tmp_path, "good/a.md", "# A\n\n[self](#a)\n")
    write(tmp_path, "bad/a.md", "# A\n\n[x](gone.md)\n")
    ok = run_cli("--root", str(tmp_path), str(tmp_path / "good"))
    assert ok.returncode == 0
    assert "ok, 1 Markdown file" in ok.stdout
    bad = run_cli("--root", str(tmp_path), str(tmp_path / "bad"))
    assert bad.returncode == 1
    assert bad.stdout.strip() == "bad/a.md:3: gone.md: no such file bad/gone.md"
    assert "1 broken link" in bad.stderr
    missing = run_cli(str(tmp_path / "nope"))
    assert missing.returncode == 2
    assert "no such file or folder" in missing.stderr


def test_cli_help_documents_exit_codes():
    out = run_cli("--help")
    assert out.returncode == 0
    assert "Exit codes" in out.stdout
    assert "--external" in out.stdout


def test_repo_docs_have_no_broken_links():
    assert cl.run([ROOT], ROOT) == []
