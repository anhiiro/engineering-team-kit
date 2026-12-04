#!/bin/sh
# Entry point for the PreToolUse hook. Cheap exit for anything that isn't an
# engineering-team subagent, so the main session never pays for a Python start.
input=$(cat)
case "$input" in
  *'"agent_type"'*'engineering-team:'*) ;;
  *) exit 0 ;;
esac
here=$(dirname "$0")
# Block when the finder is missing. In POSIX-mode bash a failed `.` ends the shell with status 1,
# which Claude Code treats as a non-blocking error, so check first and use `command .`.
finder=$here/../scripts/find-python.sh
if [ ! -r "$finder" ]; then
  echo "[engineering-team guard] $finder is missing; blocking this call" >&2
  exit 2
fi
command . "$finder" || exit 2
# Finding a 3.12+ interpreter spawns a probe per candidate on every call. Remember the one that
# worked, in the plugin data dir (outside the project; the guard keeps subagents out of it). The
# cache never decides a verdict: guard.py itself must answer through the handshake (10 allow, 12 block).
# Anything else (a path that is gone, `true`, an interpreter now older than 3.12) drops the cache and
# falls through to the full search below.
cache=
case ${CLAUDE_PLUGIN_DATA:-} in
  /*) cache=$CLAUDE_PLUGIN_DATA/guard-python ;;
  [A-Za-z]:/*|[A-Za-z]:'\'*)  # Windows: Claude Code passes C:\...; this shell wants /c/...
    cache=$(cygpath -u -- "$CLAUDE_PLUGIN_DATA" 2>/dev/null) && cache=$cache/guard-python || cache= ;;
esac
if [ -n "$cache" ] && [ -f "$cache" ]; then
  cached=$(cat "$cache" 2>/dev/null)
  case $cached in
    [A-Za-z]:/*|[A-Za-z]:'\'*) cached=$(cygpath -u -- "$cached" 2>/dev/null) ;;
  esac
  case $cached in
    /*)
      if [ -x "$cached" ]; then
        printf '%s' "$input" | ETK_GUARD_ACK=1 "$cached" -I -S -X utf8 "$here/guard.py"
        rc=$?
        case $rc in
          10) exit 0 ;;
          12) exit 2 ;;
        esac
      fi ;;
  esac
  rm -f "$cache"
fi
unset ETK_GUARD_ACK
if etk_find_python; then
  printf '%s' "$input" | "$ETK_PY" -I -S -X utf8 "$here/guard.py"
  rc=$?
  case $rc in
    0|2)
      if [ -n "$cache" ] && [ -d "${cache%/*}" ]; then
        found=$(command -v "$ETK_PY" 2>/dev/null)
        case $found in [A-Za-z]:/*|[A-Za-z]:'\'*) found=$(cygpath -u -- "$found" 2>/dev/null) ;; esac
        case $found in /*) printf '%s\n' "$found" > "$cache.$$" 2>/dev/null && mv -f "$cache.$$" "$cache" 2>/dev/null ;; esac
      fi
      exit $rc ;;
  esac
  echo "[engineering-team guard] guard error (exit $rc); blocking this call" >&2
  exit 2
fi
echo "[engineering-team guard] engineering-team needs Python 3.12+ for its guard; install it or disable the plugin. $(etk_python_hint)" >&2
exit 2
