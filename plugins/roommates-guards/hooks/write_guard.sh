#!/bin/sh
# PreToolUse hook (Bash, Monitor): the write guard's entry point.
#
# Decides "is the write guard on?" in plain POSIX sh, before any Python runs, so a machine
# without a working python3 is only blocked once the user has turned the guard on:
#   1. ROOMMATES_DISABLE lists write-guard or all  -> exit 0 (off)
#   2. no config file, or no line in it that could turn the guard on  -> exit 0 (off, the
#      default). "Could" is deliberately loose: any non-comment line with `write` (or a \u
#      escape) and later the word `true`, so every TOML spelling counts: `[hooks]` then
#      `write-guard = true`, dotted `hooks.write-guard`, quoted keys, an inline table
#      `hooks = { write-guard = true }`.
#   3. otherwise run write_guard.py; if it exits non-zero (python3 missing or broken, a crash)
#      print why on stderr and exit 2, which blocks the command.
# write_guard.py repeats checks 1 and 2, and the rules engine decides from the parsed config.
# Must stay POSIX sh: it runs under dash, bash 3.2 and friends.

disabled=$(printf '%s' "${ROOMMATES_DISABLE:-}" | tr -d ' \t')
case ",$disabled," in
  *,write-guard,* | *,all,*) exit 0 ;;
esac

# Same lookup as roommates_common.config_path().
if [ -n "${ROOMMATES_CONFIG:-}" ]; then
  cfg=$ROOMMATES_CONFIG
  case $cfg in
    \~/*) cfg=$HOME/${cfg#\~/} ;;
  esac
else
  case ${XDG_CONFIG_HOME:-} in
    /*) base=$XDG_CONFIG_HOME ;;
    *) base=$HOME/.config ;;
  esac
  cfg=$base/roommates/config.toml
fi
[ -e "$cfg" ] || exit 0

# The same lines write_guard.py's ENABLED_LINE looks for. grep exits 1 for "no such line"
# (guard off); 2 for "can't read the file", which goes on to Python so it can ask.
enabled='^[[:blank:]]*(write|\\[uU]|[^#[:blank:]].*(write|\\[uU])).*true([^[:alnum:]_]|$)'
grep -qE "$enabled" "$cfg" 2>/dev/null
[ $? -eq 1 ] && exit 0

case $0 in
  */*) here=${0%/*} ;;
  *) here=. ;;
esac
if ! python3 "$here/write_guard.py"; then
  echo "roommates write guard could not run, so this command is blocked to be safe. Check python3 and run the roommates-guards doctor; ROOMMATES_DISABLE=write-guard or [hooks] write-guard = false turns the guard off." >&2
  exit 2
fi
