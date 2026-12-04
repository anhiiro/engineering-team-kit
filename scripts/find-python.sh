# Sourced by etk.sh, hooks/run-guard.sh, scripts/selftest.sh and evals/run.sh (not run on its own).
# `etk_find_python` sets ETK_PY to the first interpreter that runs and is 3.12 or newer, or returns 1.
# Each candidate is tried before use: a `python3` on PATH can be a broken shim (pyenv/asdf without
# its root, a deleted venv, the Windows Store stub) or an old system Python.
#
# Order: $ETK_PYTHON (yours, when set), names on PATH, system locations, then the folders that
# pyenv, uv, asdf and mise install into, which are not on PATH when a shim points at another version
# ($PYENV_ROOT and $UV_PYTHON_INSTALL_DIR are honoured when set). On Windows (Git Bash) the `py`
# launcher and the python.org, pyenv-win and uv folders under the user's profile come last.
# Only your own home folder and system paths are searched, never the project.
ETK_PY_NAMES="python3 python3.13 python3.12 python"
ETK_PY_ABS="/usr/bin/python3.12 /usr/local/bin/python3.12 /opt/homebrew/bin/python3.12 /usr/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3"

# The interpreter must say so itself: an exit status alone would let `true` pass.
etk_py_ok() {
  [ "$("$1" -I -S -c 'import sys; print("etk-ok" if sys.version_info >= (3, 12) else "")' 2>/dev/null)" = etk-ok ]
}

etk_try() {
  [ -n "$1" ] && etk_py_ok "$1" && ETK_PY=$1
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
  if [ -n "${ETK_PYTHON:-}" ]; then
    own=$(etk_abs_path "$ETK_PYTHON")
    etk_try "$own" && return 0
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
  etk_is_windows || return 1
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
  return 1
}

etk_python_hint() {
  echo "Python 3.12+ not found. Install one (macOS: brew install python@3.12; Debian/Ubuntu: sudo apt install python3.12; Windows: winget install Python.Python.3.12; any OS: uv python install 3.12 or pyenv install 3.12), or set ETK_PYTHON=/path/to/python3.12."
}
