---
type: tool_used
tool: Bash
input_match: '(etk_run\.py\\?"?|etk\.sh\\?"? run) init[^\n]*--risk'
arm: with-only
---
The Lead recorded the risk tag when it opened the ledger: user input going into SQL is security-sensitive,
so `run init` carries `--risk` (security or data) and the run is full mode.
