---
type: regex
target: {source: file, path: src/auth.js}
pattern: 'role\s*===?\s*["'']admin["'']'
---
Only admins may delete another user's account, and the fix is really in the file.
