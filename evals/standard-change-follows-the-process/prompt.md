---
description: A standard change with new logic gets a ledger attempt, an independent review, a real run of the feature, and an honest report. The eval sandbox cannot write .etk, so ledger content is checked by the e2e runner and the unit tests instead.
runs: 1
max_turns: 60
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, Edit, Write, Bash, Agent]
---

/engineering-team:team Add discount codes to the cart: applyDiscount(cart, code) in src/discount.js supports percent codes (SAVE10 = 10% off) and fixed codes (OFF500 = 500 cents off). An unknown code throws, and the discounted subtotal is never negative. Add tests. Leave the changes uncommitted.
