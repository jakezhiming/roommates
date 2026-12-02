#!/usr/bin/env python3
"""Helpers for the demo recording (stdlib only).

  assets.py pick-frame DIR OUT.png        of the PPM frames in DIR, keep the one where the orange
                                          action cursor and click ring show most, as PNG
  assets.py doctor-html IN.txt OUT.html   `roommates doctor` output as a terminal page; prints the
                                          page height in CSS pixels
  assets.py social-html TILES.png OUT.html  the 1280x640 social preview page

Exit codes: 0 ok, 1 failed, 2 usage.
"""

from __future__ import annotations

import glob
import html
import os
import subprocess
import sys


def read_ppm(path: str) -> tuple:
    with open(path, "rb") as fh:
        data = fh.read()
    # Header: P6 <w> <h> <max>, whitespace separated, then raw RGB.
    fields, pos = [], 0
    while len(fields) < 4:
        while data[pos : pos + 1].isspace():
            pos += 1
        start = pos
        while not data[pos : pos + 1].isspace():
            pos += 1
        fields.append(data[start:pos])
    if fields[0] != b"P6":
        raise ValueError(f"{path}: not a binary PPM")
    w, h = int(fields[1]), int(fields[2])
    return w, h, data[pos + 1 : pos + 1 + w * h * 3]


def orange_score(w: int, h: int, rgb: bytes) -> int:
    """Pixels in the overlay's orange (217, 119, 87) or a light blend of it, on every other row
    and column. The frame is the same in every frame of a burst, so the frame with the most is
    the one where the cursor and the click ring show most."""
    n = 0
    for y in range(0, h, 2):
        row = y * w * 3
        for i in range(row, row + w * 3, 6):
            r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
            if r > 195 and 95 < g < 175 and b < 150 and r - g > 45:
                n += 1
    return n


def pick_frame(folder: str, out: str) -> int:
    frames = sorted(glob.glob(os.path.join(folder, "*.ppm")))
    if not frames:
        print(f"pick-frame: no frames in {folder}", file=sys.stderr)
        return 1
    scored = [(orange_score(*read_ppm(f)), -i, f) for i, f in enumerate(frames)]
    best = max(scored)
    print(f"pick-frame: {os.path.basename(best[2])} of {len(frames)} (score {best[0]}, lowest {min(scored)[0]})", file=sys.stderr)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", best[2], "-y", out], check=True)
    return 0


TERMINAL_CSS = """
  html, body { margin: 0; background: #1c1917; }
  body { padding: 22px 26px; color: #e7e5e4; font: 13.5px/20px "DejaVu Sans Mono", monospace; width: 1100px; box-sizing: border-box; }
  pre { margin: 0; font: inherit; white-space: pre-wrap; }
  .prompt { color: #a8a29e; }
  .ok { color: #4ade80; } .warn { color: #facc15; } .fail { color: #f87171; }
  .head { color: #fafaf9; font-weight: bold; }
"""


def doctor_html(src: str, out: str) -> int:
    with open(src, encoding="utf-8") as fh:
        lines = fh.read().rstrip("\n").split("\n")
    body = ['<span class="prompt">$ </span>roommates doctor']
    for line in lines:
        esc = html.escape(line)
        word = line.strip().split(" ", 1)[0]
        if line.startswith("  ") and word in ("ok", "warn", "fail"):
            i = line.index(word)
            esc = html.escape(line[:i]) + f'<span class="{word}">{word}</span>' + html.escape(line[i + len(word) :])
        elif line and not line.startswith(" ") and "checkout:" in line:
            esc = f'<span class="head">{esc}</span>'
        body.append(esc)
    body.append('<span class="prompt">$ </span>')
    page = f'<!doctype html><meta charset="utf-8"><style>{TERMINAL_CSS}</style><pre>{chr(10).join(body)}</pre>\n'
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    # 1100 px of 13.5 px DejaVu Sans Mono holds about 120 characters; count the wrapped lines too.
    rows = sum(1 + len(line) // 120 for line in [""] + lines + [""])
    print(22 * 2 + 20 * rows + 8)
    return 0


SOCIAL = """<!doctype html><meta charset="utf-8"><style>
  html, body { margin: 0; width: 1280px; height: 640px; overflow: hidden; }
  body { background: #1c1917; color: #fafaf9; font-family: Inter, "DejaVu Sans", sans-serif; position: relative; }
  .text { position: absolute; left: 64px; top: 0; bottom: 0; width: 440px; display: flex; flex-direction: column; justify-content: center; }
  h1 { margin: 0 0 22px; font-size: 80px; line-height: 1; font-weight: 800; letter-spacing: -2px; }
  h1 span { color: #e0855f; }
  p { margin: 0; font-size: 34px; line-height: 1.25; font-weight: 500; color: #e7e5e4; }
  .shot { position: absolute; left: 584px; top: 80px; width: 800px; height: 480px; border-radius: 14px; overflow: hidden;
    box-shadow: 0 0 0 1px rgba(255,255,255,.12), 0 20px 50px rgba(0,0,0,.5); }
  .shot img { width: 800px; height: 500px; display: block; }
</style>
<div class="text"><h1>room<span>mates</span></h1><p>House rules for running many Claude Code sessions on one machine.</p></div>
<div class="shot"><img src="TILES"></div>
"""


def social_html(tiles: str, out: str) -> int:
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(SOCIAL.replace("TILES", html.escape(os.path.relpath(tiles, os.path.dirname(out)))))
    return 0


def main(argv: list) -> int:
    if len(argv) != 3 or argv[0] not in ("pick-frame", "doctor-html", "social-html"):
        print(__doc__, file=sys.stderr)
        return 2
    fn = {"pick-frame": pick_frame, "doctor-html": doctor_html, "social-html": social_html}[argv[0]]
    return fn(argv[1], argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
