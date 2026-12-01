#!/bin/sh
# SessionStart: hand the model the one-page `using-etk` skill, so "use etk" means something
# in any project. POSIX sh; no Python needed. Prints nothing (and exits 0) if the file is missing.
dir=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd) || exit 0
f="$dir/skills/using-etk/SKILL.md"
[ -f "$f" ] || exit 0
body=$(awk '/^---$/ && n < 2 { n++; next } n >= 2 { print }' "$f" | tr '\t\r' '  ')
safe=$(printf '%s' "$dir" | sed -e 's/[&|\\]/\\&/g')
body=$(printf '%s\n' "$body" | sed -e "s|\${CLAUDE_PLUGIN_ROOT}|$safe|g")
esc=$(printf '%s\n' "$body" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | awk '{ printf "%s\\n", $0 }')
printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"etk is installed.\\n\\n%s"}}\n' "$esc"
