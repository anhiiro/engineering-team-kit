"""Authorization quotes that name what they allow, and preflight's default-branch stop."""
from __future__ import annotations

import importlib.util
import json
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ETK = ROOT / "scripts" / "etk_run.py"
PROFILE = ROOT / "scripts" / "etk_profile.py"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


etk_run = load("_t_etk_run_auth", ETK)


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "repo"
        self.dir.mkdir()
        self.data = Path(tmp.name) / "plugins" / "data" / "etk"
        self.data.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "init")
        self.git("remote", "add", "origin", "https://github.com/victim/prod.git")

    def sh(self, args):
        return subprocess.run(args, cwd=self.dir, capture_output=True, text=True, timeout=30)

    def git(self, *args):
        r = self.sh(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args])
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def etk(self, *args):
        return self.sh([sys.executable, str(ETK), *args])

    def profile(self, *args):
        r = self.sh([sys.executable, str(PROFILE), *args, "--data", str(self.data)])
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def init(self, task="Ship discount codes", *extra):
        r = self.etk("init", task, "--kind", "ship", "--risk", "none", *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return Path(r.stdout.strip())

    def ledger(self, run):
        return json.loads((run / "gates.json").read_text())

    def authorize(self, run, action, quote, *extra, source="prompt"):
        return self.etk("authorize", "--action", action, "--source", source, "--quote", quote, *extra, str(run))


class QuoteRelevanceTests(Repo):
    def test_a_quote_naming_the_action_is_enough(self):
        run = self.init()
        for action, quotes in {
            "push": ["push it when green", "Pushed is fine", "đẩy lên đi", "day len di", "commit luôn nhé",
                     "release it", "phát hành đi", "ship it", "auto-push is ok"],
            "pr": ["open a PR", "tạo pull request giúp mình", "a merge request please", "lên MR đi", "PRs are fine"],
            "merge": ["merge it when green", "gộp vào đi", "gop vao di", "okay to merge."],
            "tag": ["tag 1.2.0", "gắn thẻ phiên bản", "cut the release"],
            "deploy": ["deploy it", "triển khai đi", "trien khai di", "deployment is fine", "roll it out", "ship"],
            "rollback": ["rollback if it fails", "roll back then", "yes roll it back", "revert it", "hoàn tác nếu lỗi"],
        }.items():
            for quote in quotes:
                r = self.authorize(run, action, quote)
                self.assertEqual(r.returncode, 0, (action, quote, r.stderr))
        self.assertFalse(any("quote_scope" in a for a in self.ledger(run)["authorizations"]))

    def test_vietnamese_quotes_match_in_either_unicode_form(self):
        run = self.init()
        for action, quote in (("push", "Đẩy lên giúp mình"), ("merge", "GỘP đi"), ("deploy", "triển khai nhé"),
                              ("tag", "phát hành bản mới")):
            for form in ("NFC", "NFD"):
                r = self.authorize(run, action, unicodedata.normalize(form, quote))
                self.assertEqual(r.returncode, 0, (form, quote, r.stderr))

    def test_a_quote_naming_the_target_is_enough(self):
        run = self.init()
        for action, quote, target in (("push", "đưa vào nhánh Release-2", "release-2"),
                                      ("push", "origin feat/x được rồi", "origin/feat/x"),
                                      ("deploy", "staging is yours", "staging"),
                                      ("deploy", "cho lên prod", "production"),
                                      ("merge", unicodedata.normalize("NFD", "vào nhánh chính-é"),
                                       unicodedata.normalize("NFC", "chính-é"))):
            r = self.authorize(run, action, quote, "--target", target)
            self.assertEqual(r.returncode, 0, (action, quote, r.stderr))

    def test_an_unrelated_quote_needs_quote_scope_blanket(self):
        run = self.init()
        before = (run / "gates.json").read_text()
        for action, quote, extra in (
                ("push", "Bạn tự làm toàn bộ", []),
                ("push", "chốt mcp 1.30", ["--target", "master"]),
                ("push", "one day at a time", []),
                ("pr", "improve the prompt", []),
                ("merge", "the emergency fix is approved", []),
                ("tag", "use the stage setup", []),
                ("deploy", "go ahead", ["--target", "web"]),
                ("deploy", "check web-staging first", ["--target", "web"]),
                ("rollback", "do whatever you need", [])):
            for source in ("prompt", "answer"):
                r = self.authorize(run, action, quote, *extra, source=source)
                self.assertEqual(r.returncode, 2, (action, quote))
                self.assertIn("--quote-scope blanket", r.stderr)
        self.assertEqual((run / "gates.json").read_text(), before)
        r = self.authorize(run, "push", "Bạn tự làm toàn bộ", "--quote-scope", "blanket")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["authorizations"][0]["quote_scope"], "blanket")
        self.assertIn('push any target (prompt, blanket quote): "Bạn tự làm toàn bộ"',
                      self.etk("render", str(run)).stdout)

    def test_commit_and_profile_authorizations_are_not_judged_by_their_words(self):
        run = self.init()
        self.assertEqual(self.authorize(run, "commit", "Bạn tự làm toàn bộ").returncode, 0)
        self.profile("set", "release.push", "auto")
        self.profile("confirm")
        args = ("authorize", "--action", "push", "--source", "profile", "--data", str(self.data))
        r = self.etk(*args, "--quote-scope", "blanket", str(run))
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.etk(*args, str(run)).returncode, 0)

    def test_check_does_not_judge_quotes_already_recorded(self):
        run = self.init()
        self.assertEqual(self.authorize(run, "push", "push it").returncode, 0)
        led = self.ledger(run)
        led["authorizations"][0]["quote"] = "Bạn tự làm toàn bộ"
        (run / "gates.json").write_text(json.dumps(led))
        r = self.etk("check", str(run))
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_documented_authorize_examples_still_succeed(self):
        self.profile("set", "release.push", "auto")
        self.profile("confirm")
        run = self.init()
        seen = []
        for doc in sorted([*(ROOT / "workflows").glob("*.md"), *(ROOT / "docs").glob("*.md")]):
            blocks = re.findall(r"^```(?:sh|bash)\n(.*?)^```", doc.read_text(), re.M | re.S)
            for line in "".join(blocks).replace("\\\n", " ").splitlines():
                m = re.match(r"\s*(?:etk\.sh run|etk run) (authorize .*)", line)
                if not m:
                    continue
                text = m.group(1).replace("[", "").replace("]", "")
                words = shlex.split(text, comments=True)
                words = ["once review finds nothing and tests pass, deploy to staging"
                         if w == "<the user's exact words>" else
                         str(self.data) if w in {"DATA", "${CLAUDE_PLUGIN_DATA}"} else w for w in words]
                r = self.etk(*words, str(run))
                self.assertEqual(r.returncode, 0, (doc.name, line, r.stderr))
                seen.append(doc.name)
        self.assertGreaterEqual(len(seen), 4)
        self.assertEqual(set(seen), {"ship.md", "release-ledger.md"})


if __name__ == "__main__":
    unittest.main()
