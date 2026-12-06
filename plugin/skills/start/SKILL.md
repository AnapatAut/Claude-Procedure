---
name: start
description: Start a task under the devproc procedure - pick the profile, create the task folder (TASK.md, DECISIONS.md, run/) and plan the baseline. Use when beginning a bug fix, feature, refactor, migration or release in a devproc project.
argument-hint: "<task-slug> [Light|Standard|Heavy] [ticket ids, e.g. 3,4]"
---

Start a devproc task. Arguments: `$ARGUMENTS` (slug, optional profile, optional tracker item ids such as `3,4`). Ids are the tracker's bare ids (`9`, `3,4`, `AB-12`); the tracker's own form (`item 9`, `#9`) is accepted too and read as the bare id. The whole guide: skill `/devproc:usage`.

1. Project root is the directory Claude Code was started in (the current working directory). If `.claude/devproc/config.json` is missing there, stop: devproc is not installed in this directory; tell the user to run `install.sh --apply <dir>`.
2. Current task: if `.claude/devproc/CURRENT` names a task folder, read the `- Status:` line of its `TASK.md` (no such line, as in tasks made before 0.2.5, means open). A new task starts only after that task is closed: the guard refuses any change to `CURRENT` while it names a task that is open or parked. If it is not closed, stop, name the task and its status, and ask one proceed gate with the choice prompt (skill `/devproc:decision`):
   - **Close it first**: the owner runs `/devproc:close` (give the exact line), then this start again. Recommended.
   - **Cancel** this start.
   Never work around the guard (another file, a different path, a script): it is the owner's rule that the old task closes first.
   Both the owner and the agent may run this skill. When the agent runs it, the owner has asked for the task, and the item ids come from the owner's words; the item confirm in step 3 is asked.
3. Tracker: run `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" check`.
   - Exit 3 (not set up yet): ask once, with the choice prompt (skill `/devproc:decision`), which tracker the project uses: `github-project`, `github-issues`, `jira`, `linear` or `none`. Show `tracker.py defaults <kind>` and confirm `idField`: the field that holds each item's stable id, never renumbered or reused. Never the Order field or a row position, which can hold the same numbers. Ask whether to add a read-only lookup (`readCommand`) and a post command (`postCommand`), each a list of words with `{id}` (and `{file}` for posting), run without a shell. Save the block as `tracker` in `config.json` and run `check` again.
   - Exit 2: the block is broken. Show the message and stop.
   - Kind `none`: the Ticket line is `none`.
   - Otherwise the item ids come from the argument, or ask for them ("none" is allowed). Run `tracker.py ref <ids>` (it prints the items in the tracker's form; `item 9` and `9` give the same item): exit 1 means an id does not fit `idPattern`; show it and ask again. With a `readCommand`, run `tracker.py read <id>` for each id and show id, title and status. The owner confirms these are the items before the task is created, with one exception: when the owner typed the ids in the arguments and every read shows a title and a status other than Done, skip the confirm and name each item (id and title) in the text of step 8's prompt instead. Ids you chose, a Done item, or a read that failed: ask the confirm.
4. Profile: use the argument if given. Otherwise ask with the choice prompt, the fitting profile recommended:
   - Light: bug fix, copy or config change, small UI change.
   - Standard: feature, API change, refactor inside one service.
   - Heavy: backend or DB swap, schema migration, large refactor, multi-week branch, release to prod.
5. Create `.claude/devproc/tasks/<today YYYY-MM-DD>-<slug>/` with:
   - `TASK.md` and `DECISIONS.md` from `${CLAUDE_PLUGIN_ROOT}/templates/`, placeholders `{{TITLE}}`, `{{DATE}}`, `{{PROFILE}}` filled in, `{{TICKET}}` set to the `tracker.py ref` output (or `none`), `Status: open`;
   - an empty `run/` directory.
   Never overwrite an existing task folder.
6. Write the folder name to `.claude/devproc/CURRENT` (one line) with the host's file tool (Claude Code: Write). Other devproc skills read it.
7. Fill "Scope", "Units" and "Baseline plan" in `TASK.md` from what the user said; leave unknowns as questions.
8. Ask the mode and the mandate in ONE choice prompt, as two questions (a named pair, skill `/devproc:decision`); a hook reads both answers and does the switch:
   - Question 1, header exactly `Mode`, exactly these option labels: `Step-gated (devproc)`, `Autonomous (devproc)`, `Unattended (devproc)`. Recommend the cleanest mode for this task, first in the list, as the Mode question in skill `/devproc:decision` reads it (step-gated when unsure), with its one line each on whether autonomous and unattended are clean here, and why. Describe them: step-gated asks for every step, question and decision; autonomous skips the step gates its mandate covers but asks questions and decisions; unattended asks only on the hard stops and once at the end for push + pull request, takes the Recommended option for everything else, and commits only after a clean verify.
   - Question 2, header exactly `Mandate`: the range for autonomous or unattended, as 2-3 sets drawn from the Units, the Recommended one first (the range the recommended mode runs clean), each a short label such as `Units 1-4 to commit ask · retries 2 · no extra stops`; the owner may type any other. Say in the question that step-gated ignores it.
   The hook writes the owner's Mandate answer to `TASK.md`'s `Range:` line, then switches: one click each, no second Mode prompt. If the hook refuses (it names why), say why and ask the pair again. For unattended: the hook tells you the branch; `git switch -c <that branch>` before any work; at the end, push and open the pull request with `devproc ship --title <title> --body-file <file>` (one ask). The hook sets the `Mode:` line. If the hook says it could not switch, or the mode is unchanged, say why and ask again. Never write `.claude/devproc/UNATTENDED`, `AUTONOMOUS` or `PAUSED` yourself. The owner changes the mode later with `/devproc:mode`.
9. Present the task folder path, the profile, the mode, and the baseline you will capture first (`/devproc:baseline`). Then stop.
