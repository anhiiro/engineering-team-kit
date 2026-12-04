# Install, upgrade, roll back, uninstall

Everything here uses Claude Code's own plugin system. ETK doesn't ship an
installer script and never edits your settings files by hand. The `claude plugin`
commands add entries to your settings without overwriting what's there.

Requirements: Claude Code with plugin support (built and tested on 2.1.329), `git`, and
Python 3.12+ (the scripts and hook use the standard library only). It is found on `PATH` (`python3`, `python3.13`, `python3.12`, `python`), in the usual system folders, in `~/.local/bin/python3.12`, or in the folders pyenv, uv, asdf and mise install to. On Windows it also tries the `py` launcher and the folders the python.org installer, pyenv-win and uv use. If yours lives somewhere else, set `ETK_PYTHON=/path/to/python3.12`. Without one, the plugin's subagents are blocked by the guard until you install Python or disable the plugin, and the error message says how.

Linux, macOS and Windows work the same way. On Windows the plugin runs in Git Bash, which
Claude Code already needs there ([Git for Windows](https://git-scm.com/downloads/win)); WSL
isn't required.

## If Python 3.12+ is not found

The plugin needs it for its scripts and for the guard hook. Without it:

- The main session keeps working. Other plugins are not affected.
- The plugin's subagents are blocked (the guard fails closed), and `team` and the
  other commands show "Python 3.12+ not found" where the snapshot should be.

Fix it in one of these ways:

1. **Install it.** `brew install python@3.12`, `sudo apt install python3.12`,
   `winget install Python.Python.3.12`, `uv python install 3.12` or `pyenv install 3.12`.
   Restart Claude Code.
2. **Point to it.** If it is installed somewhere the plugin does not look, add this to
   `~/.claude/settings.json` and restart:

   ```json
   { "env": { "ETK_PYTHON": "/full/path/to/python3.12" } }
   ```

   On Windows a Windows path works too, with the backslashes doubled for JSON:
   `"C:\\Users\\<you>\\AppData\\Local\\Programs\\Python\\Python312\\python.exe"`.

   A path that doesn't run, or is older than 3.12, is skipped. The plugin then falls
   back to its normal search.
3. **Turn the plugin off** for now: `claude plugin disable engineering-team@engineering-team-kit`.

Limits:

- It looks only at `PATH`, the system folders, `$ETK_PYTHON`, `~/.local/bin/python3.12` and
  the pyenv, uv, asdf and mise folders under your home (on Windows also `py` and the
  python.org, pyenv-win and uv folders under your profile). `ETK_PYTHON`, `PYENV_ROOT` and
  `UV_PYTHON_INSTALL_DIR` count only as absolute paths (`C:\...` counts on Windows). A
  candidate must report that it is 3.12+ itself, not just exit 0, so the Microsoft Store
  `python3` stub is skipped. conda or a custom location needs `ETK_PYTHON`.
- It never downloads or installs Python, and never searches the project folder.
- If you can't install 3.12, there is no reduced mode. The guard is what lets subagents
  run safely, so the plugin stays off rather than run without it.

## 1. Install for yourself (all projects)

```bash
claude plugin marketplace add anhiiro/engineering-team-kit
claude plugin install engineering-team@engineering-team-kit
```

Restart Claude Code (or start a new session). Check it's there:

```bash
claude plugin list            # engineering-team@engineering-team-kit, enabled
```

In a session, type `/engineering-team:` and the five commands should autocomplete.

## 2. Pin a version

The repository is also its own marketplace. Releases are git tags (`v0.1.0`, …).
To pin, add the marketplace at a tag:

```bash
claude plugin marketplace add anhiiro/engineering-team-kit#v0.1.1
claude plugin install engineering-team@engineering-team-kit
```

The plugin's `version` field also pins: installed copies stay on that version until a
newer release bumps it and you update.

## 3. Install for a team (one project)

Commit this to the project's `.claude/settings.json` (merge with what's already there).
Anyone who trusts the project folder gets asked to install it:

```json
{
  "extraKnownMarketplaces": {
    "engineering-team-kit": {
      "source": { "source": "github", "repo": "anhiiro/engineering-team-kit" }
    }
  },
  "enabledPlugins": {
    "engineering-team@engineering-team-kit": true
  }
}
```

Or run `claude plugin install engineering-team@engineering-team-kit --scope project`,
which writes the `enabledPlugins` entry for you.

## 4. Local development

```bash
git clone https://github.com/anhiiro/engineering-team-kit ~/src/engineering-team-kit
cd /path/to/some/project
claude --plugin-dir ~/src/engineering-team-kit
```

`--plugin-dir` loads the plugin for that session only, straight from your checkout, so
edits apply on the next session start. Don't have the marketplace copy enabled at the same
time, or you'll see the commands twice. Disable it with
`claude plugin disable engineering-team@engineering-team-kit` while developing.

You can also add your checkout as a local marketplace:
`claude plugin marketplace add ~/src/engineering-team-kit`.

## 5. Upgrade

```bash
claude plugin marketplace update engineering-team-kit
claude plugin update engineering-team@engineering-team-kit
```

**To 0.5.0.**
- New `/engineering-team:readme` command. Nothing else changes in your repo.
- Python 3.12+ is now also found in pyenv, uv, asdf and mise folders, or through
  `ETK_PYTHON`; see [If Python 3.12+ is not found](#if-python-312-is-not-found).
- Subagents are now blocked from writing under `~/.claude` and the Python folders.

**To 0.4.0.**
- From 0.2.x you also get 0.3.0's floor: Python 3.12+.
- The default branch of this repo is now `master` (was `main`). If
  `marketplace update` fails, remove the marketplace and add it again
  (`claude plugin marketplace remove engineering-team-kit`, then the `add` above).
- New: the `team` skill, a per-developer workflow profile (kept in the plugin's data
  folder, never in your repo) and the conventions pack. Nothing changes in your repo
  until you run a task. Commit, push, PR and deploy happen only as your profile and
  your own words allow.
- To stay on the old behaviour, pin `#v0.3.0`.

Restart the session. Read `CHANGELOG.md` for what changed. Breaking changes to the
ledger format or command names will only come with a minor-version bump before 1.0
and a major bump after.

## 6. Roll back

Re-add the marketplace at the tag you want and reinstall:

```bash
claude plugin uninstall engineering-team@engineering-team-kit
claude plugin marketplace remove engineering-team-kit
claude plugin marketplace add anhiiro/engineering-team-kit#v0.1.0
claude plugin install engineering-team@engineering-team-kit
```

Run ledgers (`.etk/runs/`) and project notes (`docs/agent/`) live in your projects, not in
the plugin, so rolling back doesn't lose them.

## 7. Turn off or uninstall

```bash
claude plugin disable engineering-team@engineering-team-kit     # keep installed, turn off
claude plugin uninstall engineering-team@engineering-team-kit   # remove
claude plugin marketplace remove engineering-team-kit           # forget the marketplace
```

What stays behind in your projects (delete if you like): `.etk/` (run ledgers,
git-excluded through `.git/info/exclude`), the `.etk/` line in `.git/info/exclude`, and
any `docs/agent/*.md` files the Lead created.

## Environment notes

- **Windows**: hooks and skill commands run in Git Bash, as Claude Code does there. The
  plugin's subagents use the Bash tool; their PowerShell tool calls, and `cmd`, `powershell`,
  `pwsh` or `wsl` inside Bash, are blocked because the guard can't read those languages. The
  main session can use PowerShell as usual. WSL also works, and behaves like Linux.
- **No git**: works, but there is no worktree isolation (parallel workstreams run sequentially) and
  no diff-based review of uncommitted changes. The Lead will say so.
- **Headless (`claude -p`)**: works (the end-to-end tests run this way). Browser tools are
  usually not connected there, so UI gates end up `BLOCKED`.
- **Agent teams** (`CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS`) are not used. ETK runs on
  regular subagents so it works on default settings.
