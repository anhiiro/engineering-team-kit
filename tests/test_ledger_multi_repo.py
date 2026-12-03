"""Several repositories in one ledger, authorized release steps left undone, one target per authorization."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_ledger_evidence import RED, Base
from test_ledger_release import ETK, PROFILE, git, sh

RED_LINE = " ".join(shlex.quote(w) for w in RED)


def make_repo(case: unittest.TestCase, branch: str = "other-main") -> Path:
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    repo = Path(os.path.realpath(tmp.name))
    git(repo, "init", "-q", "-b", branch)
    (repo / "lib.py").write_text("b = 1\n")
    git(repo, "add", "lib.py")
    git(repo, "commit", "-q", "-m", "other init")
    return repo


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").stdout.strip()


class Release(Base):
    def setUp(self):
        super().setUp()
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.data = Path(data.name) / "plugins" / "data" / "etk"
        self.data.mkdir(parents=True)
        self.profile("set", "deploy.targets", json.dumps([{"name": "staging", "kind": "manual", "production": False}]))

    def profile(self, *args):
        r = sh([sys.executable, str(PROFILE), *args, "--data", str(self.data)], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)

    def allow(self, action, quote=None, *extra, source="prompt"):
        return self.ok("authorize", "--action", action, "--source", source, "--quote",
                       quote or f"{action} it when green", *extra)

    def act(self, action, *extra, code="0"):
        if action == "deploy":
            extra = (*extra, "--data", str(self.data))
        if action == "pr":
            extra = (*extra, "--url", "https://x/pr/1", "--base", "main")
        return self.ok("act", "--action", action, "--exit", code, *extra)

    def close(self):
        return self.etk("close", "--outcome", "COMPLETE")

    def closes(self):
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.ok("check", "--final")


class OneTargetTests(Release):
    def deploy(self, target, *extra):
        return ("authorize", "--action", "deploy", "--source", "prompt", "--quote", "deploy it", "--target", target, *extra)

    def test_a_list_of_targets_is_refused(self):
        self.init("--kind", "ship")
        for target in ("staging,prod", "staging;prod", "staging prod", "staging, prod", "main ", "a\tb", "a\nb"):
            for extra in ((), ("--data", str(self.data))):
                self.assertIn("one authorization per target", self.refused(*self.deploy(target, *extra)), target)

    def test_an_exact_profile_target_name_is_accepted(self):
        self.init("--kind", "ship")
        self.profile("set", "deploy.targets", json.dumps([{"name": "web eu, blue", "kind": "manual",
                                                            "production": False}]))
        data = ("--data", str(self.data))
        self.refused(*self.deploy("web eu, blue"))
        self.refused(*self.deploy("Web eu, blue", *data))
        self.refused(*self.deploy("web eu", *data))
        self.ok(*self.deploy("web eu, blue", *data))

    def test_stored_ledgers_are_not_judged_again(self):
        self.init("--kind", "ship")
        self.ok(*self.deploy("staging"))
        self.edit(lambda led: led["authorizations"][0].update(target="staging, prod"))
        self.ok("check")


if __name__ == "__main__":
    unittest.main()
