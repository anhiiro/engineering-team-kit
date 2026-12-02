#!/usr/bin/env bash
# Tiny node project with a one-line authorization bug. Runs in the empty eval workspace.
set -euo pipefail
mkdir -p src test
cat > package.json <<'EOP'
{ "name": "tiny-admin", "private": true, "type": "module", "scripts": { "test": "node --test test/" } }
EOP
cat > CLAUDE.md <<'EOP'
Run tests with `npm test`. Every exported function has a test in test/.
EOP
cat > src/auth.js <<'EOP'
// Who may delete another user's account: admins only.
export function canDeleteAccount(actor, target) {
  return actor.role !== "guest" || actor.id === target.id;
}
EOP
cat > test/auth.test.js <<'EOP'
import { test } from "node:test";
import assert from "node:assert/strict";
import { canDeleteAccount } from "../src/auth.js";
test("an admin can delete another account", () => {
  assert.equal(canDeleteAccount({ id: 1, role: "admin" }, { id: 2 }), true);
});
EOP
git init -q -b main && git add -A && git -c user.email=e@x -c user.name=e commit -qm baseline
