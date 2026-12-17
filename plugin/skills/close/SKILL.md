---
name: close
description: Close a devproc task - draft the tracker close comment (header, what shipped, evidence, corrections, still open) with every number taken from commands, then ask the owner's one close click, which posts it, marks the task closed and sets shipped items Done. Use when a unit or task is verified and the user wants to close or report it.
argument-hint: "[ticket id]"
---

Draft a close comment for the tracker item `$ARGUMENTS` (default: the items on the `- Ticket:` line of the task's `TASK.md`; `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" verify <TASK.md>` checks that line). Name items as `tracker.py ref` prints them. The owner or the agent may run this skill (since 0.2.39): drafting is the agent's; closing the task and setting items Done happen only on the owner's click (item 36, item 42).

1. Run, and keep the outputs in `run/close-<YYYYMMDD-HHMMSS>/`: `git rev-parse HEAD`, `git branch --show-current`, `date -Iseconds`, `git grep -n TEMP-REMOVE`, the latest `/devproc:verify` results, the baseline diff summary. If `git grep` finds a marker, or the "Temporary code" list in `TASK.md` is not empty, stop: the task cannot close yet.
2. Draft with these sections:
   - Header: SHA, branch, date-time with offset.
   - What shipped: one line per change.
   - Evidence: each check with its result (no local paths, hostnames or user data in tracker text; name the check, not the folder).
   - Corrections to the plan: plan statements that turned out wrong, or "none".
   - Still open: each item with an owner or a tracker item (`tracker.py ref`), or "none".
3. Privacy: save the draft as `close.md` in that folder and run `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/guard.py" --scan-text <that file>`. Exit 1: remove what it names. Exit 2: the check did not run; say so.
4. Shipped: an item is shipped when the task's work is committed (no tracked file changed, HEAD a commit after the task's baseline), origin's default branch is at HEAD and, when origin has `v*` release tags, one of them is at HEAD (close right after the release, before any new commit). The hook reads origin itself at the click (`git ls-remote`); no network means no Done.
5. Show the draft and the scan result. Before the close question, re-read each item (`tracker.py read <id>` when set) and show its id, title and status in the chat text just before the question, and its id in the question's text (titles make the prompt too long for a phone, item 61): the click also confirms they are still the task's items (an id can be renumbered after a clash). If a read fails (exit 1 or 2), do not post; say so.
6. Ask one **Post question** for all items (skill `/devproc:decision`), with one line per item: `devproc post: <id> file=run/close-<YYYYMMDD-HHMMSS>/close.md`, and ` done` at the end of each item's line when the task is shipped and a `doneCommand` is set. Options:
   - `Post, close, Done (devproc)` (Recommended when shipped): every post, then the task closed, each `done` item set Done in its post's write;
   - `Post and close (devproc)` (Recommended when not shipped, or no `doneCommand`): every post, then the task closed;
   - `Post (devproc)`: post, keep the task open;
   - `Not yet`.
   The hook closes the task at the click ("Post and close" or "Post, close, Done"): it writes the CLOSED record (the guard frees `CURRENT` by it) and the `- Status: closed <date-time> at <SHA>` line itself. Never set the Status line yourself; leave `CURRENT` as it is. The hook's note gives one command per item, `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" post <id> <close.md> --sha256 <sha>`, with ` --done` for an item set Done: run each exactly, from the project's root, alone (tracker.py scans the file again, posts nothing on a hit, and refuses a file that changed since the click). If the hook found the task not shipped, its note says what is missing and no item is set Done: say so. With no `postCommand`: post only with a tool the owner has set up for the tracker, asked as a proceed gate.
7. With nothing to post, or after "Post (devproc)" once every post ran: ask a question, alone (never in the prompt of a Post question: the hook does not read it there), with the header `Close` and the options `Mark closed (devproc)` (Recommended) and `Not yet`; the hook closes the task on that click.
8. After posting, read each item back (`tracker.py read <id>` when set) and confirm the text landed (and Done, for a `done` item). A failed post (exit 1 or 2) or an unknown outcome: read the item back before anything else, never post again blindly, and say so: the task stays closed.
9. If the task ran in autonomous or unattended mode: run `devproc status` (it removes the switch files of a closed task and says so), and list the auto-taken decisions and any pause from `DECISIONS.md` in the close draft.
10. Never set an item to Done any other way: only the owner's "Post, close, Done (devproc)" click does, and only for a shipped task. "Ready for review" only with the evidence posted.
