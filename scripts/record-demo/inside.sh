#!/bin/bash
# Runs inside the record-demo container (record.sh starts it): the repo is at /repo (read-only),
# results go to /out. Starts a virtual display, three Demo Shops, Chromium through browser-up and
# the shared MCP through browser-mcp, runs demo.mjs, then turns its recording into the GIF and
# renders the doctor and social-preview images.
set -euo pipefail

REPO=/repo
OUT=/out
HERE="$REPO/scripts/record-demo"
WORK=$(mktemp -d)
GIF_MAX_BYTES=$((5 * 1024 * 1024))
export DISPLAY=:99
export PATH="$HOME/.local/bin:$REPO/plugins/roommates-browser/bin:$REPO/plugins/roommates/bin:$PATH"
export DEMO_WORK="$WORK"
CDP_PORT=29222
MCP_PORT=28510
export ROOMMATES_BROWSER_MCP_PORT=$MCP_PORT
export ROOMMATES_BROWSER_CDP_URL="http://127.0.0.1:$CDP_PORT"
export ROOMMATES_BROWSER_LEASES="$HOME/.local/state/roommates/browser"
export DEMO_MCP_URL="http://localhost:$MCP_PORT/mcp"

say() { printf '== %s\n' "$*"; }

pids=()
cleanup() {
  for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done
  pkill -f '[c]hromium' 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

wait_port() { # port what; on 127.0.0.1 or ::1 (a server bound to "localhost" takes either)
  for _ in $(seq 1 150); do
    for host in 127.0.0.1 ::1; do
      if (exec 3<>"/dev/tcp/$host/$1") 2>/dev/null; then return 0; fi
    done
    sleep 0.2
  done
  echo "timed out waiting for $2 on port $1" >&2
  return 1
}

say "config (a fresh HOME: /home/demo)"
mkdir -p "$HOME/.config/roommates" "$HOME/code"
# The container's kernel may be a WSL2 one; this Chrome is the Linux one either way.
cat >"$HOME/.config/roommates/config.toml" <<EOF
[browser]
cdp_port = $CDP_PORT
mcp_port = $MCP_PORT
chrome = "/usr/bin/chromium"
mcp_dir = "/opt/playwright-mcp"
wsl_use_linux_chrome = true
# --no-sandbox: Docker's seccomp profile stops Chromium's sandbox; --test-type hides the banner
# that flag would put in every window.
chrome_args = ["--no-sandbox", "--test-type", "--password-store=basic", "--disable-search-engine-choice-screen", "--hide-crash-restore-bubble"]

[sessions]
worktree_roots = ["~/code"]
EOF

say "virtual display"
Xvfb :99 -screen 0 1600x1000x24 -nolisten tcp >"$WORK/xvfb.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done

say "Demo Shop x3"
shops=()
for port in 8765 8766 8767; do
  python3 "$REPO/examples/demo-app/server.py" --port "$port" >"$WORK/shop-$port.log" 2>&1 &
  pids+=($!)
  wait_port "$port" "Demo Shop"
  shops+=("http://127.0.0.1:$port")
done
export DEMO_SHOPS="${shops[*]}"

say "Chromium (browser-up) and the shared MCP (browser-mcp)"
browser-up --wait 30
browser-mcp --no-install >"$WORK/mcp.log" 2>&1 &
pids+=($!)
wait_port "$MCP_PORT" "browser-mcp"

say "roommates doctor"
roommates link --from-checkout >/dev/null
(cd "$HOME" && roommates doctor --from-checkout >"$WORK/doctor.txt" 2>&1) || true
cat "$WORK/doctor.txt"

say "recording"
node "$HERE/demo.mjs"
cat "$WORK/timeline.json"

say "GIF"
ffmpeg -loglevel error -i "$WORK/demo.mkv" -vf "fps=15,scale=1200:-1:flags=lanczos,palettegen=max_colors=192:stats_mode=diff" -y "$WORK/palette.png"
ffmpeg -loglevel error -i "$WORK/demo.mkv" -i "$WORK/palette.png" \
  -lavfi "fps=15,scale=1200:-1:flags=lanczos[v];[v][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" -y "$WORK/raw.gif"
for lossy in 30 60 90 120; do
  gifsicle -O3 --lossy=$lossy "$WORK/raw.gif" -o "$WORK/demo.gif"
  size=$(stat -c %s "$WORK/demo.gif")
  echo "gifsicle --lossy=$lossy: $((size / 1024)) KB"
  [ "$size" -le "$GIF_MAX_BYTES" ] && break
done
[ "$size" -le "$GIF_MAX_BYTES" ] || { echo "the GIF is still over 5 MB" >&2; exit 1; }
cp "$WORK/demo.gif" "$OUT/demo.gif"

say "PNGs"
shot() { # html out width height
  chromium --headless=new --no-sandbox --disable-gpu --hide-scrollbars --user-data-dir="$WORK/shot-profile" \
    --force-device-scale-factor="${5:-1}" --window-size="$3,$4" --screenshot="$2" "file://$1" >/dev/null 2>&1
}
height=$(python3 "$HERE/assets.py" doctor-html "$WORK/doctor.txt" "$WORK/doctor.html")
shot "$WORK/doctor.html" "$OUT/doctor.png" 1100 "$height" 2
python3 "$HERE/assets.py" social-html "$WORK/tiles.png" "$WORK/social.html"
shot "$WORK/social.html" "$OUT/social-preview.png" 1280 640
cp "$WORK/lock-closeup.png" "$WORK/human-control.png" "$OUT/"
ls -l "$OUT"
if [ "${DEMO_KEEP_WORK:-0}" = 1 ]; then
  mkdir -p "$OUT/work" && cp "$WORK"/{demo.mkv,timeline.json,tiles.png,doctor.txt,raw.gif} "$OUT/work/"
fi
