---
name: decision
description: Ask the owner a question with the choice prompt, and record the answer in the task's DECISIONS.md - a ruling or an allowed difference (quoted, dated, stable id) or a proceed gate (one line). Use for every owner question - a product or scope ruling, an expected change, or a go for a step, apply, push or close.
argument-hint: "<short question or change>"
---

Record a decision for: `$ARGUMENTS`.

1. File: `.claude/devproc/tasks/<CURRENT>/DECISIONS.md`. No CURRENT file: ask the user to run `/devproc:start` first, or to name the task folder.
2. Only the owner's own words count. If the owner has not answered yet, ask first, with the host's choice tool (Claude Code: AskUserQuestion; free text only when the host has none):
   - One question per prompt. Several open questions: ask them one by one, each in its own prompt. The only exceptions are devproc's named pairs, asked as two questions in one prompt: Mode + Mandate (`/devproc:start`, `/devproc:mode`) and Post + mark closed (`/devproc:close`).
   - Short text, for a phone: the question text starts with a CAPS line for the result (DONE, RED, READY, STOP, RULING), then a CHECKS line when checks ran (`CHECKS: verify 0 · planted 12/12 · review none`), a blank line, then the question in one line. No "Details:" line. Option labels of a few words; descriptions of one short line. Markdown does not show in the dialog; line breaks do.
   - 2-4 real options. The recommended one comes first, its label ending in "(Recommended)": the best option that is clean and safe. When the best one overall is not clean or safe, recommend the clean, safe one and say in the other's description what it gains and risks.
   - Each option has a one-line description of what happens if it is chosen. Keep the host's own free-text answer ("Other"); never add a fake "Other" option.
   - The prompt can hide earlier text, so make it stand alone: name the task or item, and say in the CHECKS line which of verify, planted defects and independent review ran on the state you recommend.
   - Two kinds. A **proceed gate** (go for a step, apply, commit, push, deploy, close, mark closed): header `Proceed?`, the question line (after the CAPS lines) starts with "How to proceed:", options such as "<do the step> (Recommended)", "Wait", and "Undo" where it applies. A **decision** (product, scope, design, a file's content): a short topic header (at most 12 characters).
   - The go for a `git push` is the **Push question**: header exactly `Push`; the question says what is pushed and what was checked, and carries one line `devproc push: <remote> <ref>=<sha> [<ref>=<sha> ...]` (each sha as `git rev-parse <ref>` prints it, now); options exactly `Push (devproc)` (Recommended, when it is the clean, safe choice) and `Not yet`. A hook reads the owner's pick: on "Push (devproc)" it records a one-time pass for 10 minutes, and its note gives the command to run, `git push <remote> <ref> ...`, plain and alone (no `-u`, no other options); the guard then lets that push through once without a second ask. Every answer first removes an earlier pass. No pass is given when certain git settings would change where or what the push sends (the hook's note names them): then the push asks as usual. The note names the push URL; tell the owner where the push went. On "Push (devproc)" the hook writes the gate line itself; record any other answer as a gate line.
   - Commit and push in one prompt: when the next step is "commit, then push", ask one Push question instead of a commit gate and a push go. Stage the commit's files first (explicit paths), then put one line `devproc commit+push: <remote> <branch> tree=<git write-tree, now> parent=<git rev-parse <branch>, now>` in it (instead of the `devproc push:` line), and name the commit message in the question. The owner's "Push (devproc)" is the commit's word and the push's go: commit the staged files as one commit, then run the plain `git push <remote> <branch>` the hook's note names; the guard lets it through once only if the pushed commit has exactly that tree and that parent. Tag and release keep their own prompt.
   - The go for a tracker post (`tracker.py post`) is the **Post question**: header exactly `Post`; the question names the item (id, title and status from `tracker.py read`) and carries one line `devproc post: <id> sha256=<sha256sum of the file, now>`; options exactly `Post (devproc)` (Recommended, when it is the clean, safe choice) and `Not yet`. On "Post (devproc)" the hook records a one-time pass for 10 minutes (the item, the file's sha256, `config.json` pinned) and its note gives the command: `python3 -I <tracker.py> post <id> <file> --sha256 <sha>`, run from the project's root, alone; the guard lets exactly that post through once. Every Post answer first removes an earlier pass. The hook writes the gate line on "Post (devproc)"; record any other answer as a gate line. At close it is asked together with "mark closed" (a named pair).
   - Open values (item ids, a command, a reason): offer the likely values as options; the owner types any other in the host's free-text answer.
   - In an autonomous run, skip a proceed gate the written mandate in `TASK.md` covers, and a next-step menu while the mandate's range names the next step. Never skip a stop-list item (`10-modes.md`), a ruling or a product question.
   - In an unattended run (`Mode: unattended`, `devproc status` says on), do not ask: take the Recommended option and record it as below, with `Answer: auto-taken (unattended): "<label>"`, or a gate line ending `auto-taken (unattended)`. Never auto-take a hard stop (`10-modes.md`), or the commit gate's question about an untracked file you did not make or a path flagged assume-unchanged or skip-worktree: ask it.
   - A dismissed prompt is no answer: do not go on. A message the owner writes instead counts only if it answers this question; an unclear or unrelated message ("ok", another topic) is no answer: ask again. "Proceed" in the owner's own words still means apply, verify and present, never commit.
   Do not record your own guess as an answer.
3. A decision's id: highest existing `D-nn` + 1, two digits. A gate line has no id.
4. A proceed gate: append one line at the end of "## Gates" (add that section at the end of the file if it is missing, as in tasks made before 0.2.8): `- <date-time with offset> <gate>: "<chosen label or the owner's words>"`. Then go to step 7.
5. A decision: append at the end of "## Rulings", before "## Gates":
   ```
   ### D-nn (YYYY-MM-DD): <question>
   - Options: ...
   - Recommended: ...
   - Answer (quoted): "<the chosen label, plus any text the owner typed>"
   ```
   For an allowed difference, also append one row to the "Expected changes" table with the same date and "approved by".
   For many new or changed files (a new project, a large addition): draft the rows from `git diff --name-status` (plus untracked files) with "approved by: pending", show them, and fill in "approved by" only after the owner's answer.
6. Never edit an older entry or gate line. A change of mind is a new dated note under the old entry: `- YYYY-MM-DD amended: "<words>" (see D-mm)`.
7. Read the file back and show the appended lines.
