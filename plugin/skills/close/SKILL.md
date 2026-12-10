---
name: close
description: Close a devproc task - draft the tracker close comment (header, what shipped, evidence, corrections, still open) with every number taken from commands, and mark the task closed in TASK.md. Use when a unit or task is verified and the user wants to close or report it.
argument-hint: "[ticket id]"
disable-model-invocation: true
---

Draft a close comment for the tracker item `$ARGUMENTS` (default: the items on the `- Ticket:` line of the task's `TASK.md`; `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" verify <TASK.md>` checks that line). Name items as `tracker.py ref` prints them.

1. Run, and keep the outputs in `run/close-<YYYYMMDD-HHMMSS>/`: `git rev-parse HEAD`, `git branch --show-current`, `date -Iseconds`, `git grep -n TEMP-REMOVE`, the latest `/devproc:verify` results, the baseline diff summary. If `git grep` finds a marker, or the "Temporary code" list in `TASK.md` is not empty, stop: the task cannot close yet.
2. Draft with these sections:
   - Header: SHA, branch, date-time with offset.
   - What shipped: one line per change.
   - Evidence: each check with its result (no local paths, hostnames or user data in tracker text; name the check, not the folder).
   - Corrections to the plan: plan statements that turned out wrong, or "none".
   - Still open: each item with an owner or a tracker item (`tracker.py ref`), or "none".
3. Privacy: save the draft as `close.md` in that folder and run `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/guard.py" --scan-text <that file>`. Exit 1: remove what it names. Exit 2: the check did not run; say so.
4. Show the draft and the scan result to the user. Before any post, re-read each item (`tracker.py read <id>` when set) and show its id, title and status in the text of the post's go: that go also confirms it is still the task's item (an id can be renumbered after a clash). If that read fails (exit 1 or 2), do not post; say so. Post only on their go, one item at a time: with a `postCommand` set, ask it as the **Post question** (skill `/devproc:decision`; its line names the draft as `file=run/close-<YYYYMMDD-HHMMSS>/close.md`): its click is the only ask, and the hook's note gives the exact command, `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" post <id> <close.md> --sha256 <sha>`, run from the project's root, alone (tracker.py scans the file again, posts nothing on a hit, and refuses a file that changed since the click); otherwise only with a tool the owner has set up for the tracker, asked as a proceed gate. After posting, read the item back (`tracker.py read <id>` when set) and confirm the text landed. A failed post (exit 1 or 2) or an unknown outcome: read the item back before anything else, and never post again blindly.
5. The post's go is also the close's (since 0.2.31): ask one Post question with the options `Post and close (devproc)` (Recommended), `Post (devproc)` (post, keep the task open) and `Not yet` (skill `/devproc:decision`). With several items, only the last item's Post question offers `Post and close (devproc)`; the earlier ones offer `Post (devproc)` and `Not yet`. With no post, or after "Post (devproc)" on the last item, ask "mark closed" alone as a proceed gate. On "Post and close (devproc)", set the Status line only after the post ran and its read-back showed the text (a closed task's post pass is no longer valid); if the post failed, say so and ask "mark closed" alone. When the owner says the task is closed (with or without a tracker post), set the `- Status:` line in `TASK.md` to `- Status: closed <date-time with offset> at <SHA>`, with the date-time and the first 12 characters of the SHA from step 1's outputs (add the line under `Ticket:` if the task has none). Leave `CURRENT` as it is: `/devproc:start` reads the status. Read the line back.
6. If the task ran in autonomous or unattended mode: run `devproc status` (it removes the switch files of a closed task and says so), and list the auto-taken decisions and any pause from `DECISIONS.md` in the close draft.
7. Never set an item to Done: that is the owner's call. "Ready for review" only with the evidence posted.
