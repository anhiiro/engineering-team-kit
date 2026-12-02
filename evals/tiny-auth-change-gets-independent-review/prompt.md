---
description: A one-line change to an authorization check is tiny by size but elevated by risk. It still gets an independent reviewer, not a self-review.
runs: 1
max_turns: 40
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Edit, Write, Bash, Agent]
---

/engineering-team:team fix canDeleteAccount lets a regular "member" delete other people's accounts: only role "admin" may delete another user's account (a user may still delete their own)
