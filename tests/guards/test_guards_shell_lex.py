"""shell_lex: the small shell lexer behind the self-match and write guards."""

from __future__ import annotations

import pytest
import shell_lex as sl


def argvs(cmd):
    return [(c.argv, c.sep) for c in sl.commands(cmd)]


def test_separators_and_quotes():
    assert argvs("a 'b c' \"d e\"; f && g || h | i & j") == [
        (["a", "b c", "d e"], ";"),
        (["f"], "&&"),
        (["g"], "||"),
        (["h"], "|"),
        (["i"], "&"),
        (["j"], ""),
    ]


def test_escapes_and_line_continuation():
    assert argvs('echo a\\ b \\\n c "q\\"x"') == [(["echo", "a b", "c", 'q"x'], "")]


def test_redirections_are_not_arguments():
    c = sl.commands("pgrep -f job 2>/dev/null >out.log 2>&1 &>all <in.txt")[0]
    assert c.argv == ["pgrep", "-f", "job"]
    assert [(op, w.text) for op, w in c.redirects] == [(">", "/dev/null"), (">", "out.log"), (">&", "1"), ("&>", "all"), ("<", "in.txt")]


def test_heredoc_bodies_are_kept_apart():
    cs = sl.commands("cat <<'EOF' > f\npkill -f x\nEOF\nls -l\ncat <<-END\n\tbody\n\tEND\n")
    assert [c.argv for c in cs] == [["cat"], ["ls", "-l"], ["cat"]]
    assert cs[0].heredocs == ["pkill -f x"] and cs[2].heredocs == ["\tbody"]


def test_substitutions_are_lexed_and_marked_dynamic():
    cs = sl.commands("echo \"$(pgrep -f a)\" `pkill b` <(sort c) $HOME $((1+2)) $'x'")
    by_name = {c.argv[0]: c for c in cs}
    assert set(by_name) == {"echo", "pgrep", "pkill", "sort"}
    assert by_name["pgrep"].depth == 1
    words = by_name["echo"].words
    assert [w.dynamic for w in words] == [False, True, True, True, True, True, False]
    assert words[-1].text == "x"


def test_comments_and_subshells():
    assert argvs("(cd /tmp && ls) # tail\n{ a; }") == [(["cd", "/tmp"], "&&"), (["ls"], ")"), (["{", "a"], ";"), (["}"], "")]


def test_word_spans_point_at_the_source():
    cmd = "pgrep -f 'job.py' >/dev/null"
    w = sl.commands(cmd)[0].words[2]
    assert (w.text, w.raw, cmd[w.start : w.end], w.quoted) == ("job.py", "'job.py'", "'job.py'", True)


@pytest.mark.parametrize(
    "cmd, rest, reparse",
    [
        ("sudo -u app pkill -f x", ["pkill", "-f", "x"], False),
        ("timeout -s KILL 30 pgrep x", ["pgrep", "x"], False),
        ("A=1 B=2 nice -n 5 env C=3 nohup ls", ["ls"], False),
        ("! time ls", ["ls"], False),
        ("watch -n 1 'pgrep x'", ["pgrep x"], True),
        ("eval pgrep x", ["pgrep", "x"], True),
        ("xargs -I {} kill {}", ["kill", "{}"], False),
        ("sudo", [], False),
    ],
)
def test_effective(cmd, rest, reparse):
    words, rp = sl.effective(sl.commands(cmd)[0].words)
    assert [w.text for w in words] == rest and rp == reparse


@pytest.mark.parametrize(
    "cmd, script",
    [
        ("bash -c 'pgrep x'", "pgrep x"),
        ('sh -lc "a; b"', "a; b"),
        ("bash -o pipefail -c 'x | y'", "x | y"),
        ("zsh -e -c z", "z"),
        ("bash script.sh", None),
        ("python3 -c 'print(1)'", None),
    ],
)
def test_shell_script(cmd, script):
    w = sl.shell_script(sl.commands(cmd)[0].words)
    assert (w.text if w else None) == script


@pytest.mark.parametrize("cmd", ["'unclosed", '"unclosed $(x', "$(", "`", "a <<EOF", "<(", "a >", "\\", "$", "((", "))"])
def test_never_raises(cmd):
    sl.commands(cmd)


def test_find_close_skips_quotes():
    s = "a ')' \"(\" (b) ) tail"
    assert s[sl.find_close(s, 0)] == ")" and sl.find_close(s, 0) == s.index(") tail")
