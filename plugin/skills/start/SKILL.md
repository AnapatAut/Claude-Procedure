---
name: start
description: Start a task under the devproc procedure - pick the profile, create the task folder (TASK.md, DECISIONS.md, run/) and plan the baseline. Use when beginning a bug fix, feature, refactor, migration or release in a devproc project.
argument-hint: "<task-slug> [Light|Standard|Heavy] [ticket ids, e.g. 3,4]"
disable-model-invocation: true
---

Start a devproc task. Arguments: `$ARGUMENTS` (slug, optional profile, optional tracker item ids such as `3,4`). Ids are the tracker's bare ids (`9`, `3,4`, `AB-12`); the tracker's own form (`item 9`, `#9`) is accepted too and read as the bare id. The whole guide: skill `/devproc:usage`.

1. Project root is the directory Claude Code was started in (the current working directory). If `.claude/devproc/config.json` is missing there, stop: devproc is not installed in this directory; tell the user to run `install.sh --apply <dir>`.
2. Current task: if `.claude/devproc/CURRENT` names a task folder, read the `- Status:` line of its `TASK.md` (no such line, as in tasks made before 0.2.5, means open). If it is open, stop and ask one proceed gate with the choice prompt (skill `/devproc:decision`), naming that task:
   - **Close it now** (`/devproc:close`, then start the new task). Recommended when its scoped items are done.
   - **Park it**: ask for the reason (likely reasons as options, the owner types any other), then set its line to `- Status: parked <YYYY-MM-DD>: <reason>`, so it can be resumed. Recommended when its scoped items are not done.
   - **Cancel** this start.
   Go on only when the line says `closed` or `parked`. Never overwrite `CURRENT` while it names an open task.
3. Tracker: run `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/tracker.py" check`.
   - Exit 3 (not set up yet): ask once, with the choice prompt (skill `/devproc:decision`), which tracker the project uses: `github-project`, `github-issues`, `jira`, `linear` or `none`. Show `tracker.py defaults <kind>` and confirm `idField`: the field that holds each item's stable id, never renumbered or reused. Never the Order field or a row position, which can hold the same numbers. Ask whether to add a read-only lookup (`readCommand`) and a post command (`postCommand`), each a list of words with `{id}` (and `{file}` for posting), run without a shell. Save the block as `tracker` in `config.json` and run `check` again.
   - Exit 2: the block is broken. Show the message and stop.
   - Kind `none`: the Ticket line is `none`.
   - Otherwise the item ids come from the argument, or ask for them ("none" is allowed). Run `tracker.py ref <ids>` (it prints the items in the tracker's form; `item 9` and `9` give the same item): exit 1 means an id does not fit `idPattern`; show it and ask again. With a `readCommand`, run `tracker.py read <id>` for each id and show id, title and status. The owner confirms these are the items before the task is created.
4. Profile: use the argument if given. Otherwise ask with the choice prompt, the fitting profile recommended:
   - Light: bug fix, copy or config change, small UI change.
   - Standard: feature, API change, refactor inside one service.
   - Heavy: backend or DB swap, schema migration, large refactor, multi-week branch, release to prod.
5. Create `.claude/devproc/tasks/<today YYYY-MM-DD>-<slug>/` with:
   - `TASK.md` and `DECISIONS.md` from `${CLAUDE_PLUGIN_ROOT}/templates/`, placeholders `{{TITLE}}`, `{{DATE}}`, `{{PROFILE}}` filled in, `{{TICKET}}` set to the `tracker.py ref` output (or `none`), `Status: open`;
   - an empty `run/` directory.
   Never overwrite an existing task folder.
6. Write the folder name to `.claude/devproc/CURRENT` (one line). Other devproc skills read it.
7. Fill "Scope", "Units" and "Baseline plan" in `TASK.md` from what the user said; leave unknowns as questions.
8. Ask which mode applies, with the choice prompt, header exactly `Mode`, and exactly these option labels (a hook reads the answer and does the switch): `Step-gated (devproc)` (default, recommended), `Autonomous (devproc)`, `Unattended (devproc)`. Describe them: step-gated asks for every step, question and decision; autonomous skips the step gates its mandate covers but asks questions and decisions; unattended asks only on the hard stops and once at the end for push + pull request, takes the Recommended option for everything else, and commits only after a clean verify. Autonomous needs the mandate written first: when the owner picks it and the hook says the Range is empty, ask the range, retry budget and extra stops (choice prompts, likely values offered), write them in `TASK.md`'s mandate section, then ask the Mode question again. For unattended: the hook tells you the branch; fill the mandate's Range from the owner's words, then `git switch -c <that branch>` before any work; at the end, push and open the pull request with `devproc ship --title <title> --body-file <file>` (one ask). The hook sets the `Mode:` line. If the hook says it could not switch, or the mode is unchanged, say why and ask again. Never write `.claude/devproc/UNATTENDED`, `AUTONOMOUS` or `PAUSED` yourself. The owner changes the mode later with `/devproc:mode`.
9. Present the task folder path, the profile, the mode, and the baseline you will capture first (`/devproc:baseline`). Then stop.
