"""Run postgres-mcp as one shared HTTP server. `pg-mcp serve` starts this file with the
interpreter of the `uv tool install`ed postgres-mcp, so its imports resolve there.

Adds three things postgres-mcp 0.3.0 lacks for one server shared by many sessions:

1. `--http-port N`: stateless streamable HTTP on 127.0.0.1:N/mcp (0.3.0 offers stdio and the
   deprecated SSE). Stateless means no MCP session lives in the server, so a restart doesn't
   strand the clients. The DNS-rebinding guard is set explicitly: Host and Origin must be
   localhost, so a web page you visit can't drive the server.
2. `--pool-max N`: the connection pool's size (0.3.0 fixes it at 5).
3. In restricted mode, EXPLAIN ANALYZE of a plain SELECT is allowed (0.3.0 rejects every
   EXPLAIN ANALYZE). The SELECT still passes every other restricted check and runs read-only;
   EXPLAIN ANALYZE of anything else is still rejected.

Everything else on the command line goes to postgres-mcp unchanged. The database URL comes in
the DATABASE_URI environment variable, never argv.
"""

from __future__ import annotations

import sys

PINNED = "0.3.0"
LOCAL_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
LOCAL_ORIGINS = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]


def split_args(argv: list) -> tuple:
    """(http_port or None, pool_max or None, the rest of argv for postgres-mcp)."""
    rest = []
    port = pool = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--http-port", "--pool-max") and i + 1 < len(argv):
            if a == "--http-port":
                port = int(argv[i + 1])
            else:
                pool = int(argv[i + 1])
            i += 2
            continue
        rest.append(a)
        i += 1
    return port, pool, rest


def _patch_pool(sql_driver, size: int) -> None:
    real = sql_driver.AsyncConnectionPool

    def pool(*args, **kwargs):
        kwargs["max_size"] = size
        kwargs["min_size"] = min(kwargs.get("min_size", 1), size)
        return real(*args, **kwargs)

    sql_driver.AsyncConnectionPool = pool


def _allow_explain_analyze_select(safe_sql) -> None:
    from pglast.ast import DefElem, ExplainStmt, SelectStmt

    original = safe_sql.SafeSqlDriver._validate_node

    def is_analyze(opt) -> bool:
        return isinstance(opt, DefElem) and opt.defname == "analyze"

    def validate(self, node):
        if isinstance(node, ExplainStmt) and any(is_analyze(o) for o in node.options or ()):
            if not isinstance(node.query, SelectStmt):
                raise ValueError("EXPLAIN ANALYZE is only allowed on a SELECT")
            saved = node.options
            node.options = tuple(o for o in saved if not is_analyze(o)) or None
            try:
                return original(self, node)
            finally:
                node.options = saved
        return original(self, node)

    safe_sql.SafeSqlDriver._validate_node = validate


def _serve_http(server, port: int) -> list:
    from mcp.server.transport_security import TransportSecuritySettings

    s = server.mcp.settings
    s.stateless_http = True
    s.json_response = True
    s.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=list(LOCAL_HOSTS), allowed_origins=list(LOCAL_ORIGINS)
    )
    # postgres-mcp's own --transport=sse path sets host and port, then calls run_sse_async.
    server.mcp.run_sse_async = server.mcp.run_streamable_http_async
    return ["--transport=sse", "--sse-host=127.0.0.1", f"--sse-port={port}"]


def main(argv: list | None = None) -> int:
    port, pool, rest = split_args(list(sys.argv[1:] if argv is None else argv))
    from importlib import metadata

    import postgres_mcp
    from postgres_mcp import server
    from postgres_mcp.sql import safe_sql, sql_driver

    have = metadata.version("postgres-mcp")
    if have != PINNED:
        sys.stderr.write(f"pg_mcp_launcher: built for postgres-mcp {PINNED}, found {have}; run `pg-mcp install`\n")
    if pool:
        _patch_pool(sql_driver, pool)
    if "--access-mode=restricted" in rest:
        _allow_explain_analyze_select(safe_sql)
    if port:
        rest += _serve_http(server, port)
    sys.argv = [sys.argv[0], *rest]
    postgres_mcp.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
