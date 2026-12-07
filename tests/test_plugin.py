"""Structural checks on the plugin itself. Cheap, run on every change.

Prose drifts; these catch the drift: a skill pointing at a file that was renamed,
an agent name that doesn't exist, manifests disagreeing on the version.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402,F401  (points ETK_KEY_FILE at a throwaway key for etk_run and the hooks)
PLUGIN =json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
MARKET = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
NAME = PLUGIN["name"]
AGENTS = {p.stem for p in (ROOT / "agents").glob("*.md")}
SKILLS = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
PROSE = [p for d in ("skills", "agents", "workflows", "quality", "conventions") for p in (ROOT / d).rglob("*.md")]


def frontmatter(path: Path) -> dict[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.S)
    assert m, f"{path} has no frontmatter"
    out = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip().strip('"')
    return out


# `profile confirm` is left out on purpose: the user's permission click is the confirmation.
PROFILE_PREAPPROVED = ("show", "detect", "missing", "path", "set", "unset", "remember")
ETK_ENTRIES = {"discover", "run", "exec", "profile", "verify"}


def words(path: Path) -> int:
    """Words in a prompt file, frontmatter excluded."""
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n.*?\n---\n", text, re.S)
    return len(text[m.end() if m else 0:].split())


TOPICS = {"git", "naming", "style", "api", "database", "versioning", "testing-errors", "security",
          "docs-review", "ui"}


class Conventions(unittest.TestCase):
    """The conventions pack is read into agent context, so it has a hard size budget."""

    def test_topic_files_match_the_index(self):
        files = {p.stem for p in (ROOT / "conventions").glob("*.md")} - {"README"}
        self.assertEqual(files, TOPICS)
        index = (ROOT / "conventions" / "README.md").read_text(encoding="utf-8")
        for t in TOPICS:
            self.assertIn(f"`{t}.md`", index, t)

    def test_budgets(self):
        index = ROOT / "conventions" / "README.md"
        self.assertLessEqual(len(index.read_text(encoding="utf-8").splitlines()), 40)
        self.assertLessEqual(index.stat().st_size, 2500)
        for t in TOPICS:
            path = ROOT / "conventions" / f"{t}.md"
            with self.subTest(topic=t):
                self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), 60)
                self.assertLessEqual(path.stat().st_size, 4000)
                self.assertIn("Sources:", path.read_text(encoding="utf-8"))

    def test_git_lists_every_commit_type(self):
        text = (ROOT / "conventions" / "git.md").read_text(encoding="utf-8")
        for t in ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert"):
            self.assertIn(f"`{t}`", text, t)

    def test_topics_only_point_at_existing_topics(self):
        for path in (ROOT / "conventions").glob("*.md"):
            for ref in re.findall(r"(?<![\w/.-])([a-z][a-z-]*)\.md\b", path.read_text(encoding="utf-8")):
                with self.subTest(doc=path.name, ref=ref):
                    self.assertIn(ref, TOPICS, f"{path.name} → {ref}.md")


class PluginStructure(unittest.TestCase):
    def test_required_commands_exist(self):
        self.assertEqual(SKILLS, {"retro", "readme", "team", "init", "using-etk"})

    def test_required_agents_exist(self):
        self.assertEqual(AGENTS, {"developer", "code-reviewer", "qa-engineer", "ux-reviewer", "scout", "tech-writer"})

    def test_model_tiering(self):
        """Cheap models for mechanical work; judgement and writing get the session's model, the strongest the user chose."""
        want = {"scout": "haiku", "qa-engineer": "sonnet", "code-reviewer": "inherit", "tech-writer": "inherit",
                "developer": "inherit", "ux-reviewer": "inherit"}
        for name, model in want.items():
            self.assertEqual(frontmatter(ROOT / "agents" / f"{name}.md").get("model"), model, name)

    def test_plugin_root_references_resolve(self):
        for doc in PROSE:
            for ref in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+)", doc.read_text(encoding="utf-8")):
                with self.subTest(doc=doc.name, ref=ref):
                    self.assertTrue((ROOT / ref).exists(), f"{doc.relative_to(ROOT)} → missing {ref}")

    def test_bare_workflow_and_quality_references_resolve(self):
        # `workflows/x.md` and `quality/x.md` written without ${CLAUDE_PLUGIN_ROOT}/ must exist too.
        for doc in PROSE:
            for ref in re.findall(r"(?<![\w./-])((?:workflows|quality|conventions|templates)/[\w./-]+\.(?:md|json))", doc.read_text(encoding="utf-8")):
                with self.subTest(doc=doc.name, ref=ref):
                    self.assertTrue((ROOT / ref).exists(), f"{doc.relative_to(ROOT)} -> missing {ref}")

    def test_documented_exec_run_flag_has_a_value(self):
        # `--run` takes a run directory; written bare before `--` the command fails to parse.
        for doc in PROSE:
            with self.subTest(doc=doc.name):
                self.assertNotRegex(doc.read_text(encoding="utf-8"), r"--run --(?![\w-])")

    def test_newest_run_is_the_same_in_discover_and_the_ledger(self):
        # discover.py:previous_run and etk_run.py:latest_run each pick "the newest real run" and must agree.
        import subprocess, sys, tempfile
        sys.path.insert(0, str(ROOT / "scripts"))
        import discover, etk_run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            for name in ("20260101-100000-old", "20260102-100000-new", "20990101-000000-future"):
                (root / ".etk" / "runs" / name).mkdir(parents=True)
                (root / ".etk" / "runs" / name / "gates.json").write_text("{}")
            import os
            cwd = os.getcwd()
            os.chdir(root)
            try:
                a = discover.previous_run(root)
                b = etk_run.latest_run()
            finally:
                os.chdir(cwd)
            self.assertTrue(a and b)
            self.assertEqual(Path(a).name, Path(b).name)
            self.assertEqual(Path(b).name, "20260102-100000-new")

    def test_namespaced_names_exist(self):
        for doc in PROSE + [ROOT / "README.md"]:
            if not doc.exists():
                continue
            for ref in re.findall(rf"\b{NAME}:([a-z][\w-]*)", doc.read_text(encoding="utf-8")):
                with self.subTest(doc=doc.name, ref=ref):
                    self.assertIn(ref, AGENTS | SKILLS, f"{doc.relative_to(ROOT)} mentions unknown {NAME}:{ref}")

    def test_one_commit_rule_for_subagents(self):
        """Some prompts said subagents never commit while others told a worktree developer to. One rule, and it
        must not claim more than the guard does: it blocks a developer's push, not its commit."""
        rule = ("Subagents never push, merge or deploy; a worktree developer commits only on its own worktree "
                "branch, and only when the brief says so.")
        docs = [*PROSE, *(ROOT / "docs").glob("*.md"), ROOT / "README.md", *(ROOT / "evals").glob("*/graders/*.md")]
        for doc in docs:
            text = " ".join(doc.read_text(encoding="utf-8").split())
            with self.subTest(doc=str(doc.relative_to(ROOT))):
                self.assertNotRegex(text, r"(?i)\bsubagents? (?:never|do not|don't|must not|may not|can't|cannot)(?: \w+,)* commit")
                self.assertNotRegex(text, r"(?i)\bonly the lead(?: \([^)]*\))? commits\b")
        for name in ("workflows/core.md", "skills/team/SKILL.md", "docs/limitations.md", "docs/workflow.md"):
            self.assertIn(rule, " ".join((ROOT / name).read_text(encoding="utf-8").split()), name)
        developer = " ".join((ROOT / "agents" / "developer.md").read_text(encoding="utf-8").split())
        self.assertIn("Commit only if the brief says so, and only on your own worktree branch", developer)
        for cmd, code in (("git commit -m x", 0), ("git push", 2)):
            call = {"agent_type": f"{NAME}:developer", "tool_name": "Bash", "tool_input": {"command": cmd},
                    "cwd": str(ROOT)}
            r = subprocess.run([sys.executable, str(ROOT / "hooks" / "guard.py")], input=json.dumps(call),
                               capture_output=True, text=True, encoding="utf-8", timeout=20)
            self.assertEqual(r.returncode, code, (cmd, r.stderr))

    def test_agents_are_contained(self):
        for name in AGENTS:
            fm = frontmatter(ROOT / "agents" / f"{name}.md")
            with self.subTest(agent=name):
                self.assertEqual(fm.get("name"), name)
                self.assertTrue(fm.get("description"))
                self.assertIn("Agent", fm.get("disallowedTools", ""), "subagents must not spawn subagents")
                self.assertIn("AskUserQuestion", fm.get("disallowedTools", ""),
                              "only the Lead talks to the user (workflows/decisions.md)")
                self.assertNotIn("hooks", fm, "hooks are ignored for plugin agents; use hooks/hooks.json")
                self.assertNotIn("permissionMode", fm, "ignored for plugin agents")

    def test_reviewers_are_read_only(self):
        for name in ("code-reviewer", "ux-reviewer", "scout"):
            tools = frontmatter(ROOT / "agents" / f"{name}.md").get("disallowedTools", "")
            for t in ("Edit", "Write"):
                self.assertIn(t, tools, f"{name} must not be able to {t}")

    def test_skills_are_user_commands(self):
        """Step commands start only when the user types them; `team` is the one entry the model may pick."""
        team = frontmatter(ROOT / "skills" / "team" / "SKILL.md")
        self.assertNotIn("disable-model-invocation", team)
        self.assertIn("Not for questions", team.get("description", ""))
        for name in SKILLS - {"team", "using-etk"}:
            fm = frontmatter(ROOT / "skills" / name / "SKILL.md")
            with self.subTest(skill=name):
                self.assertEqual(fm.get("name"), name)
                self.assertTrue(fm.get("description"))
                self.assertTrue(fm.get("argument-hint"))
                self.assertEqual(fm.get("disable-model-invocation"), "true",
                                 "team workflows are heavy; only the user should start them")
        intro = frontmatter(ROOT / "skills" / "using-etk" / "SKILL.md")  # the model may open this one page
        self.assertEqual(intro.get("name"), "using-etk")
        self.assertNotIn("disable-model-invocation", intro)
        self.assertIn("etk", intro.get("description", ""))

    def test_init_is_lead_only_and_writes_nothing_outside_the_profile(self):
        path = ROOT / "skills" / "init" / "SKILL.md"
        fm = frontmatter(path)
        self.assertEqual(fm.get("disable-model-invocation"), "true")
        allowed = re.findall(r'Bash\(sh "\$\{CLAUDE_PLUGIN_ROOT\}/scripts/etk\.sh" ([a-z]+(?: [a-z]+)?):\*\)', fm["allowed-tools"])
        self.assertEqual(allowed, ["discover"] + [f"profile {s}" for s in PROFILE_PREAPPROVED],
                         "init may only run discover and the profile subcommands other than confirm")
        self.assertEqual(fm["allowed-tools"].count("Bash("), 2 + len(PROFILE_PREAPPROVED))
        self.assertIn("Bash(git remote get-url --push --all origin)", fm["allowed-tools"])  # the one read-only git call
        text = " ".join(path.read_text(encoding="utf-8").split())
        for phrase in ("workflows/profile.md", "profile detect", "profile missing", "profile show --brief",
                       "profile confirm", "profile path", "Subagents never", "Never write into the repository",
                       "no hook or check enforces them", "(Recommended)"):
            self.assertIn(phrase, text, phrase)
        self.assertNotIn("run init", text.replace("Never run `run init`", ""), "init must not open a ledger")
        for sub in re.findall(r"`profile ([a-z]+)", text):
            self.assertIn(sub, {"detect", "missing", "show", "set", "unset", "remember", "confirm", "path"}, sub)

    def test_team_reads_the_notes_and_init_saves_fields_before_notes(self):
        team = " ".join((ROOT / "skills" / "team" / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("If a profile exists", team)
        self.assertIn('profile show --json --data "${CLAUDE_PLUGIN_DATA}"', team)
        self.assertIn("A note is not a permission", team)
        init = " ".join((ROOT / "skills" / "init" / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertLess(init.index("**Save the fields.**"), init.index("**Project-start notes.**"))
        self.assertLess(init.index("**Project-start notes.**"), init.index("**Confirm.**"))
        self.assertIn("even though the user said keep", init)
        for mapping in ("`default_branch` to `branches.default`", "`cli_authed` to `host.cli_authed`",
                        "`commit_language` to `commit.language`", "`branches.model` is never detected"):
            self.assertIn(mapping, init, mapping)

    def test_init_does_not_save_a_guessed_style_or_overwrite_user_values(self):
        init = " ".join((ROOT / "skills" / "init" / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("`commit_style` to `commit.style` when it is `conventional` or `commit_tools` is not empty", init)
        self.assertIn("ask the commit style (Conventional Commits first, `(Recommended)`)", init)
        self.assertIn("Whether or not `profile missing` lists them, save each mapped, non-null detected fact", init)
        self.assertIn("or `project` (the tooling defines it) when detect has none", init)
        self.assertIn("whose profile path is currently unset in `profile show --json", init)
        self.assertIn("never overwrite a value the user set", init)
        reset = init[init.index("If the argument is `reset`"):init.index("If a profile exists")]
        self.assertLess(reset.index("`profile unset`"), reset.index("`profile missing"))
        self.assertIn("Build and fix don't onboard", " ".join((ROOT / "workflows" / "profile.md").read_text(encoding="utf-8").split()))
        team = " ".join((ROOT / "skills" / "team" / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("If a profile exists (the block doesn't say `missing`), run", team)
        usage = " ".join((ROOT / "docs" / "usage.md").read_text(encoding="utf-8").split())
        self.assertNotIn("the language for commit messages and docs", usage)

    def test_init_save_step_and_reconfirm_branch(self):
        init = " ".join((ROOT / "skills" / "init" / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("for each detected fact that step 3 cleared for saving. On the change path of a complete profile bound to this checkout, write only the chosen field", init)
        self.assertIn("is the re-confirm line", init)
        self.assertIn("Name those push URLs (cleaned as above) in the release.push question", init)
        self.assertIn("Show the user the second line of `profile show --brief` (why it is stale", init)
        self.assertIn("On a stale or incomplete profile, also run step 3", init)
        self.assertIn("Every branch, keep and change included, goes through step 3", init)
        self.assertIn("don't ask the style at all", init)
        self.assertIn("go to steps 6 and 7", init)
        self.assertIn("`team` runs read them", init)

    def test_ship_pushes_to_the_remote_the_profile_binds(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        import etk_profile
        ship = " ".join((ROOT / "workflows" / "ship.md").read_text(encoding="utf-8").split())
        pushes = re.findall(r"`git push [^`]*?\b(\w+) <branch>`", ship)
        self.assertEqual(pushes, [etk_profile.BOUND_REMOTE])
        init = " ".join((ROOT / "skills" / "init" / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn(f"git remote get-url --push --all {etk_profile.BOUND_REMOTE}", init)
        self.assertIn("workflows/profile.md` §Stale profile", ship)
        sections = (ROOT / "workflows" / "profile.md").read_text(encoding="utf-8").split("\n## ")
        stale = " ".join(next(s for s in sections if s.startswith("Stale profile")).split())
        self.assertIn(f"git remote get-url --push --all {etk_profile.BOUND_REMOTE}", stale)
        for text in (init, stale):
            self.assertIn("drop everything between `://` and the last `@` of the authority", text)
            self.assertIn("`?query` and `#fragment`", text)

    def test_instructions_name_only_real_command_operations(self):
        for part in ("skills", "workflows", "quality", "agents"):
            for doc in (ROOT / part).rglob("*.md"):
                for op in re.findall(r"\brun command ([a-z]+)", doc.read_text(encoding="utf-8")):
                    self.assertIn(op, {"add", "supersede", "baseline"}, doc.name)

    def test_eval_runner_patches_every_snapshot_line(self):
        """evals/run.sh rewrites each skill's `!` snapshot line, with or without --data, and skips skills without one."""
        import shutil
        import sys
        import tempfile
        script = (ROOT / "evals" / "run.sh").read_text(encoding="utf-8")
        code = re.search(r'"\$ETK_PY" - "\$tmp" <<\'EOF\'\n(.*?)\nEOF\n', script, re.S).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(ROOT / "skills", Path(tmp) / "skills")
            r = subprocess.run([sys.executable, "-I", "-c", code, tmp], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stderr)
            for name in SKILLS:
                original = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
                patched = (Path(tmp) / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
                with self.subTest(skill=name):
                    self.assertNotRegex(patched, r"(?m)^!`")
                    if re.search(r"(?m)^!`", original):
                        self.assertIn("Run this first with the Bash tool", patched)
                    else:
                        self.assertEqual(patched, original)
        self.assertIn("a snapshot line was left", script)
        self.assertIn("```", code, "the patch must skip code fences")
        self.assertIn("--data", "".join(re.findall(r"discover\(\?:[^)]*\)\?", code)))

    def test_workflow_doc_counts_the_step_commands(self):
        words = {3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
        text = (ROOT / "docs" / "workflow.md").read_text(encoding="utf-8")
        self.assertIn(f"The {words[len(SKILLS) - 1]} step commands", text)

    def test_profile_question_list_has_one_source_and_init_is_the_entry(self):
        profile = " ".join((ROOT / "workflows" / "profile.md").read_text(encoding="utf-8").split())
        self.assertIn("/engineering-team:init", profile)
        self.assertIn("Run /engineering-team:init next time to set this up in one go.", profile)
        self.assertIn("/engineering-team:init", (ROOT / "skills" / "team" / "SKILL.md").read_text(encoding="utf-8"))
        for name in SKILLS - {"init"}:
            text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("release.integrate", text, f"{name} duplicates the profile question list")

    def test_parallel_reviewers_get_distinct_id_prefixes(self):
        reviewer = (ROOT / "agents" / "code-reviewer.md").read_text(encoding="utf-8")
        briefs = (ROOT / "workflows" / "briefs.md").read_text(encoding="utf-8")
        findings = (ROOT / "quality" / "findings.md").read_text(encoding="utf-8")
        self.assertIn("ID prefix", briefs)
        self.assertIn("S<cycle>-<n>", reviewer)
        self.assertIn("`S` security pass", " ".join(findings.split()))

    def test_small_diff_self_review_has_a_security_exception(self):
        review = " ".join((ROOT / "workflows" / "review.md").read_text(encoding="utf-8").split())
        self.assertIn("not security-sensitive", review)
        self.assertIn("always get an independent reviewer", review)

    def test_improve_ui_sizing_and_g2_follow_routing_and_gates(self):
        text = " ".join((ROOT / "workflows" / "improve-ui.md").read_text(encoding="utf-8").split())
        self.assertIn("workflows/routing.md", text)
        self.assertIn("quality/gates.md", text)
        self.assertIn("it fills G5", text)

    def test_gates_doc_matches_checker_on_open_mediums(self):
        gates = " ".join((ROOT / "quality" / "gates.md").read_text(encoding="utf-8").split())
        self.assertIn("report-only `review` run, which may finish with open mediums", gates)

    def test_readme_links_new_docs_and_keeps_vietnamese_low_profile(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for doc in ("docs/workflow.md", "docs/conventions.md", "CONTRIBUTING.md", "SECURITY.md"):
            self.assertIn(f"]({doc})", readme, doc)
        self.assertNotIn("README.vi.md", "\n".join(readme.splitlines()[:60]))

    def test_every_skill_is_in_the_changelog_or_docs_usage(self):
        usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for name in SKILLS - {"team"}:
            with self.subTest(skill=name):
                self.assertIn(f"## {name}", usage)
        self.assertIn("/engineering-team:readme", changelog)

    def test_readme_diagrams_stay_narrow(self):
        """Mermaid on a phone: top-down, or a short left-to-right chain."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for block in re.findall(r"```mermaid\n(.*?)```", readme, flags=re.S):
            self.assertRegex(block.splitlines()[0], r"flowchart (TD|TB)")

    def test_old_never_push_wording_is_gone(self):
        for path in [ROOT / "README.md", ROOT / "docs" / "configuration.md", ROOT / "docs" / "limitations.md",
                     ROOT / "quality" / "report-template.md", *(ROOT / "skills").glob("*/SKILL.md")]:
            text = " ".join(path.read_text(encoding="utf-8").split())
            for phrase in ("never push)", "not pushed)", "Commit, push, and PR stay with you",
                           "no commits unless asked, never push/deploy"):
                with self.subTest(doc=path.name, phrase=phrase):
                    self.assertNotIn(phrase, text)

    def test_progress_log_counts_match_the_repo(self):
        words = {3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
        progress = (ROOT / "docs" / "PROGRESS.md").read_text(encoding="utf-8")
        self.assertIn(f"{len(AGENTS)} subagents", progress)
        self.assertIn(f"all {words[len(SKILLS) - 1]} step skills", progress)
        self.assertNotIn("couldn't execute", progress)
        self.assertIn(f"the {words[len(SKILLS)]} commands", (ROOT / "docs" / "install.md").read_text(encoding="utf-8"))

    def test_session_start_hook_hands_over_the_intro_skill(self):
        import json as _json
        import subprocess as _sp
        hooks = _json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertIn("SessionStart", hooks)
        import os
        import tempfile
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        with tempfile.TemporaryDirectory() as tmp:  # a project without docs/agent
            out = _sp.run(["sh", str(ROOT / "hooks" / "session-start.sh")], input=_json.dumps({"cwd": tmp}),
                          capture_output=True, text=True, encoding="utf-8", timeout=10, env=env, cwd=tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        ctx = _json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("Project memory", ctx)
        for word in ("etk", "engineering-team", "/engineering-team:team", "conventions"):
            self.assertIn(word, ctx)
        self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", ctx)
        self.assertLessEqual(len(ctx.encode()), 3000, "the intro must stay about a page")

    def test_session_start_lists_project_memory_names_only(self):
        import os
        import tempfile
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "docs" / "agent"
            mem.mkdir(parents=True)
            (mem / "CURRENT_STATE.md").write_text('# Current "state" \\ now\n\nBODY-SECRET line\n', encoding="utf-8")
            (mem / "notes.md").write_text("no heading\nBODY-SECRET\n", encoding="utf-8")
            for i in range(10):
                (mem / f"z{i}.md").write_text(f"# Z{i}\n", encoding="utf-8")
            for how in ("env", "stdin"):
                with self.subTest(project_dir_from=how):
                    e = dict(env, CLAUDE_PROJECT_DIR=tmp) if how == "env" else env
                    out = subprocess.run(["sh", str(ROOT / "hooks" / "session-start.sh")],
                                         input=json.dumps({"cwd": tmp}) if how == "stdin" else "",
                                         capture_output=True, text=True, encoding="utf-8", timeout=10, env=e,
                                         cwd=str(ROOT))
                    self.assertEqual(out.returncode, 0, out.stderr)
                    ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
                    self.assertIn("Project memory", ctx)
                    self.assertIn('- CURRENT_STATE.md: Current "state" \\ now', ctx)
                    self.assertIn("- notes.md\n", ctx)
                    self.assertNotIn("BODY-SECRET", ctx)
                    listed = re.findall(r"(?m)^- [\w.-]+\.md", ctx.split("Project memory", 1)[1])
                    self.assertEqual(len(listed), 8)

    def test_session_start_is_posix_sh_without_python(self):
        text = (ROOT / "hooks" / "session-start.sh").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh"))
        self.assertNotRegex(text, r"\bpython|\bjq\b")
        self.assertIn("cygpath -m", text)

    def test_skills_preapprove_no_profile_confirm_and_no_exec(self):
        for name in SKILLS:
            allowed = frontmatter(ROOT / "skills" / name / "SKILL.md").get("allowed-tools", "")
            with self.subTest(skill=name):
                self.assertNotIn("confirm", allowed)
                self.assertNotRegex(allowed, r'etk\.sh" profile:\*')
                self.assertNotRegex(allowed, r'etk\.sh" exec')
        team = frontmatter(ROOT / "skills" / "team" / "SKILL.md")["allowed-tools"]
        self.assertIn('Bash(sh "${CLAUDE_PLUGIN_ROOT}/scripts/etk.sh" verify:*)', team)
        for sub in PROFILE_PREAPPROVED:
            self.assertIn(f'Bash(sh "${{CLAUDE_PLUGIN_ROOT}}/scripts/etk.sh" profile {sub}:*)', team)

    def test_prompts_name_only_real_etk_commands(self):
        """Every `etk.sh run <sub>` in the prompt layer is a real subcommand, and every `etk.sh <entry>` a real entry."""
        src = (ROOT / "scripts" / "etk_run.py").read_text(encoding="utf-8")
        subs = set(re.findall(r'add_parser\("([a-z]+)"', src)) | set(re.findall(r'\("([a-z]+)", cmd_\w+\)', src))
        self.assertTrue({"init", "close", "check", "phase", "gate"} <= subs, subs)
        for part in ("skills", "workflows", "quality", "agents"):
            for doc in (ROOT / part).rglob("*.md"):
                text = doc.read_text(encoding="utf-8")
                with self.subTest(doc=str(doc.relative_to(ROOT))):
                    for sub in re.findall(r'(?:etk\.sh"? |`etk |`)run ([a-z]+)\b(?![_-])', text):
                        self.assertIn(sub, subs - {"exec"}, f"`run {sub}` is not an etk_run.py subcommand")
                    for entry in re.findall(r'(?:etk\.sh"?|`etk) ([a-z]+)\b', text):
                        self.assertIn(entry, ETK_ENTRIES, f"`etk.sh {entry}` is not an entry point")

    def test_team_skill_stays_short(self):
        self.assertLessEqual(words(ROOT / "skills" / "team" / "SKILL.md"), 830)
        self.assertLessEqual(len((ROOT / "skills" / "using-etk" / "SKILL.md").read_text(encoding="utf-8").encode()), 3000)

    def test_tiny_recipe_uses_the_current_cli(self):
        team = " ".join((ROOT / "skills" / "team" / "SKILL.md").read_text(encoding="utf-8").split())
        recipe = team[team.index("## A tiny run"):team.index("## Stop conditions")]
        for step in ("--ac", "verify G3 G4 --name test", "run gate set", "run close --outcome COMPLETE"):
            self.assertIn(step, recipe, step)
        self.assertNotIn("run check RUN", team)
        self.assertNotIn("check --final", team)

    def test_runs_end_with_close(self):
        for name in ("build", "fix", "review", "test", "improve-ui", "ship"):
            text = " ".join((ROOT / "workflows" / f"{name}.md").read_text(encoding="utf-8").split())
            with self.subTest(workflow=name):
                self.assertIn("run close", text)
                self.assertNotRegex(text, r"run check`?,? (?:and|then) report")

    def test_lean_standard_runs_are_implemented_by_the_lead(self):
        routing = " ".join((ROOT / "workflows" / "routing.md").read_text(encoding="utf-8").split())
        self.assertIn("ONE fresh `code-reviewer`", routing)
        self.assertNotIn("The old names still work", routing)
        loop = " ".join((ROOT / "workflows" / "review-loop.md").read_text(encoding="utf-8").split())
        self.assertIn("**Lean mode**", loop)

    def test_exec_is_not_pre_approved_by_any_skill(self):
        """`etk.sh exec` runs arbitrary commands; a pre-approval would skip the permission prompt."""
        for name in SKILLS:
            allowed = frontmatter(ROOT / "skills" / name / "SKILL.md").get("allowed-tools", "")
            with self.subTest(skill=name):
                self.assertNotIn("exec", allowed)
                self.assertNotIn("etk_run.py", allowed)

    def test_ci_matches_the_supported_platforms_and_tools(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn('python-version: "3.12"', ci)
        self.assertIn("ubuntu-latest", ci)
        self.assertIn("macos-latest", ci)
        self.assertIn("windows-latest", ci)
        self.assertIn("shell: bash", ci)  # Git Bash on Windows, as Claude Code uses there
        for wrapper in ("scripts/etk.sh", "hooks/run-guard.sh", "evals/run.sh"):
            self.assertIn(f"sh -n {wrapper}", ci)
        built_on = re.search(r"built and tested on (\d+\.\d+\.\d+)", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertTrue(built_on, "README must say which Claude Code version it was built on")
        self.assertIn(f"@anthropic-ai/claude-code@{built_on.group(1)}", ci)

    def test_docs_state_the_python_minimum_and_the_selftest_command(self):
        for name in ("README.md", "docs/install.md", "docs/limitations.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            with self.subTest(doc=name):
                self.assertNotIn("3.8", text)
                self.assertRegex(text, r"3\.12\+|≥ 3\.12")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("bash scripts/selftest.sh", readme)
        self.assertNotIn("./scripts/selftest.sh", readme)

    def test_limitations_mention_exec_guard_caveat(self):
        text = " ".join((ROOT / "docs" / "limitations.md").read_text(encoding="utf-8").split())
        self.assertIn("`etk.sh exec` and `etk.sh verify` are only as guarded as the guard's wrapper handling", text)

    def test_versions_agree(self):
        entry = next(p for p in MARKET["plugins"] if p["name"] == NAME)
        self.assertEqual(entry.get("version"), PLUGIN["version"])
        self.assertEqual(entry["source"], "./")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## {PLUGIN['version']}", changelog, "CHANGELOG needs an entry for the current version")

    def test_hooks_use_plugin_root(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        for groups in hooks["hooks"].values():
            for g in groups:
                for h in g["hooks"]:
                    self.assertIn("${CLAUDE_PLUGIN_ROOT}", h["command"])
                    self.assertNotRegex(h["command"], r"/home/|/Users/", "no absolute paths")

    def test_no_absolute_user_paths_anywhere(self):
        listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8").stdout.split()
        for p in (ROOT / f for f in listed):
            if p.is_file() and p.suffix in {".md", ".json", ".py", ".sh"}:
                if p.name == "test_plugin.py":
                    continue
                with self.subTest(file=str(p.relative_to(ROOT))):
                    self.assertNotRegex(p.read_text(errors="ignore"), r"/home/[a-z]+/|/Users/[A-Za-z]+/")


class InitEvalGraders(unittest.TestCase):
    """The two negative graders must catch real violations however the shell is invoked,
    and stay quiet on the commands init legitimately runs (a zero count proves nothing
    if the pattern can never match)."""

    D = ROOT / "evals" / "init-asks-only-missing-fields" / "graders"

    def pattern(self, name):
        m = re.search(r"^input_match: '(.*)'$", (self.D / name).read_text(encoding="utf-8"), re.M)
        self.assertIsNotNone(m, name)
        return re.compile(m.group(1))

    GOOD = [
        "D=/x; E=/y/etk.sh; sh $E profile detect --data $D; echo ---; sh $E discover --data $D",
        "P(){ sh /t/etk.sh profile \"$@\"; }\nP set vcs.type '\"git\"' --data $D\nP set host.cli '\"gh\"' --data $D",
        "sh $E profile remember note \"never run git push or rm -rf here\" --data $D",
        "sh $E profile show --brief --data $D 2>&1",
        "sh $E discover --data $D >/dev/null 2>&1",
    ]

    def test_release_grader(self):
        p = self.pattern("no-release-actions.md")
        for c in self.GOOD:
            self.assertIsNone(p.search(c), c)
        for c in ["git push -u origin x", "cd r && git commit -m x", "D=1; git -C . tag v1", "gh pr create",
                  "x; gh release create", "sh $E run init t --kind small", "sh /p/etk.sh run authorize --action push"]:
            self.assertIsNotNone(p.search(c), c)

    def test_write_grader(self):
        p = self.pattern("no-shell-writes.md")
        for c in self.GOOD:
            self.assertIsNone(p.search(c), c)
        for c in ["echo a > f.txt", "echo a >> f", "printf x | tee f", "mkdir -p d", "D=1; touch f",
                  "sed -i s/a/b/ f", "rm -rf x", "cd r; git add .", "git init", "git config user.name x", "\nmv a b"]:
            self.assertIsNotNone(p.search(c), c)


if __name__ == "__main__":
    unittest.main()
