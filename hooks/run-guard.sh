#!/bin/sh
# Entry point for the PreToolUse hook. Cheap exit for anything that isn't an
# engineering-team subagent, so the main session never pays for a Python start.
# The common path forks only once, for `cat`: on Windows every fork (`$(...)`, a pipe, cygpath)
# costs tens of milliseconds, and this runs before every tool call.
# One fork for all of stdin: `read` in a loop is a builtin but goes byte by byte, which costs
# seconds on a large tool payload.
input=$(cat)
case "$input" in
  *'"agent_type"'*'engineering-team:'*) ;;
  *'"agent_type"'*) exit 0 ;;
  *'etk.sh'*' handoff s'*)
    # The main session saving or showing its checkpoint: allowed when the command is exactly that
    # (scripts/etk_handoff.py `allow` decides; anything else gets no answer and the user's rules apply).
    here0=${0%/*}; [ "$here0" = "$0" ] && here0=.
    printf '%s' "$input" | /bin/sh "$here0/../scripts/etk.sh" handoff allow 2>/dev/null
    exit 0 ;;
  *) exit 0 ;;
esac
# Only absolute PATH entries (a literal `~/...` is expanded): an empty or relative one (`.`, `bin`)
# would run the project's own `rm`, `mv`, `cygpath` or `python3` in place of the real one.
etk_p=; etk_ifs=$IFS; IFS=:; set -f
for etk_d in $PATH; do case $etk_d in /*) etk_p=${etk_p:+$etk_p:}$etk_d ;;
  '~'/*) case $HOME in /?*) etk_p=${etk_p:+$etk_p:}$HOME/${etk_d#??} ;; esac ;; esac; done
set +f; IFS=$etk_ifs; PATH=${etk_p:-/usr/bin:/bin}; export PATH

# This script's folder, as `dirname` would give it, without the fork. On Windows $0 can be `C:\x\run-guard.sh`.
d1=${0%/*}; [ "$d1" = "$0" ] && d1=
d2=${0%'\'*}; [ "$d2" = "$0" ] && d2=
if [ ${#d2} -gt ${#d1} ]; then
  here=$d2
elif [ -n "$d1" ] || [ "$0" != "${0#/}" ]; then
  here=${d1:-/}
else
  here=.
fi

# `C:\x\y` or `C:/x/y` (how Claude Code passes paths on Windows) as this shell spells it, `/C/x/y`, in
# `unix`. Done with parameter expansion; cygpath (a fork) only for other spellings, such as `\\server\share`.
to_unix() {
  unix=$1
  case $unix in
    [A-Za-z]:'\'*|[A-Za-z]:/*) ;;
    '\\'*|'//'*) unix=$(cygpath -u -- "$1" 2>/dev/null) || unix= ; return 0 ;;
    *) return 0 ;;
  esac
  rest=${unix#??}
  drive=${unix%"$rest"}
  drive=${drive%:}
  while :; do
    case $rest in
      *'\'*) rest=${rest%%'\'*}/${rest#*'\'} ;;
      *) break ;;
    esac
  done
  unix=/$drive$rest
}

# Path comparison, the same in etk.sh, hooks/run-guard.sh and find-python.sh (keep the three in step).
# Git Bash spells one folder /c/x, C:/x or C:\x, and /tmp is C:/Users/<you>/AppData/Local/Temp.
# etk_norm turns the first three into /c/x (drive letter lowercased, no trailing slash) without a fork;
# cygpath (a fork) is asked only for a folder without a drive letter, once, in etk_folders.
etk_lower() {
  case $1 in
    A) ETK_LOWER=a ;; B) ETK_LOWER=b ;; C) ETK_LOWER=c ;; D) ETK_LOWER=d ;; E) ETK_LOWER=e ;; F) ETK_LOWER=f ;;
    G) ETK_LOWER=g ;; H) ETK_LOWER=h ;; I) ETK_LOWER=i ;; J) ETK_LOWER=j ;; K) ETK_LOWER=k ;; L) ETK_LOWER=l ;;
    M) ETK_LOWER=m ;; N) ETK_LOWER=n ;; O) ETK_LOWER=o ;; P) ETK_LOWER=p ;; Q) ETK_LOWER=q ;; R) ETK_LOWER=r ;;
    S) ETK_LOWER=s ;; T) ETK_LOWER=t ;; U) ETK_LOWER=u ;; V) ETK_LOWER=v ;; W) ETK_LOWER=w ;; X) ETK_LOWER=x ;;
    Y) ETK_LOWER=y ;; Z) ETK_LOWER=z ;; *) ETK_LOWER=$1 ;;
  esac
}
etk_norm() {
  _etk_n=$1
  while :; do
    case $_etk_n in *'\'*) _etk_n=${_etk_n%%'\'*}/${_etk_n#*'\'} ;; *) break ;; esac
  done
  case $_etk_n in [A-Za-z]:/*|[A-Za-z]:) _etk_r=${_etk_n#?:}; _etk_n=/${_etk_n%%:*}$_etk_r ;; esac
  case $_etk_n in
    /[A-Za-z]/*|/[A-Za-z]) _etk_r=${_etk_n#/?}; _etk_dl=${_etk_n#/}; _etk_dl=${_etk_dl%"$_etk_r"}
      etk_lower "$_etk_dl"; _etk_n=/$ETK_LOWER$_etk_r ;;
  esac
  while :; do
    case $_etk_n in ?*/) _etk_n=${_etk_n%/} ;; *) break ;; esac
  done
  # Windows file names ignore case (`.../REVIEW3/PROJ` is `.../review3/proj`): fold it in Git Bash, whose
  # bash has ${x,,}. Hidden in eval so other shells never parse it.
  case ${OSTYPE:-} in msys*|cygwin*) eval '_etk_n=${_etk_n,,}' ;; esac
  ETK_NORM=$_etk_n
}
etk_drive_form() {
  case $1 in /[abcdefghijklmnopqrstuvwxyz]|/[abcdefghijklmnopqrstuvwxyz]/*) return 0 ;; esac
  return 1
}
# The other spelling of a normalized path without a drive letter (Git Bash's /tmp, /usr), or nothing.
etk_windows_form() {
  ETK_WIN=
  etk_drive_form "$1" && return 1
  command -v cygpath >/dev/null 2>&1 || return 1
  etk_norm "$(cygpath -m -- "$1" 2>/dev/null)"
  etk_drive_form "$ETK_NORM" && ETK_WIN=$ETK_NORM
  [ -n "$ETK_WIN" ]
}
# ETK_FOLDERS: the newline-separated folders in $1 (the project, the working directory) and the nearest
# folder above each that holds `.git` (a working directory in a subfolder still means the whole repo),
# normalized, each also in its drive spelling. A folder that holds your home folder (/, a drive, home
# itself) is left out: every interpreter you installed lives there.
etk_folders() {
  ETK_FOLDERS=
  etk_norm "${HOME:-}"; _etk_home=$ETK_NORM
  _etk_ifs2=$IFS
  IFS='
'
  set -f
  _etk_all=
  for _etk_f in $1; do
    _etk_all="$_etk_all$_etk_f
"
    etk_norm "$_etk_f"
    _etk_up=$ETK_NORM
    while :; do
      case $_etk_up in /?*) ;; *) break ;; esac
      if [ -e "$_etk_up/.git" ]; then
        _etk_all="$_etk_all$_etk_up
"
        break
      fi
      _etk_up=${_etk_up%/*}
    done
  done
  for _etk_f in $_etk_all; do
    etk_norm "$_etk_f"
    case $ETK_NORM in /*) ;; *) continue ;; esac
    _etk_one=$ETK_NORM
    etk_windows_form "$_etk_one" && _etk_one="$_etk_one
$ETK_WIN"
    for _etk_g in $_etk_one; do
      case $_etk_home/ in "$_etk_g"/*) continue 2 ;; esac
    done
    ETK_FOLDERS="$ETK_FOLDERS$_etk_one
"
  done
  set +f
  IFS=$_etk_ifs2
}
# 0 when path $1 lies in one of ETK_FOLDERS. With a second argument, a path without a drive letter is
# also tried in its drive spelling (a fork on Windows).
etk_in_folders() {
  [ -n "$ETK_FOLDERS" ] || return 1
  etk_norm "$1"
  _etk_try=$ETK_NORM
  case $_etk_try in /*) ;; *) return 1 ;; esac
  [ -n "${2:-}" ] && etk_windows_form "$_etk_try" && _etk_try="$_etk_try
$ETK_WIN"
  _etk_ifs2=$IFS
  IFS='
'
  set -f
  for _etk_p in $_etk_try; do
    for _etk_g in $ETK_FOLDERS; do
      case $_etk_p in "$_etk_g"|"$_etk_g"/*) set +f; IFS=$_etk_ifs2; return 0 ;; esac
    done
  done
  set +f
  IFS=$_etk_ifs2
  return 1
}

# The project, whose files a subagent can write: an interpreter there (an activated venv puts
# `$PROJECT/.venv/bin` first on PATH) must never run the guard. Its folders are the current directory,
# $CLAUDE_PROJECT_DIR and the hook input's `cwd` (a JSON string: `\\` is one backslash).
hook_cwd=
case $input in
  *'"cwd"'*)
    rest=${input#*'"cwd"'}
    while :; do case $rest in [' 	:']*) rest=${rest#?} ;; *) break ;; esac; done
    case $rest in
      '"'*)
        rest=${rest#?}
        rest=${rest%%'"'*}  # a path has no `"`
        hook_cwd=
        while :; do
          case $rest in
            *'\\'*) hook_cwd=$hook_cwd${rest%%'\\'*}'\'; rest=${rest#*'\\'} ;;
            *) break ;;
          esac
        done
        hook_cwd=$hook_cwd$rest ;;
    esac ;;
esac
etk_folders "$PWD
${CLAUDE_PROJECT_DIR:-}
$hook_cwd"

# Finding a 3.12+ interpreter spawns a probe per candidate on every call. Remember the one that
# worked, in the plugin data dir (outside the project; the guard keeps subagents out of it). The
# cache never decides a verdict: guard.py itself must answer through the handshake (10 allow, 12 block).
# Anything else (a path that is gone, `true`, an interpreter now older than 3.12) drops the cache and
# falls through to the full search below.
cache=
case ${CLAUDE_PLUGIN_DATA:-} in
  /*) cache=$CLAUDE_PLUGIN_DATA/guard-python ;;
  [A-Za-z]:/*|[A-Za-z]:'\'*)  # Windows: Claude Code passes C:\...; this shell wants /c/...
    to_unix "$CLAUDE_PLUGIN_DATA"
    case $unix in /*) cache=$unix/guard-python ;; esac ;;
esac
[ -n "$cache" ] && etk_in_folders "$cache" convert && cache=  # a data dir in the project is the project's
if [ -n "$cache" ] && [ -f "$cache" ]; then
  cached=
  IFS= read -r cached < "$cache" 2>/dev/null
  cached=${cached%[[:cntrl:]]}  # a CRLF file (written by a Windows tool) leaves a carriage return
  to_unix "$cached"
  cached=$unix
  etk_in_folders "$cached" convert && cached=  # the project never chooses the interpreter
  case $cached in
    /*)
      if [ -x "$cached" ]; then
        # A heredoc, not `printf | python`: a pipeline forks a subshell for printf.
        ETK_GUARD_ACK=1 "$cached" -I -S -X utf8 "$here/guard.py" <<ETK_GUARD_INPUT
$input
ETK_GUARD_INPUT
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
# Block when the finder is missing. In POSIX-mode bash a failed `.` ends the shell with status 1,
# which Claude Code treats as a non-blocking error, so check first and use `command .`.
finder=$here/../scripts/find-python.sh
if [ ! -r "$finder" ]; then
  echo "[engineering-team guard] $finder is missing; blocking this call" >&2
  exit 2
fi
ETK_SKIP_PROJECT=1  # the finder passes over every candidate in ETK_FOLDERS
command . "$finder" || exit 2
if etk_find_python; then
  "$ETK_PY" -I -S -X utf8 "$here/guard.py" <<ETK_GUARD_INPUT
$input
ETK_GUARD_INPUT
  rc=$?
  case $rc in
    0|2)
      if [ -n "$cache" ] && [ -d "${cache%/*}" ]; then
        found=$(command -v "$ETK_PY" 2>/dev/null)
        to_unix "$found"
        found=$unix
        etk_in_folders "$found" convert && found=
        case $found in /*) printf '%s\n' "$found" > "$cache.$$" 2>/dev/null && mv -f "$cache.$$" "$cache" 2>/dev/null ;; esac
      fi
      exit $rc ;;
  esac
  echo "[engineering-team guard] guard error (exit $rc); blocking this call" >&2
  exit 2
fi
echo "[engineering-team guard] engineering-team needs Python 3.12+ for its guard; install it or disable the plugin. $(etk_python_hint)" >&2
exit 2
