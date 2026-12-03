---
name: verify
description: Run the devproc re-verify checklist (typecheck, tests, lint, build, git status, leak scan, failure-mode check) and save raw output to the task's run/ folder. Use before every presentation, commit request or status post.
---

Re-verify checklist. Config: `.claude/devproc/config.json` (`commands.typecheck`, `test`, `lint`, `build`).

1. Evidence folder: `.claude/devproc/tasks/<CURRENT>/run/verify-<YYYYMMDD-HHMMSS>/` (no CURRENT: `.claude/devproc/run/verify-<...>/`).
2. For each configured command that is not empty, run it with `set -o pipefail` (no `-e`, so every check runs), full output to `<name>.log` in that folder, and record the exit code from the command itself, never after `| tail`. An empty command: ask the user once what to run, then save it in `config.json`.
3. Lint only touched files where the linter allows it: `git diff --name-only HEAD` plus untracked files.
4. `git status --porcelain` to `git-status.txt`. Every changed or untracked path must be one you intended; list any surprise.
5. Leak and privacy scan: `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/guard.py" --scan-worktree .` (uncommitted and untracked files, file names, the next commit's author) and `... --scan-unpushed .` (commits not on the upstream remote: lines, file names, binaries, messages, authors, new branch and tag names), output to `leak.txt`. Exit 0 = clean. Exit 1 = a hit: stop and fix before anything else. Exit 2 = the scan could NOT run (not a git repo, no commits, a bad `leakPatterns` or `privacyAllow` entry, an unreadable private-names list): report it as not run, never as clean. Before a first public push or a release, also run `--scan-history .` (every commit, branch and tag).
6. Tracker link, with a CURRENT task: `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" verify <task's TASK.md> <SHA from the first baseline .meta>`, output to `tracker.txt`. It checks the `- Ticket:` line and that every commit on this branch's own line since the baseline names one of the task's items as a whole word. Exit 1 = red. Exit 3 = no tracker set up: report it as not run. Exit 2 = could not run.
7. Failure-mode check, if the change touches a backend call: show in the code or by a test that a backend error surfaces as an error, never as an empty success.
8. Deletions: for every symbol removed in `git diff HEAD`, state where its callers went.
9. If you added a test or check in this step, prove it can fail: break the guarded code, run it, see red, restore, and record `sha256sum` of the restored file.

Report as a table: check, command, exit code, one-line summary, log path. Any non-zero exit is red; do not present the step as done. If you put these checks in a script, the script exits non-zero when any recorded exit code is non-zero; it never ends with a command that always succeeds (`cat checks.tsv`).
