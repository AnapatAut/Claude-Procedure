---
name: feedback
description: Print the devproc feedback log as one paste-ready block, de-duplicated and sorted by tag. Use when the owner wants to send feedback about devproc itself to its maintainers.
disable-model-invocation: true
---

Print the devproc feedback log.

1. Config: `.claude/devproc/config.json`. If `feedback.enabled` is not true, say the log is off and how to turn it on (`"feedback": {"enabled": true}`), then stop.
2. File: `feedback.file` (default `.claude/devproc/FEEDBACK.md`). Missing or empty: say "no entries yet" and stop.
3. Merge entries that describe the same issue: keep the lowest `F-nn`, list the other ids and all evidence ids.
4. Sort by tag: `gap`, then `friction`, then `works`; inside a tag, by id.
5. Write the block to a temporary file and run `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/guard.py" --scan-text <that file>`; also read it for local paths, host names, user names, emails and secrets the scan cannot know. Show any hit and ask before printing it. Exit 2 means the scan did not run: say so.
6. Print one fenced block, headed `devproc <version> feedback - <date>`, version from `${CLAUDE_PLUGIN_ROOT}/.claude-plugin/plugin.json`.

Never send, upload or post the log. The owner decides whether to share it.
