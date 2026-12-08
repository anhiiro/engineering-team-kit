#!/bin/sh
# Run one of the plugin's scripts with the first Python that actually works and is
# 3.12 or newer (see find-python.sh: $ETK_PYTHON, PATH, system paths, pyenv/uv/asdf/mise).
#   etk.sh discover            project snapshot
#   etk.sh run <args...>       ledger: init / check / render / stats / latest
#   etk.sh profile <sub> --data <plugin data dir> [args...]
#                              per-developer workflow profile: path / show / detect / set / unset /
#                              missing / confirm / remember (kept outside the repo)
#   etk.sh exec <gate> --type <t> -- <cmd...>
#                              run a command and record its real exit code in the ledger
#   etk.sh verify <gate...> --name <name> --data <dir> [--type <t>] [--timeout <d>] [--run <dir>]
#                              run the workflow profile's confirmed `commands.<name>` through `exec`
#   etk.sh handoff save|show|hook|allow
#                              session checkpoints (.etk/handoff/), and the Stop/SessionEnd/SessionStart hooks
# `exec` and `verify` are their own entry points on purpose: the skills pre-approve `etk.sh run:*`,
# and a pre-approved `run exec` would let any command skip the permission prompt. `verify` runs only
# a command the developer confirmed in their profile, so the skills may pre-approve it.
#
# The interpreter that worked is remembered in $CLAUDE_PLUGIN_DATA/etk-python only (no cache without
# it) and run without the search; a path inside the current directory is never used or stored. It runs with
# ETK_CACHED_PY=1; a Python older than 3.12 then exits 86 at once, and the cache is dropped and the
# search runs again. $ETK_PYTHON, when set, always wins over the cache.
# Only absolute PATH entries: an empty or relative one (`.`, `bin`) would run the project's own `rm`,
# `mkdir`, `mv` or `cygpath` in place of the real one.
etk_p=; etk_ifs=$IFS; IFS=:; set -f
for etk_d in $PATH; do case $etk_d in /*) etk_p=${etk_p:+$etk_p:}$etk_d ;;
  '~'/*) case $HOME in /?*) etk_p=${etk_p:+$etk_p:}$HOME/${etk_d#??} ;; esac ;; esac; done
set +f; IFS=$etk_ifs; PATH=${etk_p:-/usr/bin:/bin}; export PATH

# The script's folder without forking `dirname`: cut at the last `/` or (Git Bash called with a
# Windows path) `\`, whichever comes later.
bs='\'
d1=${0%/*}; [ "$d1" = "$0" ] && d1=
d2=${0%"$bs"*}; [ "$d2" = "$0" ] && d2=
if [ ${#d2} -gt ${#d1} ]; then
  dir=$d2
elif [ -n "$d1" ] || [ "$0" != "${0#/}" ]; then
  dir=${d1:-/}
else
  dir=.
fi
case ${1:-} in
  discover) script=$dir/discover.py ;;
  run)
    case ${2:-} in
      exec|verify)
        echo "use \`etk.sh $2 ...\`, not \`etk.sh run $2 ...\`" >&2
        exit 2 ;;
    esac
    script=$dir/etk_run.py ;;
  exec) script=$dir/etk_run.py ;;
  verify) script=$dir/etk_profile.py ;;
  profile) script=$dir/etk_profile.py ;;
  handoff) script=$dir/etk_handoff.py ;;
  *) echo "usage: etk.sh discover | run <args> | handoff save|show|hook | exec <gate> --type <t> -- <cmd> | verify <gate...> --name <name> --data <dir> | profile <sub> --data <dir>" >&2; exit 2 ;;
esac
# etk_profile.py runs `verify` only when ETK_ENTRY says this launcher was called as `etk.sh verify`:
# `etk.sh profile verify` (or `profile --data D verify`) must not ride on a `profile:*` pre-approval.
# Set here for every entry, so no caller of etk.sh can choose it.
case $1 in
  verify|profile) ETK_ENTRY=$1; export ETK_ENTRY ;;
  *) unset ETK_ENTRY ;;
esac
case $1 in
  exec|verify) ;;  # the script takes the word as its subcommand
  *) shift ;;
esac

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

# The project: the current directory and $CLAUDE_PROJECT_DIR. A program there is never remembered.
etk_folders "$PWD
${CLAUDE_PROJECT_DIR:-}"

# Where the working interpreter is remembered: absolute paths only (a relative one would lie in
# the project, which must never choose the interpreter).
# Only in the plugin's own data dir: a cache in a shared place ($XDG_CACHE_HOME, ~/.cache) could be
# pointed at any program by whatever else runs as this user. Never one inside the current directory.
cache=
case ${CLAUDE_PLUGIN_DATA:-} in
  /*|[A-Za-z]:/*|[A-Za-z]:'\'*) cache=$CLAUDE_PLUGIN_DATA/etk-python ;;
esac
[ -n "$cache" ] && etk_in_folders "$cache" convert && cache=  # never inside the project

if [ -n "$cache" ] && [ -z "${ETK_PYTHON:-}" ] && [ -f "$cache" ]; then
  cached=
  IFS= read -r cached < "$cache" 2>/dev/null
  cached=${cached%[[:cntrl:]]}  # a CRLF file (written by a Windows tool) leaves a carriage return
  etk_in_folders "$cached" convert && cached=  # inside the project: the project must never choose the interpreter
  case $cached in
    /*|[A-Za-z]:/*|[A-Za-z]:'\'*)
      if [ -f "$cached" ] && [ -x "$cached" ]; then
        # UTF-8 mode: on Windows the default would be the ANSI code page, which can't print the
        # ledger's arrows or a task written in another language.
        ETK_CACHED_PY=1 "$cached" -X utf8 "$script" "$@"
        rc=$?
        [ "$rc" -ne 86 ] && exit "$rc"
      fi ;;
  esac
  rm -f "$cache"
fi
unset ETK_CACHED_PY

. "$dir/find-python.sh"
if etk_find_python; then
  if [ -n "$cache" ]; then
    found=$ETK_PY
    case $found in */*) ;; *) found=$(command -v "$found" 2>/dev/null) ;; esac
    etk_in_folders "$found" convert && found=  # a Python found inside the project is used this once, never remembered
    case $found in
      /*|[A-Za-z]:/*|[A-Za-z]:'\'*)
        if mkdir -p "${cache%/*}" 2>/dev/null && printf '%s\n' "$found" > "$cache.$$" 2>/dev/null; then
          mv -f "$cache.$$" "$cache" 2>/dev/null || rm -f "$cache.$$" 2>/dev/null
        fi ;;
    esac
  fi
  exec "$ETK_PY" -X utf8 "$script" "$@"
fi
echo "engineering-team: $(etk_python_hint)" >&2
exit 127
