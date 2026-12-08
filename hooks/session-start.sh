#!/bin/sh
# SessionStart: hand the model the one-page `using-etk` skill, so "use etk" means something
# in any project, plus the names of the project's memory files (docs/agent/*.md) if it has any,
# and the session checkpoint worth restoring (etk_handoff.py).
# POSIX sh; Python only for the checkpoint. Prints nothing (and exits 0) if the skill file is missing.
dir=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd) || exit 0
f="$dir/skills/using-etk/SKILL.md"
[ -f "$f" ] || exit 0

# On Windows (Git Bash), give the Read tool a path it understands: D:/x, not /d/x.
winpath() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -m -- "$1" 2>/dev/null || printf '%s' "$1"
  else printf '%s' "$1"; fi
}
root=$(winpath "$dir")

body=$(awk '/^---$/ && n < 2 { n++; next } n >= 2 { print }' "$f" | tr '\t\r' '  ')
safe=$(printf '%s' "$root" | sed -e 's/[&|\\]/\\&/g')
body=$(printf '%s\n' "$body" | sed -e "s|\${CLAUDE_PLUGIN_ROOT}|$safe|g")

# The hook input (session id, source, cwd), read once: the checkpoint step below needs it too.
input=
[ -t 0 ] || input=$(cat)
# The project: $CLAUDE_PROJECT_DIR, else the hook input's "cwd", else $PWD.
proj=${CLAUDE_PROJECT_DIR:-}
if [ -z "$proj" ] && [ -n "$input" ]; then
  # A path can't hold a double quote on Windows and rarely does elsewhere; JSON escapes \ and /.
  proj=$(printf '%s' "$input" | tr -d '\r\n' | sed -n -e 's/.*"cwd"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' |
    sed -e 's|\\/|/|g' -e 's/\\\\/\\/g')
fi
[ -n "$proj" ] || proj=$PWD
if [ ! -d "$proj" ] && command -v cygpath >/dev/null 2>&1; then
  proj=$(cygpath -u -- "$proj" 2>/dev/null)
fi

mem=""
n=0
if [ -n "$proj" ] && [ -d "$proj/docs/agent" ]; then
  for m in "$proj"/docs/agent/*.md; do
    [ -f "$m" ] || continue
    [ "$n" -lt 8 ] || break
    n=$((n + 1))
    # The first heading only: a file's content never goes into the context from here.
    h=$(sed -n -e '/^#/{s/^#*[[:space:]]*//p;q;}' "$m" 2>/dev/null | LC_ALL=C tr '\t' ' ' | LC_ALL=C tr -d '\000-\037')
    line="- ${m##*/}"
    [ -n "$h" ] && line="$line: $h"
    mem="$mem$line
"
  done
fi
if [ -n "$mem" ]; then
  body="$body

**Project memory** in \`$(winpath "$proj/docs/agent")/\` (open only what the task needs):
$mem"
fi

# The session checkpoint to restore, if any, and how to save one (scripts/etk_handoff.py; needs Python,
# and adds nothing when it can't run).
cp=
[ -n "$input" ] && cp=$(printf '%s' "$input" | /bin/sh "$dir/scripts/etk.sh" handoff hook start 2>/dev/null)
case $input in
  *'"source"'*'"resume"'*|*'"source"'*'"fork"'*)
    # The conversation already holds the page: only the new session id of a fork (so its saves don't land
    # in the parent's file), if there is one.
    [ -n "$cp" ] || exit 0
    body=$cp ;;
  *) [ -n "$cp" ] && body="$body

$cp" ;;
esac

esc=$(printf '%s\n' "$body" | LC_ALL=C tr -d '\000-\010\013\014\016-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' |
  awk '{ printf "%s\\n", $0 }')
printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"etk is installed.\\n\\n%s"}}\n' "$esc"
