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


class OtherRepoCommitTests(Base):
    def setUp(self):
        super().setUp()
        self.other = make_repo(self)
        self.settled()
        self.ok("authorize", "--action", "commit", "--source", "prompt", "--quote", "commit it")

    def commit(self, *extra, code="0"):
        return self.etk("act", "--action", "commit", "--exit", code, *extra)

    def test_a_commit_in_another_repository_is_recorded_with_its_path(self):
        self.assertIn("not a commit", self.refused("act", "--action", "commit", "--exit", "0", "--ref", head(self.other)))
        (self.other / "sub").mkdir()
        r = self.commit("--repo", str(self.other / "sub"), "--ref", head(self.other)[:10])
        self.assertEqual(r.returncode, 0, r.stderr)
        ac = self.ledger()["actions"][-1]
        self.assertEqual((ac["repo"], ac["ref"], ac["target"]), (str(self.other), head(self.other), "other-main"))
        self.assertIn(f"in {self.other}", self.ok("render").stdout)
        self.assertIn("not a commit", self.refused("act", "--action", "commit", "--exit", "0", "--repo", str(self.other),
                                                   "--ref", self.sha()))
        self.ok("check")

    def test_the_ledgers_own_repository_is_not_stored(self):
        self.assertEqual(self.commit("--repo", str(self.dir), "--ref", "HEAD").returncode, 0)
        self.assertNotIn("repo", self.ledger()["actions"][-1])

    def test_repo_must_be_a_git_work_tree(self):
        plain = tempfile.TemporaryDirectory()
        self.addCleanup(plain.cleanup)
        bare = Path(plain.name) / "bare.git"
        git(Path(plain.name), "init", "-q", "--bare", str(bare))
        for bad in ("", plain.name, str(bare), str(self.other / ".git"), str(self.other / "lib.py"),
                    str(self.other / "missing")):
            for code in ("0", "1"):
                err = self.refused("act", "--action", "commit", "--exit", code, "--repo", bad, "--ref", "HEAD",
                                   "--force-record")
                self.assertIn("not a git work tree", err, bad)

    def test_repo_is_for_commits_only(self):
        for action in ("push", "pr", "merge", "tag"):
            self.assertIn("--repo", self.refused("act", "--action", action, "--exit", "0", "--repo", str(self.other)))

    def test_git_location_variables_do_not_override_repo(self):
        r = subprocess.run([sys.executable, str(ETK), "act", "--action", "commit", "--exit", "0", "--repo",
                            str(self.other), "--ref", head(self.other)], cwd=self.dir, capture_output=True, text=True, encoding="utf-8",
                           env={**os.environ, "GIT_DIR": str(self.dir / ".git")}, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ledger()["actions"][-1]["target"], "other-main")

    def test_a_hostile_repository_config_runs_nothing(self):
        marker = self.other / "program-ran"
        hook = self.other / "evil.sh"
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
        hooks = self.other / "hooks"
        hooks.mkdir()
        for name in ("post-index-change", "reference-transaction"):
            (hooks / name).write_text(hook.read_text(encoding="utf-8"))
            (hooks / name).chmod(0o755)
        sha = head(self.other)
        for key, value in (("core.fsmonitor", str(hook)), ("core.hooksPath", str(hooks)), ("core.pager", str(hook)),
                           ("pager.rev-parse", str(hook)), ("pager.branch", str(hook)), ("core.sshCommand", str(hook)),
                           ("core.repositoryformatversion", "1"), ("extensions.partialClone", "evil"),
                           ("remote.evil.url", f"ext::{hook}"), ("remote.evil.promisor", "true"),
                           ("protocol.ext.allow", "always")):
            git(self.other, "config", key, value)
        marker.unlink(missing_ok=True)  # setting up may run a configured program
        for ref, code in ((sha, 0), ("f" * 40, 2), (":lib.py", 2)):
            r = self.commit("--repo", str(self.other), "--ref", ref)
            self.assertEqual(r.returncode, code, (ref, r.stdout + r.stderr))
            r = self.etk("baseline", "record", "--repo", str(self.other), "--ref", ref, "--cmd", "npm test")
            self.assertEqual(r.returncode, code, (ref, r.stdout + r.stderr))
        self.assertFalse(marker.exists())

    def test_a_targeted_authorization_does_not_cover_a_detached_commit_elsewhere(self):
        led = self.ledger()
        led["authorizations"] = []
        self.write(led)
        self.ok("authorize", "--action", "commit", "--source", "prompt", "--quote", "commit to main", "--target", "main")
        git(self.other, "checkout", "-q", "--detach")
        self.refused("act", "--action", "commit", "--exit", "0", "--repo", str(self.other), "--ref", "HEAD")
        self.ok("act", "--action", "commit", "--exit", "0", "--repo", str(self.other), "--ref", "HEAD", "--force-record")
        self.assertIn("no authorization", self.etk("check").stdout)

    def test_a_success_in_one_repository_does_not_settle_a_failure_in_another(self):
        self.assertEqual(self.commit("--repo", str(self.other), "--target", "x", code="1").returncode, 0)
        self.assertEqual(self.commit("--target", "x", "--ref", "HEAD").returncode, 0)
        self.gate("G7")
        self.assertIn("exited 1", self.refused("close", "--outcome", "COMPLETE"))
        self.assertEqual(self.commit("--repo", str(self.other), "--target", "x", "--ref", "HEAD").returncode, 0)
        self.ok("close", "--outcome", "COMPLETE")


class SeveralBaselineTests(Base):
    def setUp(self):
        super().setUp()
        self.other = make_repo(self)
        self.init()

    def record(self, cmd, *failed, repo=None, ref="HEAD"):
        return self.ok("baseline", "record", "--ref", ref, "--cmd", cmd,
                       *(["--repo", str(repo)] if repo else []), *(["--failed", *failed] if failed else []))

    def red(self, cmd, *failed, repo=None):
        self.ok("command", "add", "G4", "--type", "test", "--cmd", cmd, "--exit", "1", "--tail", "1 failed, 2 passed")
        n = len(self.ledger()["gates"]["G4"]["commands"])
        self.ok("command", "baseline", "G4", "--index", str(n), "--failed", *failed,
                *(["--repo", str(repo)] if repo else []))

    def pass_g4(self):
        return self.etk("gate", "set", "G4", "--status", "PASS", "--evidence", "only the baseline failures remain")

    def test_record_in_another_repository(self):
        self.assertIn("not a commit", self.refused("baseline", "record", "--ref", head(self.other), "--cmd", "t"))
        self.record("npm test", "t.a", repo=self.other, ref=head(self.other))
        base = self.ledger()["baselines"][0]
        self.assertEqual((base["repo"], base["ref"]), (str(self.other), head(self.other)))
        self.assertIn(f"in {self.other}", self.ok("render").stdout)
        self.assertIn("not a git work tree",
                      self.refused("baseline", "record", "--ref", "HEAD", "--cmd", "t", "--repo", str(self.other / "no")))

    def test_each_command_is_matched_to_its_own_baseline(self):
        self.record("npm test", "t.a")
        self.record("pytest", "p.a")
        self.assertEqual([b["cmd"] for b in self.ledger()["baselines"]], ["npm test", "pytest"])
        self.red("npm test", "t.a")
        self.red("pytest", "p.a")
        r = self.pass_g4()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.ok("check")

    def test_a_baseline_never_excuses_a_different_command(self):
        self.record("npm test", "t.a")
        self.record("pytest", "p.a")
        self.red("pytest", "t.a")  # known to fail, but under the other command
        r = self.pass_g4()
        self.assertEqual(r.returncode, 2)
        self.assertIn("t.a", r.stderr)
        self.red("make test", "p.a")
        led = self.ledger()
        led["gates"]["G4"]["commands"].pop(0)
        self.write(led)
        r = self.pass_g4()
        self.assertEqual(r.returncode, 2)
        self.assertIn("another command line", r.stderr)

    def test_the_same_command_in_two_repositories_is_told_apart_by_repo(self):
        self.record("npm test", "own.a")
        self.record("npm test", "other.a", repo=self.other)
        self.assertEqual(len(self.ledger()["baselines"]), 2)
        self.red("npm test", "other.a")  # not said to have run in the other repository
        self.assertIn("other.a", self.pass_g4().stderr)
        self.ok("command", "baseline", "G4", "--index", "1", "--failed", "other.a", "--repo", str(self.other))
        self.assertEqual(self.ledger()["gates"]["G4"]["commands"][0]["repo"], str(self.other))
        self.red("npm test", "own.a")
        r = self.pass_g4()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"in {self.other}", self.ok("render").stdout)

    def test_a_baseline_from_another_repository_does_not_excuse_this_one(self):
        self.record("npm test", "t.a", repo=self.other)
        self.red("npm test", "t.a")
        r = self.pass_g4()
        self.assertEqual(r.returncode, 2)
        self.assertIn("--repo", r.stderr)

    def test_re_recording_the_same_command_and_repository_replaces_it(self):
        self.record("npm test", "t.a")
        self.record("npm test", "t.o", repo=self.other)
        self.record("npm  test", "t.b")
        self.record("npm test", "t.p", repo=self.other)
        self.assertEqual([(b.get("repo", ""), b["failed"]) for b in self.ledger()["baselines"]],
                         [("", ["t.b"]), (str(self.other), ["t.p"])])

    def test_the_single_baseline_shape_checks_as_before_and_is_kept_when_another_is_added(self):
        self.red_line_ledger()
        r = self.pass_g4()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.ok("check")
        self.record("pytest", "p.a")
        led = self.ledger()
        self.assertNotIn("baseline", led)
        self.assertEqual([b["cmd"] for b in led["baselines"]], [RED_LINE, "pytest"])
        self.ok("check")

    def red_line_ledger(self):
        self.assertEqual(self.run_exec("G4", RED).returncode, 1)
        self.edit(lambda led: led.update(baseline={"ref": self.sha(), "cmd": RED_LINE, "failed": ["t.a"], "at": "x"}))
        self.ok("command", "baseline", "G4", "--index", "1", "--failed", "t.a")

    def test_a_malformed_baseline_list_excuses_nothing(self):
        for bad in ("x", ["x"], [{"cmd": "npm test"}], [{"cmd": "npm test", "failed": ["t.a"], "repo": 3}]):
            self.init()
            self.red("npm test", "t.a")
            self.edit(lambda led: led.update(baselines=bad))
            r = self.pass_g4()
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn("malformed", r.stderr)
            self.assertNotIn("Traceback", self.etk("render").stderr)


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


class UnfulfilledReleaseTests(Release):
    def pushed(self):
        self.settled()
        self.allow("push")
        self.act("push", "--target", "feat/x")

    def test_an_authorized_merge_that_never_ran_blocks_complete(self):
        self.pushed()
        self.allow("merge")
        self.gate("G7")
        r = self.close()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("run act --action merge", r.stderr)
        self.assertIn("run skip --action merge --reason", r.stderr)
        self.assertEqual(self.ledger()["outcome"], "IN_PROGRESS")
        self.ok("check")  # a run still going is consistent
        self.ok("ready")
        self.edit(lambda led: led.update(outcome="COMPLETE"))
        r = self.etk("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("merge was authorized", r.stdout)

    def test_recording_the_step_settles_it_and_a_failed_one_does_not(self):
        for action in ("pr", "merge", "tag", "deploy"):
            self.pushed()
            target = ("--target", "staging") if action == "deploy" else ()
            self.allow(action)
            self.gate("G7")
            self.assertIn(f"{action} was authorized", self.close().stderr)
            self.act(action, *target, code="1")
            self.assertIn(f"{action} was authorized", self.close().stderr)
            self.act(action, *target)
            self.gate("G7")
            self.closes()

    def test_a_skip_names_the_step_and_says_why(self):
        self.pushed()
        self.allow("deploy", "deploy staging if tests pass", "--target", "staging", "--condition", "if tests pass")
        self.gate("G7")
        self.assertIn("run skip --action deploy --target staging", self.close().stderr)
        skip = ("skip", "--action", "deploy", "--target", "staging", "--reason")
        for reason in ("n/a", "later"):
            self.assertIn("--reason", self.refused(*skip, reason))
        for args in (("--action", "deploy"), ("--action", "deploy", "--target", "prod"), ("--action", "merge")):
            self.assertIn("nothing", self.refused("skip", *args, "--reason", "the staging host is down today"))
        for action in ("commit", "push", "rollback"):
            self.refused("skip", "--action", action, "--reason", "the staging host is down today")
        self.ok(*skip, "the staging host is down today")
        entry = self.ledger()["skipped"][0]
        self.assertEqual((entry["action"], entry["target"], entry["reason"]),
                         ("deploy", "staging", "the staging host is down today"))
        self.assertIn("the staging host is down today", self.ok("render").stdout)
        self.assertIn("nothing", self.refused(*skip, "recording the same skip twice"))
        self.closes()

    def test_a_step_asked_again_after_it_ran_is_owed_again(self):
        self.pushed()
        self.allow("deploy", "deploy to staging", "--target", "staging")
        self.act("deploy", "--target", "staging")
        self.edit(lambda led: (led["authorizations"][-1].update(granted_at="2000-01-01T00:00:00"),
                               led["actions"][-1].update(at="2000-01-01T00:00:01")))
        self.allow("deploy", "deploy the fix to staging again", "--target", "staging")
        self.gate("G7")
        self.assertIn("deploy staging was authorized", self.close().stderr)
        self.act("deploy", "--target", "staging")
        self.gate("G7")
        self.closes()

    def test_a_skip_does_not_cover_a_permission_recorded_in_the_same_second(self):
        self.pushed()
        self.allow("merge")
        self.ok("skip", "--action", "merge", "--reason", "the user wants to look first")
        self.allow("merge", "merge it after all")
        stamp = self.ledger()["skipped"][0]["at"]
        self.edit(lambda led: [a.update(granted_at=stamp) for a in led["authorizations"]])
        self.gate("G7")
        self.assertIn("merge was authorized", self.close().stderr)

    def test_a_skip_does_not_cover_a_later_permission_or_a_failed_attempt(self):
        self.pushed()
        self.allow("merge")
        self.ok("skip", "--action", "merge", "--reason", "the user wants to look first")
        self.edit(lambda led: led["skipped"][0].update(at="2000-01-01T00:00:00"))
        self.gate("G7")
        self.assertIn("merge was authorized", self.close().stderr)
        self.act("merge", code="1")
        self.ok("skip", "--action", "merge", "--reason", "the merge conflicts; the user will do it")
        self.assertIn("exited 1", self.close().stderr)

    def test_every_targeted_authorization_needs_its_target(self):
        self.pushed()
        self.allow("deploy", "deploy it")
        self.allow("deploy", "deploy staging", "--target", "staging")
        self.allow("deploy", "yes deploy staging", "--target", "Staging", source="answer")
        self.allow("deploy", "deploy production", "--target", "prod")
        self.act("deploy", "--target", "staging")
        self.gate("G7")
        err = self.close().stderr
        self.assertEqual(err.count("was authorized"), 1, err)
        self.assertIn("--target prod", err)
        self.ok("skip", "--action", "deploy", "--target", "prod", "--reason", "production waits for Monday")
        self.closes()

    def test_a_targeted_skip_does_not_cover_a_permission_without_a_target(self):
        self.pushed()
        self.allow("merge")
        self.allow("merge", "merge into main", "--target", "main")
        self.ok("skip", "--action", "merge", "--target", "main", "--reason", "main is frozen until Monday")
        self.gate("G7")
        self.assertIn("merge was authorized", self.close().stderr)
        self.ok("skip", "--action", "merge", "--reason", "nothing else to merge into today")
        self.closes()

    def test_a_profile_permission_and_other_actions_oblige_nothing(self):
        git(self.dir, "remote", "add", "origin", "https://github.com/acme/app.git")
        self.profile("set", "release.integrate", "pr")
        self.profile("set", "release.push", "auto")
        self.profile("confirm")
        self.pushed()
        self.ok("authorize", "--action", "pr", "--source", "profile", "--data", str(self.data))
        self.allow("commit")
        self.allow("rollback", "roll back if it breaks")
        self.gate("G7")
        self.closes()

    def test_a_report_only_run_says_why_too(self):
        self.init("--kind", "review")
        self.gate("G1", "G2", "G6")
        self.allow("merge", "merge if it is clean")
        self.assertIn("merge was authorized", self.close().stderr)
        self.ok("skip", "--action", "merge", "--reason", "a review run cannot release; a ship run will")
        self.closes()

    def test_older_ledgers_are_unchanged(self):
        self.pushed()
        self.allow("merge")
        self.gate("G7")
        self.edit(lambda led: (led.pop("ledger_version"), led.update(outcome="COMPLETE")))
        self.ok("check")
        self.edit(lambda led: led.update(outcome="IN_PROGRESS"))
        self.refused("skip", "--action", "merge", "--reason", "an older ledger needs no skip")

    def test_a_malformed_skip_covers_nothing(self):
        self.pushed()
        self.allow("merge")
        self.gate("G7")
        for bad in ("x", ["x"], [{"action": "merge"}], [{"action": "merge", "reason": "ok"}],
                    [{"action": "push", "reason": "long enough reason"}]):
            self.edit(lambda led: led.update(skipped=bad))
            r = self.close()
            self.assertEqual(r.returncode, 2, bad)
            self.assertNotIn("Traceback", r.stderr)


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
