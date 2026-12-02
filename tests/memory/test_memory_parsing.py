"""heavy-cmd-guard's command reading: worker caps, fan-out counting, heavy-command costs."""

from __future__ import annotations

import json

import heavy_cmd_guard as g
import pytest


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "scripts": {
                    "test": "jest",
                    "test:unit": "vitest run",
                    "test:all": "jest && eslint .",
                    "test:ci": "npm run test",
                    "test:capped": "jest --maxWorkers=2",
                    "test:node": "node --test",
                    "lint": "eslint .",
                }
            }
        )
    )
    return str(tmp_path)


CAP = [  # (command, what cap_workers turns it into)
    ("npx jest src/foo.test.ts", "npx jest --maxWorkers=4 src/foo.test.ts"),
    (
        "cd apps/x && timeout 900 npx jest --findRelatedTests src/a.ts 2>&1 | tail -8",
        "cd apps/x && timeout 900 npx jest --maxWorkers=4 --findRelatedTests src/a.ts 2>&1 | tail -8",
    ),
    ("yarn jest a.ts", "yarn jest --maxWorkers=4 a.ts"),
    ("pnpm exec jest a.ts", "pnpm exec jest --maxWorkers=4 a.ts"),
    ("node_modules/.bin/jest a.test.ts", "node_modules/.bin/jest --maxWorkers=4 a.test.ts"),
    ("node node_modules/.bin/jest a", "node node_modules/.bin/jest --maxWorkers=4 a"),
    ("CI=1 npx --yes jest x", "CI=1 npx --yes jest --maxWorkers=4 x"),
    ("(cd sub && npx jest x)", "(cd sub && npx jest --maxWorkers=4 x)"),
    ("npx jest", "npx jest --maxWorkers=4"),
    (
        "npx jest a.ts && npx jest --maxWorkers=2 b.ts; npx jest c.ts",
        "npx jest --maxWorkers=4 a.ts && npx jest --maxWorkers=2 b.ts; npx jest --maxWorkers=4 c.ts",
    ),
    ("echo 'npx jest x' && npx jest y", "echo 'npx jest x' && npx jest --maxWorkers=4 y"),
    ("cat <<'EOF' > n.md\nnpx jest a\nEOF\nnpx jest b", "cat <<'EOF' > n.md\nnpx jest a\nEOF\nnpx jest --maxWorkers=4 b"),
    ("npx vitest run a.ts", "npx vitest run --maxWorkers=4 a.ts"),
    ("npx vitest", "npx vitest --maxWorkers=4"),
    ("yarn vitest related src/a.ts", "yarn vitest related --maxWorkers=4 src/a.ts"),
    # package scripts: npm needs `--` before script args, yarn and pnpm pass them on
    ("yarn test 2>&1 | tail -20", "yarn test --maxWorkers=4 2>&1 | tail -20"),
    ("npm test", "npm test -- --maxWorkers=4"),
    ("npm run test -- a.test.ts", "npm run test -- --maxWorkers=4 a.test.ts"),
    ("npm run test:unit", "npm run test:unit -- --maxWorkers=4"),
    ("pnpm test:ci", "pnpm test:ci --maxWorkers=4"),
    ("bun run test", "bun run test --maxWorkers=4"),
]

LEAVE_ALONE = [
    "npx jest --maxWorkers=4 --findRelatedTests a.ts",
    "npx jest --maxWorkers 4 a.ts",
    "npx jest -w 4 a.ts",
    "npx jest -w=2 a.ts",
    "npx jest --runInBand a.test.ts",
    "npx jest -i a.test.ts",
    "npx jest --listTests",
    "npx vitest --no-file-parallelism",
    "npx vitest run --maxWorkers=2",
    "npx vitest list",
    "npm run test -- --maxWorkers=4 a.test.ts",
    "npm run test:capped",
    "npm run test:node",  # not jest or vitest: --maxWorkers would break it
    "npm run lint",
    "grep -rn jest package.json",
    "cat jest.config.ts",
    "rg 'npx jest' docs/",
    "echo 'run npx jest later'",
    "ls node_modules/jest",
    "git log --grep jest",
    'git commit -m "fix npx jest flake"',
    'gh pr comment 1 --body "ran npx jest; all green"',
    "cat > pr.md <<'EOF'\n## Summary\nRan (npx jest a.test.ts) locally; npx jest b.ts\nEOF\ngh pr create -F pr.md",
    "python3 - <<'EOF'\ns = open('a.test.ts').read().replace('jest.fn()', 'x')\nEOF",
]


@pytest.mark.parametrize("before,after", CAP)
def test_cap_workers_rewrites(before, after, repo):
    assert g.cap_workers(before, repo, 4) == (after, [])
    assert g.cap_workers(after, repo, 4) == (None, [])  # idempotent


@pytest.mark.parametrize("command", LEAVE_ALONE)
def test_cap_workers_leaves_alone(command, repo):
    assert g.cap_workers(command, repo, 4) == (None, [])


def test_cap_workers_follows_cd_to_package_json(tmp_path):
    sub = tmp_path / "web"
    sub.mkdir()
    (sub / "package.json").write_text('{"scripts": {"test": "vitest"}}')
    assert g.cap_workers("cd web && npm test", str(tmp_path), 3)[0] == "cd web && npm test -- --maxWorkers=3"
    assert g.cap_workers("npm test", str(tmp_path), 3) == (None, [])  # no package.json at the top: unknown runner


def test_cap_workers_unsafe_forms(repo):
    new, problems = g.cap_workers("npm run test:all", repo, 4)
    assert new is None and "more than one command" in problems[0]
    new, problems = g.cap_workers("bash -c 'cd sub && npx jest x'", repo, 4)
    assert new is None and problems[0].endswith("run it directly: cd sub && npx jest --maxWorkers=4 x")


def test_package_json_garbage(tmp_path):
    (tmp_path / "package.json").write_text("{not json")
    assert g.script_runner(str(tmp_path), "test") == (None, "")
    (tmp_path / "package.json").write_text('{"scripts": ["x"]}')
    assert g.script_runner(str(tmp_path), "test") == (None, "")
    (tmp_path / "package.json").write_text('{"scripts": {"test": "npm run a", "a": "npm run b", "b": "npm run test"}}')
    assert g.script_runner(str(tmp_path), "test")[0] is None  # a reference loop ends


FANOUT = [  # (command, processes started at once)
    ("for i in 1 2 3 4 5 6; do ( uv run -q python x.py --out o_$i.json > /dev/null 2>&1 ) & done; wait", 6),
    ("for i in $(seq 1 8); do python3 job.py $i & done; wait", 8),
    ("for i in $(seq 5); do python3 job.py $i & done", 5),
    ("for i in {1..6}; do node bench.js & done; wait", 6),
    ("( uv run python a.py ) &\n( uv run python b.py ) &\nfor i in 1 2 3; do ( uv run python g.py ) & done\nwait", 5),
    ("ls cases/*.json | xargs -P 8 -I{} uv run python run.py --cases {}", 8),
    ("cat ids | xargs -P 6 -I{} sh -c 'uv run python run.py --id {} > {}.log'", 6),
    ("ls | parallel -j 7 python {}", 7),
    ("ls | parallel python {}", 12),  # GNU parallel's default: one job per core
    ("for f in *.json; do python x.py $f & done", g.UNBOUNDED),
    ("ls | xargs -P 0 python x.py", g.UNBOUNDED),
    # allowed shapes
    ("for i in 1 2 3 4; do ( uv run python run.py > o_$i.log 2>&1 ) & done; wait", 4),
    ("for i in 1 2 3 4; do python a.py & done; wait; for i in 1 2 3 4; do python b.py & done; wait", 4),
    ("for i in 1 2 3 4 5 6 7 8; do uv run python run.py --out o_$i.json; done", 0),
    ("for f in *.json; do python x.py $f; done", 0),
    ("for q in a b c d e; do curl -s \"x?q=$q\" | python3 -c 'import sys'; done", 0),
    ("uv run python run.py > log 2>&1 &", 1),
    ("ls cases | xargs -P 4 -I{} uv run python run.py {}", 4),
    ("for i in $(seq 1 20); do curl -s -m 2 http://localhost:1/x >/dev/null && break; sleep 1; done", 0),
    ("for f in a b c d e f g h; do ( gzip $f ) & done; wait", 0),
    ("cat > s.sh <<'EOF'\nfor i in 1 2 3 4 5 6; do ( python x.py ) & done\nEOF", 0),
    ("npx jest --maxWorkers=4 a.ts 2>&1 | tail -5 &", 1),
    ("cat ids.txt | xargs -P 8 -I{} sh -c 'gh api runs/{} > {}.json'", 0),
    ("cat ids.txt | xargs -P 6 -L 1 bash -c 'curl -s x/$0' ; python3 -c 'print(1)'", 0),
    ("echo 'for i in 1 2 3 4 5 6; do python x & done'", 0),
    ("git status", 0),
]


@pytest.mark.parametrize("command,n", FANOUT)
def test_fanout(command, n):
    assert g.fanout(command, cpus=12) == n


HEAVY = [  # (command, rule name, cost GB with default config)
    ("uv run pytest -q tests/test_a.py", "pytest", 1.5),
    ("uv run --env-file x pytest tests/a.py", "pytest", 1.5),
    ("python -m pytest tests", "pytest", 1.5),
    ("npx tsc --noEmit", "typecheck", 2.5),
    ("uv run mypy src", "typecheck", 2.5),
    ("npm run typecheck", "typecheck", 2.5),
    ("yarn dev", "dev-server", 3.0),
    ("npm run dev", "dev-server", 3.0),
    ("vite", "dev-server", 3.0),
    ("dev-server run app --port 3001 --cwd /wt -- npm run dev", "dev-server", 3.0),
    ("npm run build", "build", 4.0),
    ("npx next build", "build", 4.0),
    ("vite build", "build", 4.0),
    ("cargo build --release", "build", 4.0),
    ("docker build -t demo .", "build", 4.0),
    ("npx playwright test e2e/", "e2e", 2.5),
    ("npx jest --maxWorkers=4 a.ts", "js-tests", 2.1),
    ("npx jest --maxWorkers=8 a.ts", "js-tests", 3.7),
    ("npx jest --runInBand a.ts", "js-tests", 0.9),
    ("npx vitest run", "js-tests", 2.1),  # uncapped counts at the cap it is about to get
    ("npm run test:node", "test-script", 2.0),
    ("npm run build && npx jest -w 2", "build", 4.0),  # the biggest one counts
]
LIGHT = [
    "git status",
    "uv run ruff check .",
    "uv run python -c 'print(1)'",
    "grep -rn pytest pyproject.toml",
    "cat tsconfig.json",
    "npm install",
    "yarn add left-pad",
    "npm run lint",
    "echo 'npm run build'",
    "dev-server ls",
    "dev-server stop app",
]


@pytest.mark.parametrize("command,name,cost", HEAVY)
def test_classify_heavy(command, name, cost, repo):
    h = g.classify(command, {}, repo)
    assert h["name"] == name and h["cost_gb"] == pytest.approx(cost)


@pytest.mark.parametrize("command", LIGHT)
def test_classify_light(command, repo):
    assert g.classify(command, {}, repo) is None


def test_classify_config(repo):
    cfg = {
        "memory": {
            "costs": {"pytest": 0.5, "js-tests": 1.0, "build": True},
            "heavy": [
                {"name": "e2e-suite", "match": r"^make\s+e2e\b", "cost_gb": 3.5, "server": True},
                {"match": "("},  # a bad regex is skipped, not fatal
                "garbage",
            ],
        }
    }
    assert g.classify("uv run pytest", cfg, repo)["cost_gb"] == 0.5
    assert g.classify("npx jest -w 8", cfg, repo)["cost_gb"] == 1.0
    assert g.classify("npm run build", cfg, repo)["cost_gb"] == 4.0  # a bool is not a cost
    h = g.classify("make e2e", cfg, repo)
    assert h["name"] == "e2e-suite" and h["cost_gb"] == 3.5 and h["server"]


def test_mask_keeps_offsets():
    c = "echo 'a; b' && cat <<EOF\nnpx jest\nEOF\nls \"x y\""
    m = g.mask(c)
    assert len(m) == len(c) and "jest" not in m and "a; b" not in m
    assert [s for _, s in g.segments(c)] == ["echo 'xxxx'", "cat <<EOF", "xxxxxxxx", "xxx", "ls 'xxx'".replace("'", '"')]


def test_command_key_survives_shell_quoting():
    from memcore import tool_shell_command
    from memfakes import shell_cmd

    cmd = "npx jest -t 'it works' 2>&1 | tail -5"
    assert tool_shell_command(shell_cmd(cmd)) == cmd
    assert g.command_key(tool_shell_command(shell_cmd(cmd))).startswith(g.command_key(cmd))
