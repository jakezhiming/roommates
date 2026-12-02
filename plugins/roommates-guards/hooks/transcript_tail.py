"""Read the last main-thread assistant record from a Claude Code transcript (JSONL).

Only the tail of the file is read (bounded bytes), because transcripts grow to hundreds of MB.
Records from helper agents (`isSidechain: true`) are skipped, and so are records with no token
usage (synthetic messages such as API error notes).
"""

from __future__ import annotations

import json
import os

TAIL_BYTES = 2_000_000


def last_main_usage(path: str, tail_bytes: int = TAIL_BYTES) -> dict | None:
    """{"context": tokens, "model": str} for the newest main-thread assistant record with token
    usage in the last `tail_bytes` of the transcript, or None."""
    if not isinstance(path, str) or not path:
        return None  # an int would be taken as a file descriptor by open()
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - tail_bytes))
            lines = fh.read().splitlines()
    except (OSError, TypeError, ValueError):
        return None
    for raw in reversed(lines):
        if b'"usage"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue  # includes the first, cut-off line of the tail
        if not isinstance(d, dict) or d.get("type") != "assistant" or d.get("isSidechain"):
            continue
        msg = d.get("message")
        u = msg.get("usage") if isinstance(msg, dict) else None
        if not isinstance(u, dict):
            continue
        ctx = 0
        for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            v = u.get(k)
            if isinstance(v, int) and not isinstance(v, bool):
                ctx += v
        if ctx <= 0:
            continue
        return {"context": ctx, "model": str(msg.get("model") or "")}
    return None
