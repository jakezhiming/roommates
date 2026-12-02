#!/bin/bash
# The demo's fourth tile: every session's lease, as `browser-lock leases` prints it, twice a second.
# Each frame is built first and written in one go, so the recording doesn't flicker.
printf '\033[?25l'
while :; do
  frame=$(printf '\033[1;38;5;245m$ browser-lock leases\033[0m\n'
    browser-lock leases 2>&1 | sed 's/^/\n/')
  printf '\033[H\033[2J%s' "$frame"
  sleep 0.5
done
