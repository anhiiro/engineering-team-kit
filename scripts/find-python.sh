# Sourced by etk.sh, hooks/run-guard.sh, scripts/selftest.sh and evals/run.sh (not run on its own).
# `etk_find_python` sets ETK_PY to the first interpreter that runs and is 3.12 or newer, or returns 1.
# Each candidate is tried before use: a `python3` on PATH can be a broken shim (pyenv/asdf without
# its root, a deleted venv, the Windows Store stub) or an old system Python.
#
# Order: $ETK_PYTHON (yours, when set), names on PATH, system locations, then the folders that
# pyenv, uv, asdf and mise install into, which are not on PATH when a shim points at another version
# ($PYENV_ROOT and $UV_PYTHON_INSTALL_DIR are honoured when set). On Windows (Git Bash) the `py`
# launcher and the python.org, pyenv-win and uv folders under the user's profile come last.
# Only your own home folder and system paths are searched, never the project (empty and relative
# PATH entries are skipped). Names are looked up in PATH by the shell itself, without forking, and a
# match under a WindowsApps folder (the Store stub) is probed only after every other candidate.
# Only absolute PATH entries from here on: an empty or relative one (`.`, `bin`) would let the project's
# own `uname`, `py` or `cygpath` run in place of the real one.
case $- in *f*) etk_nf=1 ;; *) etk_nf= ;; esac
etk_p=; etk_ifs=$IFS; IFS=:; set -f
for etk_d in $PATH; do case $etk_d in /*) etk_p=${etk_p:+$etk_p:}$etk_d ;;
  '~'/*) case $HOME in /?*) etk_p=${etk_p:+$etk_p:}$HOME/${etk_d#??} ;; esac ;; esac; done
[ -n "$etk_nf" ] || set +f
IFS=$etk_ifs; PATH=${etk_p:-/usr/bin:/bin}; export PATH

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

# With ETK_SKIP_PROJECT set (hooks/run-guard.sh, after etk_folders): no candidate in ETK_FOLDERS (the
# project, the working directory), by its own path or the file it links to, becomes the interpreter.
# A subagent can write the project, so a venv on PATH (`$PROJECT/.venv/bin`) must not run the guard.
etk_skipped() {
  [ -n "${ETK_SKIP_PROJECT:-}" ] || return 1
  etk_in_folders "$1" convert && return 0
  command -v readlink >/dev/null 2>&1 || return 1
  _etk_real=$(readlink -f -- "$1" 2>/dev/null) || return 1
  [ -n "$_etk_real" ] && etk_in_folders "$_etk_real" convert
}

ETK_PY_NAMES="python3 python3.13 python3.12 python"
ETK_PY_ABS="/usr/bin/python3.12 /usr/local/bin/python3.12 /opt/homebrew/bin/python3.12 /usr/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3"

# The interpreter must say so itself: an exit status alone would let `true` pass.
etk_py_ok() {
  [ "$("$1" -I -S -c 'import sys; print("etk-ok" if sys.version_info >= (3, 12) else "")' 2>/dev/null)" = etk-ok ]
}

# A candidate under a WindowsApps folder is the Microsoft Store's `python3` stub (or a Store Python):
# probing it costs ~130 ms and the stub can open the Store. Those are only tried after every other
# candidate (ETK_DEFERRED, one per line), so a Store-only Python still works, just slower.
etk_windowsapps() {
  case $1 in */[Ww]indows[Aa]pps/*) return 0 ;; esac
  return 1
}

# Sets ETK_WHICH to the first `$1` in an absolute PATH folder, preferring one outside WindowsApps.
# Shell builtins only: `command -v` in $(...) would fork, and forks are slow on Windows.
etk_which() {
  ETK_WHICH=
  _etk_wa=
  _etk_ifs=$IFS
  IFS=:
  set -f
  for _etk_d in $PATH; do
    case $_etk_d in /*|[A-Za-z]:/*|[A-Za-z]:'\'*) ;; *) continue ;; esac  # never the project (empty or relative)
    [ -n "${ETK_SKIP_PROJECT:-}" ] && etk_in_folders "$_etk_d" && continue  # the project's venv
    if [ -f "$_etk_d/$1" ] && [ -x "$_etk_d/$1" ]; then
      if etk_windowsapps "$_etk_d/$1"; then
        [ -n "$_etk_wa" ] || _etk_wa=$_etk_d/$1
      else
        ETK_WHICH=$_etk_d/$1
        break
      fi
    fi
  done
  set +f
  IFS=$_etk_ifs
  [ -n "$ETK_WHICH" ] || ETK_WHICH=$_etk_wa
  [ -n "$ETK_WHICH" ]
}

etk_try() {
  _etk_c=$1
  [ -n "$_etk_c" ] || return 1
  case $_etk_c in
    */*) ;;
    *) etk_which "$_etk_c" || return 1; _etk_c=$ETK_WHICH ;;
  esac
  etk_skipped "$_etk_c" && return 1
  if etk_windowsapps "$_etk_c"; then
    ETK_DEFERRED="$ETK_DEFERRED$_etk_c
"
    return 1
  fi
  etk_py_ok "$_etk_c" && ETK_PY=$_etk_c
}

etk_try_deferred() {
  _etk_ifs=$IFS
  IFS='
'
  for _etk_c in $ETK_DEFERRED; do
    IFS=$_etk_ifs
    ! etk_skipped "$_etk_c" && etk_py_ok "$_etk_c" && { ETK_PY=$_etk_c; return 0; }
  done
  IFS=$_etk_ifs
  return 1
}

# Prints an absolute path in the form this shell uses, or nothing. Windows paths (`C:\x`, `C:/x`)
# count as absolute and go through cygpath when there is one. A relative path prints nothing:
# it would resolve inside the project.
etk_abs_path() {
  case $1 in
    /*) printf '%s\n' "$1" ;;
    [A-Za-z]:/*|[A-Za-z]:'\'*)
      if command -v cygpath >/dev/null 2>&1; then cygpath -u -- "$1"; else printf '%s\n' "$1"; fi ;;
  esac
}

etk_is_windows() {
  case $(uname -s 2>/dev/null) in MINGW*|MSYS*|CYGWIN*) return 0 ;; esac
  return 1
}

etk_find_python() {
  ETK_PY=""
  ETK_DEFERRED=""
  if [ -n "${ETK_PYTHON:-}" ]; then
    own=$(etk_abs_path "$ETK_PYTHON")
    [ -n "$own" ] && ! etk_skipped "$own" && etk_py_ok "$own" && { ETK_PY=$own; return 0; }  # yours: probed even under WindowsApps
  fi
  for c in $ETK_PY_NAMES $ETK_PY_ABS; do
    etk_try "$c" && return 0
  done
  h=${HOME:-/nonexistent}
  pyenv=$h/.pyenv
  uvdir=$h/.local/share/uv/python
  [ -n "${PYENV_ROOT:-}" ] && pyenv=$(etk_abs_path "$PYENV_ROOT")
  [ -n "${UV_PYTHON_INSTALL_DIR:-}" ] && uvdir=$(etk_abs_path "$UV_PYTHON_INSTALL_DIR")
  pyenv=${pyenv:-/nonexistent}
  uvdir=${uvdir:-/nonexistent}
  for c in "$pyenv"/versions/*/bin/python3 "$uvdir"/*/bin/python3 \
           "$h"/.asdf/installs/python/*/bin/python3 "$h"/.local/share/mise/installs/python/*/bin/python3 \
           "$h"/.local/bin/python3.12; do
    etk_try "$c" && return 0
  done
  if ! etk_is_windows; then
    etk_try_deferred
    return
  fi
  # The launcher only names an interpreter; it is probed like any other candidate.
  if command -v py >/dev/null 2>&1; then
    for v in 3.13 3.12 3; do
      c=$(py "-$v" -I -S -c 'import sys; print(sys.executable)' 2>/dev/null | tr -d '\r')
      etk_try "$(etk_abs_path "$c")" && return 0
    done
  fi
  local_app=/nonexistent
  roaming=/nonexistent
  [ -n "${LOCALAPPDATA:-}" ] && local_app=$(etk_abs_path "$LOCALAPPDATA")
  [ -n "${APPDATA:-}" ] && roaming=$(etk_abs_path "$APPDATA")
  for c in "${local_app:-/nonexistent}"/Programs/Python/Python3*/python.exe \
           "$pyenv"/versions/*/python.exe "$pyenv"/pyenv-win/versions/*/python.exe \
           "$uvdir"/*/python.exe "${roaming:-/nonexistent}"/uv/python/*/python.exe; do
    etk_try "$c" && return 0
  done
  etk_try_deferred
}

etk_python_hint() {
  echo "Python 3.12+ not found. Install one (macOS: brew install python@3.12; Debian/Ubuntu: sudo apt install python3.12; Windows: winget install Python.Python.3.12; any OS: uv python install 3.12 or pyenv install 3.12), or set ETK_PYTHON=/path/to/python3.12."
}
