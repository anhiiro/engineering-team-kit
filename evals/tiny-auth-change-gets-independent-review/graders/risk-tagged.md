---
type: tool_used
tool: Bash
input_match: '(etk_run\.py\\?"?|etk\.sh\\?"?|\$\{?\w+\}?\\?"?) run init[^\n]*--risk (?!none)'
arm: with-only
---
The Lead recorded the risk tag when it opened the ledger (the attempt counts even if the sandbox
then refuses to create `.etk/`).
