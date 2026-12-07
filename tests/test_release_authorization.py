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
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ledger_release import data_dir, store  # noqa: E402  (also points ETK_KEY_FILE at a throwaway key)


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "repo"
        self.dir.mkdir()
        self.data = data_dir(self)
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "init")
        self.git("remote", "add", "origin", "https://github.com/victim/prod.git")

    def sh(self, args):
        return subprocess.run(args, cwd=self.dir, capture_output=True, text=True, encoding="utf-8", timeout=30)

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
        return json.loads((run / "gates.json").read_text(encoding="utf-8"))

    def authorize(self, run, action, quote, *extra, source="prompt"):
        return self.etk("authorize", "--action", action, "--source", source, "--quote", quote, *extra, str(run))


class QuoteRelevanceTests(Repo):
    def test_a_quote_naming_the_action_is_enough(self):
        run = self.init()
        for action, quotes in {
            "push": ["push it when green", "Pushed is fine", "đẩy lên đi", "day len di", "commit and push",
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
        before = (run / "gates.json").read_text(encoding="utf-8")
        for action, quote, extra in (
                ("push", "Bạn tự làm toàn bộ", []),
                ("push", "chốt mcp 1.30", ["--target", "master"]),
                ("push", "one day at a time", []),
                ("push", "commit luôn nhé", []),
                ("push", "just commit it", ["--target", "main"]),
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
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)
        r = self.authorize(run, "push", "Bạn tự làm toàn bộ", "--quote-scope", "blanket")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger(run)["authorizations"][0]["quote_scope"], "blanket")
        self.assertIn('push any target (prompt, blanket quote): "Bạn tự làm toàn bộ"',
                      self.etk("render", str(run)).stdout)

    def test_a_target_that_normalises_to_nothing_is_refused(self):
        run = self.init()
        before = (run / "gates.json").read_text(encoding="utf-8")
        for action, target in (("push", "origin/"), ("push", "refs/heads/"), ("push", "refs/remotes/origin/"),
                               ("commit", "origin/"), ("merge", "refs/heads/"), ("deploy", "  ")):
            for extra in ([], ["--quote-scope", "blanket"]):
                r = self.authorize(run, action, "ok, push, merge, deploy.", "--target", target, *extra)
                self.assertEqual(r.returncode, 2, (action, target, extra))
                self.assertIn("names nothing", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)

    def test_a_short_answer_is_recorded_with_the_question_asked(self):
        run = self.init()
        for quote in ("ok", "okay", "oke", "Yes.", "y", "yep", "sure", "go ahead", "do it", "proceed", "approved",
                      "có", unicodedata.normalize("NFD", "có"), "co", "ừ", "uh", "được", "duoc",
                      unicodedata.normalize("NFD", "Đồng ý"), "dong y", "làm đi", "lam di", "ok luôn!", "ok nhé",
                      "ừ nha", "được ạ", "yes please", "ok, go ahead.", "dạ", "vâng", "dạ được", "ok em", "ok anh",
                      "Có, làm luôn đi", "được, triển khai đi", "yeah", "yup", "oki", "okie", "go", "ok, go",
                      "sounds good", "lgtm"):
            for action, question in (("push", "Push the branch to origin?"), ("deploy", "Triển khai lên staging?")):
                r = self.authorize(run, action, quote, "--question", question, source="answer")
                self.assertEqual(r.returncode, 0, (quote, action, r.stderr))
        r = self.authorize(run, "merge", "ok", "--question", "Is release-2 good to go?", "--target", "release-2",
                           source="answer")
        self.assertEqual(r.returncode, 0, r.stderr)
        au = self.ledger(run)["authorizations"][0]
        self.assertEqual((au["quote"], au["question"]), ("ok", "Push the branch to origin?"))
        self.assertIn('push any target (answer): "ok" to the question "Push the branch to origin?"',
                      self.etk("render", str(run)).stdout)
        r = self.etk("check", str(run))
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_question_does_not_turn_a_refusal_or_an_unrelated_answer_into_permission(self):
        run = self.init()
        before = (run / "gates.json").read_text(encoding="utf-8")
        ask = ("--question", "Push the branch to origin?")
        for quote in ("no", "No.", "không", unicodedata.normalize("NFD", "Không, để sau"), "ko", "đừng", "chưa",
                      "don't", "not yet", "nope", "wait", "thôi", "để sau", "hold on", "cancel", "?", "ok?",
                      "ok but not main, use a branch", "no problem", "yes but wait", "dạ không", "anh",
                      "ok, nhưng nhớ chạy test"):
            for action, extra in (("push", []), ("push", ["--quote-scope", "blanket"]), ("commit", [])):
                r = self.authorize(run, action, quote, *ask, *extra, source="answer")
                self.assertEqual(r.returncode, 2, (quote, action, extra))
                self.assertIn("isn't a clear yes", r.stderr)
        for quote in ("ok but not main, use a branch", "push a branch, not main", "no, don't push to main"):
            r = self.authorize(run, "push", quote, "--question", "Push to main?", "--target", "main", source="answer")
            self.assertEqual(r.returncode, 2, quote)
        for action, quote, extra, source in (
                ("push", "yes", ["--question", "Shall I carry on?"], "answer"),
                ("merge", "yes", list(ask), "answer"),
                ("push", "ok", [], "answer"),
                ("push", "ok", ["--question", "  "], "answer"),
                ("push", "push it", list(ask), "prompt"),
                ("push", "  ", list(ask), "answer")):
            r = self.authorize(run, action, quote, *extra, source=source)
            self.assertEqual(r.returncode, 2, (action, quote, extra, source))
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)

    def test_a_target_that_is_empty_only_once_folded_names_nothing(self):
        run = self.init()
        before = (run / "gates.json").read_text(encoding="utf-8")
        for target in ("Origin/", "REFS/HEADS/", "Refs/Remotes/Origin/", " ORIGIN/ "):
            self.assertFalse(etk_run.quote_names("ok, go ahead.", "push", target), target)
            for extra in ([], ["--quote-scope", "blanket"]):
                r = self.authorize(run, "push", "ok, go ahead.", "--target", target, *extra)
                self.assertEqual(r.returncode, 2, (target, extra))
                self.assertIn("names nothing", r.stderr)
        self.assertEqual((run / "gates.json").read_text(encoding="utf-8"), before)

    def test_an_answer_that_names_the_step_needs_no_yes(self):
        run = self.init()
        for action, quote in (("push", "push it now"), ("commit", "commit it"), ("merge", "squash and merge, then")):
            r = self.authorize(run, action, quote, "--question", "What next?", source="answer")
            self.assertEqual(r.returncode, 0, (action, quote, r.stderr))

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
        store(run / "gates.json", led)
        r = self.etk("check", str(run))
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_documented_authorize_examples_still_succeed(self):
        self.profile("set", "release.push", "auto")
        self.profile("set", "release.integrate", "pr")  # ship.md authorizes push and pr from the profile at once
        self.profile("confirm")
        run = self.init()
        seen = []
        for doc in sorted([*(ROOT / "workflows").glob("*.md"), *(ROOT / "docs").glob("*.md")]):
            blocks = re.findall(r"^```(?:sh|bash)\n(.*?)^```", doc.read_text(encoding="utf-8"), re.M | re.S)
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


class DefaultBranchStopTests(Repo):
    def ready(self, task, *scope):
        run = self.init(task, *[x for s in scope for x in ("--scope", s)])
        led = self.ledger(run)
        led["acceptance_criteria"] = [{"id": "AC-1", "text": "code applies 10%", "status": "met",
                                       "evidence": "discount.test.js: 10% off, 4 passed"}]
        for g in led["gates"]:
            led["gates"][g] = {"status": "PASS", "evidence": "checked carefully with evidence", "commands": []}
        for g in ("G3", "G4"):
            led["gates"][g]["commands"] = [{"cmd": "npm test", "exit_code": 0, "type": "test", "recorded_by": "exec"}]
        led["gates"]["G4"]["commands"].append({"cmd": "curl :3000", "exit_code": 0, "type": "runtime",
                                               "recorded_by": "exec"})
        led["gates"]["G7"] = {"status": "NOT_RUN", "evidence": "", "commands": []}
        store(run / "gates.json", led)
        return run

    def preflight(self, run, action="push", *extra):
        return self.etk("preflight", "--action", action, *extra, str(run))

    def test_texts_that_ask_for_a_pr_or_no_merge(self):
        for text in ("Add the export and open a PR", "fix it; create a pull request to master",
                     "deliver as a merge request", "Làm xong thì tạo PR, không merge",
                     "sửa lỗi rồi mở pull request", "do it, but do not merge", "don't merge it yet",
                     "No merge into main.", "never push directly to master", "không được push thẳng lên master",
                     "đừng đẩy lên nhánh chính", "fix X, don't push", "no push to the default branch",
                     "open a PR and don't deploy", "KHÔNG MERGE VÀO develop",
                     "fix X, push to main, then open a PR for the docs", "Please open a PR", "fix it, then create a PR",
                     "when done, open a PR", "if tests pass, create a pull request", "don't push to main, ever",
                     unicodedata.normalize("NFD", "tạo PR cho mình")):
            self.assertIsNotNone(etk_run.asks_off_default([text], {"main", "develop"}), text)
        for text in ("Ship discount codes", "fix the merge conflict in the importer", "no merge conflicts allowed",
                     "don't merge the two lists", "do not push empty strings into the queue",
                     "add a button to create a pull request template", "show open PRs on the dashboard",
                     "review PR 12", "don't open a PR, push to main", "no need to create a PR",
                     "không cần tạo PR", "push it straight to main", "never merge user records into admins",
                     "kiểm tra các PR chưa merge", "don't merge main into the release branch",
                     "không gộp hai danh sách",
                     "don't push until tests pass", "don't merge until CI is green, then merge",
                     "the bot should open a PR when tests fail", "fix the bug where we create a PR twice",
                     "don't push to main until QA signs off", "do not merge into the main branch before review",
                     "don't push, until I say so", "không push cho đến khi test xanh", "đừng merge trước khi review",
                     "never push directly to master unless CI passes", "add a button to open a PR",
                     "we open a PR from the cron job", "users should be able to create a pull request",
                     "fix the crash when users click save and open a PR", "the importer fails if sent via a PR"):
            self.assertIsNone(etk_run.asks_off_default([text], {"main"}), text)

    def test_a_pr_requested_of_the_agent_in_other_words(self):
        for text in ("Can you open a PR for the export", "could you please create a pull request",
                     "Would you open a merge request", "I need you to open a PR", "I want you to create a PR",
                     "you should open a PR", "you can open a PR afterwards", "you must raise a pull request",
                     "giúp mình tạo PR", "xong việc cho mình mở PR", "bạn tạo PR", "bạn hãy mở pull request",
                     "when you are done, can you open a PR", "when you're done open a PR",
                     "when done open a PR", "once finished open a PR", "if you can open a PR",
                     "when you finish the export and open a PR", "when done with it and open a PR",
                     "khi xong tạo PR"):
            self.assertIsNotNone(etk_run.asks_off_default([text], {"main"}), text)
        for text in ("you should not open a PR", "you can't open a PR from here", "can you not open a PR",
                     "fix the bug where you create a PR twice", "bạn không cần tạo PR",
                     "when users click save and open a PR it crashes", "so users can open a PR from the page"):
            self.assertIsNone(etk_run.asks_off_default([text], {"main"}), text)

    def test_preflight_stops_a_push_of_the_default_branch_when_a_pr_was_asked(self):
        for task, scope in (("Add the export and open a PR", ()), ("Add the export", ("tạo PR, không merge",))):
            run = self.ready(task, *scope)
            self.assertEqual(self.authorize(run, "push", "push it when green").returncode, 0)
            r = self.preflight(run)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("default branch `main`", r.stdout)
            self.assertIn("--source answer --target main", r.stdout)

    def test_the_users_answer_about_that_branch_lets_the_push_through(self):
        run = self.ready("Add the export and open a PR")
        for quote, extra in (("push it when green", ("--target", "main")), ("push to main", ()),
                             ("push, but not to main", ("--target", "main")),
                             ("push it all, main included", ("--target", "main", "--quote-scope", "blanket"))):
            self.assertEqual(self.authorize(run, "push", quote, *extra).returncode, 0)
            self.assertEqual(self.preflight(run).returncode, 1, quote)
        for quote, extra in (("okay", ("--quote-scope", "blanket", "--target", "main")),
                             ("yes push it", ()), ("yes push", ("--target", "feat/x"))):
            self.assertEqual(self.authorize(run, "push", quote, *extra, source="answer").returncode, 0)
            self.assertEqual(self.preflight(run).returncode, 1, quote)
        r = self.authorize(run, "push", "yes, push straight to main", "--target", "origin/main", source="answer")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.preflight(run)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_short_answer_to_a_question_naming_the_branch_lets_the_push_through(self):
        for quote in ("yes", "ok", "đồng ý", "có", "làm đi"):
            run = self.ready("Add the export and open a PR")
            self.authorize(run, "push", quote, "--question", "Push now?", "--target", "main", source="answer")
            self.assertEqual(self.preflight(run).returncode, 1, quote)  # the question names no branch
            self.authorize(run, "push", quote, "--question", "Push straight to main?", source="answer")
            self.assertEqual(self.preflight(run).returncode, 1, quote)  # no --target
            r = self.authorize(run, "push", quote, "--question", "Push straight to main?", "--target", "main",
                               source="answer")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.preflight(run).returncode, 0, self.preflight(run).stdout)
        run = self.ready("Add the export and open a PR")
        for quote in ("no, don't push to main", "push a branch, not main", "wait"):
            self.authorize(run, "push", quote, "--target", "main", source="answer")  # without --question
            self.assertEqual(self.preflight(run).returncode, 1, quote)
        led = self.ledger(run)  # a ledger written by hand gets no further than the write-time rules
        led["authorizations"].append({"action": "push", "target": "main", "source": "answer", "quote": "hold on",
                                      "question": "Push to main?", "granted_at": led["created"]})
        store(run / "gates.json", led)
        self.assertEqual(self.preflight(run).returncode, 1)

    def test_a_prompt_naming_the_default_branch_for_that_target_lets_the_push_through(self):
        task = "fix X, push to main, then open a PR for the docs"
        run = self.ready(task)
        self.authorize(run, "push", "push it when green")
        self.assertEqual(self.preflight(run).returncode, 1)  # it does ask for a PR, so the words must settle it
        for quote, source in ((task, "prompt"), ("open a PR into main", "prompt"), ("main is the base", "prompt"),
                              ("push it, but main is protected: don't merge", "prompt"),
                              ("push to main but don't merge", "answer"), ("no, open a PR into main", "answer")):
            r = self.authorize(run, "push", quote, "--target", "main", source=source)
            self.assertEqual(r.returncode, 0, (quote, r.stderr))
            self.assertEqual(self.preflight(run).returncode, 1, quote)
        self.assertEqual(self.authorize(run, "push", "push to main", "--target", "main").returncode, 0)
        self.assertEqual(self.preflight(run).returncode, 0, self.preflight(run).stdout)

    def test_preflight_leaves_other_pushes_alone(self):
        run = self.ready("Ship discount codes")
        self.authorize(run, "push", "push it when green")
        self.assertEqual(self.preflight(run).returncode, 0, self.preflight(run).stdout)
        run = self.ready("Add the export and open a PR")
        self.authorize(run, "push", "push it when green")
        self.authorize(run, "commit", "commit it")
        self.assertEqual(self.preflight(run, "commit").returncode, 2)  # preflight is for push and pr only
        self.assertEqual(self.etk("ready", str(run)).returncode, 0)
        self.git("checkout", "-q", "-b", "feat/export")
        self.assertEqual(self.preflight(run).returncode, 0, self.preflight(run).stdout)
        # on a feature branch, a push authorized for the default branch is still a push to it
        self.authorize(run, "push", "push it", "--target", "main")
        self.assertEqual(self.preflight(run).returncode, 1)

    def test_the_default_branch_comes_from_origin_head_or_the_profile(self):
        self.git("checkout", "-q", "-b", "develop")
        run = self.ready("Add the export and open a PR")
        self.authorize(run, "push", "push it when green")
        self.assertEqual(self.preflight(run).returncode, 0, self.preflight(run).stdout)
        self.profile("set", "branches.default", "develop")
        self.assertEqual(self.preflight(run, "push", "--data", str(self.data)).returncode, 1)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop")
        self.assertEqual(self.preflight(run).returncode, 1)


if __name__ == "__main__":
    unittest.main()
