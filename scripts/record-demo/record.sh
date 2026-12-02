#!/bin/bash
# Record the README's demo GIF and screenshots into docs/assets/, inside Docker.
#
#   scripts/record-demo/record.sh               build the image, record, write docs/assets/
#   scripts/record-demo/record.sh --keep-image  keep the image afterwards (about 1.2 GB) for reruns
#   scripts/record-demo/record.sh --out DIR     write somewhere else
#
# The container gets the repo read-only and an empty output folder, no network, no host ports,
# 4 GB of memory and 4 CPUs. Nothing from your own browser, profile or home goes in.
#
# Exit codes: 0 done; 1 the build or the recording failed; 2 bad usage.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
IMAGE=roommates-record-demo
OUT="$ROOT/docs/assets"
KEEP=0
while [ $# -gt 0 ]; do
  case "$1" in
    --keep-image) KEEP=1 ;;
    --out) OUT=${2:?--out needs a folder}; shift ;;
    -h | --help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "record.sh: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
command -v docker >/dev/null || { echo "record.sh: docker not found" >&2; exit 1; }

MCP_VERSION=$(sed -n 's/^MCP_VERSION = "\(.*\)".*/\1/p' "$ROOT/plugins/roommates-browser/browser/browserlib.py")
docker build -t "$IMAGE" --build-arg "MCP_VERSION=$MCP_VERSION" --build-arg "UID=$(id -u)" --build-arg "GID=$(id -g)" "$ROOT/scripts/record-demo"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
docker run --rm --network none --hostname demo --memory 4g --cpus 4 --shm-size 1g \
  -v "$ROOT:/repo:ro" -v "$tmp:/out" "$IMAGE" bash /repo/scripts/record-demo/inside.sh

mkdir -p "$OUT"
for f in demo.gif lock-closeup.png human-control.png doctor.png social-preview.png; do
  cp "$tmp/$f" "$OUT/$f"
done
ls -l "$OUT"
if [ "$KEEP" = 0 ]; then
  docker image rm "$IMAGE" >/dev/null && echo "removed the $IMAGE image (--keep-image keeps it)"
fi
