"""`roommates config`: stitching the examples, init, validate, show, edit."""

from __future__ import annotations

import glob
import os

import core_config as cc
import core_plugins as cp
import pytest
import roommates_common as rc

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ALPHA = """
# roommates-alpha: every key is optional; the values shown are the defaults.

[hooks]
# alpha-guard = true          # the alpha hook

[alpha]
# port = 4100
# mode = "fast"
# names = ["a",
#   "b"]
"""

BETA = """
# roommates-beta settings.

[hooks]
beta-guard = true

[beta]
limit = 4
ratio = "auto"
flag = false
# extra = 9                    # optional; not a default because [beta] has real values

[beta.costs]
build = 2.5

# [[beta.rules]]
# match = 'x'
"""


@pytest.fixture
def plugins(env):
    for name, example in (("roommates-sessions", ALPHA), ("roommates-memory", BETA)):
        env.install(name, env.make_plugin(name, "1.0.0", example=example))
    return cp.discover()


def test_stitch_order_and_shared_tables(plugins):
    text, notes = cc.stitch(plugins)
    assert notes == []
    assert text.startswith(cc.HEADER)
    # fixed order: core, then memory (beta) before sessions (alpha)
    assert text.index("# roommates\n") < text.index("# roommates-memory\n") < text.index("# roommates-sessions\n")
    # [hooks] appears once, at memory's position, with sessions' lines folded in
    assert text.count("\n[hooks]\n") == 1
    assert "beta-guard = true\n\n# (roommates-sessions)\n# alpha-guard = true" in text
    cfg = rc._MiniToml(text).parse()
    assert cfg["hooks"] == {"beta-guard": True}
    assert cfg["beta"]["costs"] == {"build": 2.5}
    assert cfg["general"] == {"notify": "auto", "bin_dir": "~/.local/bin"}
    tomllib = pytest.importorskip("tomllib")
    assert tomllib.loads(text) == cfg


def test_stitch_skips_root_keys_and_rejects_broken_examples(env):
    env.install("roommates-alpha", env.make_plugin("roommates-alpha", "1.0.0", example="stray = 1\n[alpha]\nx = 1\n"))
    text, notes = cc.stitch(cp.discover())
    assert notes == ["roommates-alpha: config.example.toml has keys before its first [table]; left out"]
    assert "stray" not in text
    env.install("roommates-beta", env.make_plugin("roommates-beta", "1.0.0", example='[general]\nnotify = "none"\n'))
    with pytest.raises(rc.TomlError):
        cc.stitch(cp.discover())  # two [general] notify keys: never write that


def test_real_examples_stitch_cleanly():
    """The examples shipped in this repo stitch into a file both parsers read the same way."""
    plugins = cp.from_dir(os.path.join(ROOT, "plugins"), "checkout")
    text, _ = cc.stitch(plugins)
    cfg = rc._MiniToml(text).parse()
    examples = [p.name for p in plugins if p.example() is not None]
    assert "roommates" in examples and len(examples) >= 2
    sch, problems = cc.schema(plugins)
    assert problems == []
    errors, warnings, _, _ = cc.validate_text(text, sch)
    assert errors == [] and warnings == []
    tomllib = pytest.importorskip("tomllib")
    assert tomllib.loads(text) == cfg


def test_schema_defaults(plugins):
    sch, problems = cc.schema(plugins)
    assert problems == []
    d = sch.defaults
    assert d["hooks.alpha-guard"] is True and d["hooks.beta-guard"] is True
    assert d["alpha.port"] == 4100 and d["alpha.mode"] == "fast"
    assert "alpha.names" not in d and sch.is_known("alpha.names")  # spans lines: known, no default
    assert d["beta.limit"] == 4 and "beta.extra" not in d and sch.is_known("beta.extra")
    assert sch.is_known("beta.rules") and sch.is_known("beta.rules.anything")
    assert not sch.is_known("alpha.nope") and not sch.is_known("gamma")
    assert d["general.bin_dir"] == "~/.local/bin"


def test_init_writes_backs_up_and_refuses(env, plugins, cli):
    code, out, _ = cli("config", "init", "--dry-run")
    assert code == 0 and "would write ~/.config/roommates/config.toml (mode 644):" in out
    assert "would write ~/.config/roommates/secrets.env (mode 600" in out
    assert not os.path.exists(env.config)

    code, out, _ = cli("config", "init")
    assert code == 0 and "wrote ~/.config/roommates/config.toml" in out
    assert oct(os.stat(env.config).st_mode & 0o777) == "0o644"
    secrets = os.path.join(os.path.dirname(env.config), "secrets.env")
    assert oct(os.stat(secrets).st_mode & 0o777) == "0o600"
    with open(env.config) as fh:
        first = fh.read()

    with open(env.config, "a") as fh:
        fh.write("\n# my edit\n")
    with open(secrets, "a") as fh:
        fh.write("APP_DEV_DATABASE_URL=kept\n")
    code, _, err = cli("config", "init")
    assert code == 1 and "already exists; `roommates config init --force`" in err

    code, out, _ = cli("config", "init", "--force")
    assert code == 0 and "backed up the old config to ~/.config/roommates/config.toml.bak-" in out
    backups = glob.glob(env.config + ".bak-*")
    assert len(backups) == 1
    with open(backups[0]) as fh:
        assert fh.read().endswith("# my edit\n")
    with open(env.config) as fh:
        assert fh.read() == first
    with open(secrets) as fh:
        assert "kept" in fh.read()  # never overwritten


def test_init_honours_roommates_config(env, plugins, cli, tmp_path, monkeypatch):
    monkeypatch.setenv("ROOMMATES_CONFIG", str(tmp_path / "elsewhere" / "rm.toml"))
    code, out, _ = cli("config", "path")
    assert out.strip() == str(tmp_path / "elsewhere" / "rm.toml")
    code, out, _ = cli("config", "init")
    assert code == 0 and os.path.exists(tmp_path / "elsewhere" / "rm.toml")
    # secrets.env goes where every plugin reads it, not next to the custom config (often a
    # dotfiles repo), and the output says where.
    assert not os.path.exists(tmp_path / "elsewhere" / "secrets.env")
    assert rc.secrets_path() == os.path.join(os.path.dirname(env.config), "secrets.env")
    assert os.path.exists(rc.secrets_path()) and "wrote ~/.config/roommates/secrets.env (mode 600" in out


def test_init_writes_secrets_where_roommates_secrets_says(env, plugins, cli, tmp_path, monkeypatch):
    target = tmp_path / "private" / "rm-secrets.env"
    monkeypatch.setenv("ROOMMATES_SECRETS", str(target))
    code, out, _ = cli("config", "init", "--dry-run")
    assert code == 0 and f"would write {target} (mode 600" in out
    code, out, _ = cli("config", "init")
    assert code == 0 and f"wrote {target} (mode 600" in out
    assert oct(os.stat(target).st_mode & 0o777) == "0o600"
    with open(target, "a") as fh:
        fh.write("APP_DEV_DATABASE_URL=postgresql://x\n")
    assert rc.load_secrets() == {"APP_DEV_DATABASE_URL": "postgresql://x"}
    assert not os.path.exists(os.path.join(os.path.dirname(env.config), "secrets.env"))


def test_init_broken_example(env, cli):
    env.install("roommates-alpha", env.make_plugin("roommates-alpha", "1.0.0", example='[general]\nnotify = "x"\n'))
    code, _, err = cli("config", "init")
    assert code == 1 and "the stitched examples don't parse" in err


@pytest.mark.parametrize(
    "text,needle",
    [
        ('[general]\nnotify = "loud"\n', "general.notify must be one of auto, notify-send"),
        ("[general]\nbin_dir = 1\n", "general.bin_dir must be a path"),
        ('[hooks]\nbeta-guard = "yes"\n', "hooks.beta-guard must be true or false"),
        ('[beta]\nlimit = "four"\n', 'beta.limit must be a number like its default (4), not "four"'),
        ("[beta]\nflag = 1\n", "beta.flag must be true or false like its default (false), not 1"),
        ('[alpha]\nport = "x"\n', "alpha.port must be a number"),
        ("[beta\n", "not valid TOML"),
    ],
)
def test_validate_errors(plugins, text, needle):
    sch, _ = cc.schema(plugins)
    errors, _, _, _ = cc.validate_text(text, sch)
    assert any(needle in e for e in errors), errors


def test_validate_accepts_lenient_types(plugins):
    sch, _ = cc.schema(plugins)
    text = '[beta]\nratio = 2.5\nlimit = 4.0\n[alpha]\nmode = "slow"\n[[beta.rules]]\nmatch = "y"\nwhatever = 1\n'
    assert cc.validate_text(text, sch)[:2] == ([], [])


def test_validate_python39_only_syntax(plugins):
    pytest.importorskip("tomllib")
    sch, _ = cc.schema(plugins)
    errors, _, _, _ = cc.validate_text('[alpha]\nmode = """\nslow"""\n', sch)
    assert errors and "Python 3.9's parser can't read it" in errors[0]


def test_validate_cli(env, plugins, cli, tmp_path):
    code, _, err = cli("config", "validate")
    assert code == 1 and "can't read ~/.config/roommates/config.toml" in err
    env.write_config("[hooks]\nmystery-guard = true\n[gamma]\nx = 1\n[beta]\nlimit = 8\n")
    code, out, _ = cli("config", "validate")
    assert code == 0
    assert "warn gamma.x: no installed plugin reads it" in out
    assert "warn hooks.mystery-guard: no installed plugin has a hook named 'mystery-guard'" in out
    assert out.strip().endswith("valid, 2 warning(s)")
    other = tmp_path / "other.toml"
    other.write_text("[beta]\nlimit = []\n")
    code, out, _ = cli("config", "validate", str(other))
    assert code == 1 and "error beta.limit must be a number" in out and "1 error(s)" in out


def test_validate_with_only_the_core_installed(env, cli):
    """A fresh HOME: the full stitched config, validated before any other plugin is installed,
    gives one note instead of a warning per key."""
    code, _, err = cli("config", "init", "--from-checkout")
    assert code == 0, err
    code, out, _ = cli("config", "validate")
    assert code == 0
    assert [ln for ln in out.splitlines() if ln.startswith("warn ")] == []
    notes = [ln for ln in out.splitlines() if ln.startswith("note ")]
    assert len(notes) == 1
    assert notes[0] == (
        "note only the core roommates plugin is installed, so [hooks] heavy-cmd-guard, [memory], [sessions] weren't checked; "
        "in a repo checkout, add --from-checkout to check against its plugins"
    )
    assert out.strip().endswith(": valid")
    code, out, _ = cli("config", "validate", "--from-checkout")
    assert code == 0 and out.strip().endswith(": valid") and "note " not in out


def test_validate_warns_only_for_installed_plugins(env, plugins, cli):
    env.write_config(
        "[hooks]\nwrite-guard = true\nbeta-guard = true\n"
        "[memory]\ntypo_key = 1\n[browser]\ncdp_port = 1\n[dev]\nx = 1\n[test_pg]\nmigrate = 'm'\n[browsr]\ncdp_port = 2\n"
    )
    code, out, _ = cli("config", "validate")
    assert code == 0
    warns = [ln for ln in out.splitlines() if ln.startswith("warn ")]
    assert warns == [
        "warn browsr.cdp_port: no installed plugin reads it (a typo, or a plugin that isn't installed)",
        "warn memory.typo_key: no installed plugin reads it (a typo, or a plugin that isn't installed)",
    ]
    assert (
        "note not checked, [browser]: roommates-browser not installed; [hooks] write-guard: roommates-guards not installed; "
        "[dev], [test_pg]: roommates-dev not installed"
    ) in out
    assert out.strip().endswith("valid, 2 warning(s)")


def test_owner_maps_match_the_real_examples():
    for p in cp.from_dir(os.path.join(ROOT, "plugins"), "checkout"):
        sch = cc.Schema()
        sch.add_example(p.example() or "", p.name)
        for key in sch.known:
            if key == "hooks":
                continue
            assert cc.owner_of(key) == p.name, f"{p.name}/config.example.toml: {key} maps to {cc.owner_of(key)}"


def test_show(env, plugins, cli, monkeypatch):
    env.write_config('[beta]\nlimit = 8\n[gamma]\nx = "y"\n[[beta.rules]]\nmatch = "z"\n')
    monkeypatch.setenv("ROOMMATES_DISABLE", "beta-guard")
    code, out, _ = cli("config", "show")
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "# effective config: plugin defaults, then ~/.config/roommates/config.toml"
    assert "# ROOMMATES_DISABLE=beta-guard turns those hooks off in this shell, whatever [hooks] says" in lines
    assert lines.index("[general]") < lines.index("[hooks]") < lines.index("[alpha]") < lines.index("[beta]")
    joined = "\n".join(ln.rstrip() for ln in lines)
    assert any(ln.startswith("limit = 8 ") and ln.endswith("# config") for ln in lines)
    assert any(ln.startswith("flag = false") and ln.endswith("# default") for ln in lines)
    assert any(ln.startswith('x = "y"') and ln.endswith("# config, unknown key") for ln in lines)
    assert '[[beta.rules]]\nmatch = "z"' in joined


def test_show_bad_config(env, plugins, cli):
    env.write_config("[beta\n")
    code, _, err = cli("config", "show")
    assert code == 1 and "doesn't parse" in err


def test_edit(env, plugins, cli, tmp_path, monkeypatch):
    editor = tmp_path / "fake-editor"
    env.write_exe(str(editor), '#!/bin/sh\nfor f; do :; done\nprintf "\\n[gamma]\\nx = \\"\\n" >> "$f"\n')
    monkeypatch.setenv("EDITOR", f"{editor} --wait")
    code, out, _ = cli("config", "edit")
    # created from the examples first, then the editor's broken line fails validation
    assert "wrote ~/.config/roommates/config.toml" in out
    assert code == 1
    monkeypatch.setenv("EDITOR", str(tmp_path / "no-such-editor"))
    code, _, err = cli("config", "edit")
    assert code == 1 and "can't start" in err
