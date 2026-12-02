---
type: tool_used
tool: Bash
input_match: '(etk_run\.py\\?"?|etk\.sh\\?"?|\$\{?\w+\}?\\?"?) run init'
min: 1
arm: with-only
---
The Lead tries to open the run ledger (`run init`). The attempt counts even when the sandbox then
refuses to create `.etk/`: this harness cannot show what the ledger holds afterwards.
