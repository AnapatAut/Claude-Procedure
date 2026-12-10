---
name: present
description: Present a finished devproc step - the full presentation (diff, checks, mistakes, SAFE/CORRECT/SECURE, test steps, decisions, out-of-scope) written to the task's run/, a short form in chat - and stop. Use at the end of every step, before asking for approval or a commit.
---

Present the step. The full presentation goes to a file; the chat gets the short form. End the turn with the choice prompts (step 3), as the last thing.

1. Write the full presentation to the task's `run/present-<YYYYMMDD-HHMMSS>.md`, in exactly these sections:
   1. **Changes**: the diff hunks (changed lines plus 1-2 lines of context per hunk), file by file.
   2. **Checks**: the table from the last `/devproc:verify` run - check, exit code, summary, log path. Rerun it if code changed since.
   3. **Mistakes this step**: ledger rows added, with status labels, or "none".
   4. **SAFE / CORRECT / SECURE**, one line each:
      - SAFE: what could break for users or data, and why it does not.
      - CORRECT: which check or baseline compare proves the behaviour.
      - SECURE: auth, roles, tenant isolation, secrets, input handling touched or not.
   5. **Test it yourself**: numbered manual steps with full URLs or exact commands.
   6. **Decisions needed**: questions for the owner, each with a recommended option, or "none". For each recommendation say which of verify, planted defects and independent review ran on this exact state, and which did not.
   7. **Out of scope**: things noticed but not done, each with a proposed owner or tracker item (named as `tracker.py ref` prints it), or "none".
2. In chat, the short form (the owner reads on a phone; markdown bold shows in chat, not in the choice dialog):
   ```
   DONE: <step>, <one-line result>.        (RED: when a check is red)
   CHECKS: all green (<what ran>)          (or the red and skipped ones: <check> <exit or count> · ...)
   MISTAKES: A-nnn ...                     (only when rows were added)
   OUT OF SCOPE: <find> -> item N          (only when there are finds)
   ```
   No "Details:" line and no file path unless the owner must open it. Show the full presentation in chat when the owner asks for it, and at close.
3. Ask each decision with the choice prompt, one by one (skill `/devproc:decision`), then the proceed gate for the next step. In an autonomous run, skip the proceed gate when the mandate's range names the next step: go on to it.

Every number, SHA and `file:line` must come from a command run in this step. Do not commit, push or set anything to Done. Wait for the owner's answers.
