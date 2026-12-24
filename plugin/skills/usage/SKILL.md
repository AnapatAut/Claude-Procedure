---
name: usage
description: How to use devproc exactly - every slash command with who runs it (owner or agent), its arguments and an example, the devproc command, the choice prompts devproc reads (Mode, Push), and what to do after an install or upgrade. Read it before running or suggesting a devproc command, and again after devproc was installed or upgraded.
---

# How to use devproc

The rules in `.claude/rules/devproc/` say what to do; this page says how to call each part. Both can change between devproc versions: after an install or upgrade, read this page and the rules again.

## Slash commands

Owner-only commands cannot be run by the agent (the skill refuses the agent's call). When one is needed, tell the owner the exact line to type: in plain text at the end of the turn, in backticks, said once, never as a choice prompt (the prompt would block the input box; the Stop hook stays quiet for it).

| Command | Who runs it | Arguments | Example | What it does |
|---|---|---|---|---|
| `/devproc:start` | owner or agent | `<task-slug> [Light\|Standard\|Heavy] [ticket ids, e.g. 3,4]` | `/devproc:start gate0-inputs Light 9` | opens a task: checks the ids with the tracker, creates `.claude/devproc/tasks/<date>-<slug>/` (`TASK.md`, `DECISIONS.md`, `run/`), writes `CURRENT`, asks the Mode question (alone for the whole task; with the Mandate question in one prompt for another range). Only after the task in `CURRENT` is closed: while it is open or parked, the guard refuses any change to `CURRENT`, and start asks the owner to close it first |
| `/devproc:mode` | owner only | `[step-gated\|autonomous\|unattended]` | `/devproc:mode autonomous` | changes the open task's mode at any time; asks the Mandate question in the same prompt only for a range other than the whole task (a Mode click alone keeps the Range, or sets the whole task when it is empty) |
| `/devproc:close` | owner or agent | `[ticket id]` (default: the task's Ticket line) | `/devproc:close` | drafts the close note (what shipped, evidence, corrections, still open) from command output, scans it, then asks one close click for all items: the hook closes the task at that click and each item is posted, and set Done in the same write when the task shipped (since 0.2.39). Never sets an item Done any other way |
| `/devproc:feedback` | owner only | none | `/devproc:feedback` | prints the feedback log as one paste-ready block (see Feedback below); sends nothing |
| `/devproc:baseline` | agent | `capture <label> -- <command> \| compare <label>` | `/devproc:baseline capture api -- curl -s http://localhost:8000/health` | `capture`: saves a command's output before the first edit (never replaced); `compare`: runs it again after the change and diffs; each difference needs an Expected-changes row |
| `/devproc:verify` | agent | none | `/devproc:verify` | runs the project's typecheck, test, lint and build commands, `git status`, the spacing check (a line changed only inside its spacing is red), the leak and privacy scans and the tracker link check; in unattended mode stage the task's changes first, then verify, then commit; raw output and `checks.tsv` go to the task's `run/`. Last thing before every presentation |
| `/devproc:decision` | agent | `<short question or change>` | `/devproc:decision keep the old CSV column order?` | asks the owner with the choice prompt (Recommended first) and records the answer in `DECISIONS.md`: a ruling `D-nn`, an Expected-changes row, or a gate line |
| `/devproc:mistake` | agent | `<what happened>` | `/devproc:mistake claimed 12 tests, the run showed 11` | logs the mistake in `MISTAKES.md` under a rule and applies the ladder: a first repeat adds a checklist line or a check, a second needs the owner's written acknowledgement. The next id and a rule's count come from `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/mistakes.py"` (`--next-id`, `--rule M-nn`; with no option it prints every row's current status and each rule's step) |
| `/devproc:present` | agent | none | `/devproc:present` | ends a step: the full presentation (diff, checks with exit codes, mistakes, SAFE / CORRECT / SECURE, test steps, decisions with a Recommended option, out-of-scope finds) goes to `run/present-<time>.md`; the chat gets the short form (`DONE:`/`RED:` line, `CHECKS:` line, mistakes and out-of-scope finds when there are any); then the choice prompts |
| `/devproc:usage` | agent or owner | none | `/devproc:usage` | this page |

- **Task slug**: short, lowercase, words joined by `-` (`fix-login-redirect`). The task folder is `<today>-<slug>`; with unattended mode the branch is the slug.
- **Ticket ids**: the tracker's bare ids, comma-separated: `9`, `3,4`, `AB-12`. The tracker's own form (`item 9`, `#9`) is read as the same id. Never use an Order or row number. `none` links no item.
- **Profile**: Light (bug fix, copy or config change), Standard (feature, API change, refactor in one service), Heavy (DB or backend swap, migration, large refactor, release to prod). It only moves up.
- The independent reviewer is an agent, `devproc-reviewer` (Standard and Heavy: on the exact diff before a commit or push is recommended, and again after every fix round).

## The `devproc` command

On the session's PATH once the plugin is loaded. The agent may run all of these; the guard asks the owner on `ship`, `push` and `pr`.

| Command | What it does |
|---|---|
| `devproc status` | the current task's mode, and who switched it on, when; a `mode lost:` line when TASK.md's `Mode:` line names a mode whose switch file is gone (since 0.2.34) |
| `devproc pause "<reason>"` | from autonomous or unattended straight to step-gated (never up); tell the owner why. With a lost switch it records the lost mode as the previous one and sets the `Mode:` line to step-gated |
| `devproc gate "<text>"` | a gate line in the current task's `DECISIONS.md` with the clock's time, marked as the agent's: for a gate with no click (auto-taken, a commit the mandate covers, a note). The hook writes every answered choice prompt's line itself |
| `devproc ship --title T --body-file F [--base B] [--draft] [--merge] [--release V --notes N] [--dry-run]` | unattended end: push the task branch, then open its pull request; with `--merge` (the Range names merge) then fast-forward main (or B) on origin to that commit, no force; with `--release V --notes N` (the Range names release; needs `--merge`) then tag it vV, push the tag and create the GitHub release. One ask; options as two words each (`--base main`, not `--base=main`). Without `--merge`, ask "Approve merge (Recommended)" / "I review first" after it, never auto-taken (skill `/devproc:decision`) |
| `devproc push [--dry-run]` | push the task branch only (asks) |
| `devproc pr --title T --body-file F [--base B] [--draft] [--dry-run]` | open the pull request only (asks) |

`devproc-unattended` is the old name of the same command.

## Choice prompts devproc reads

Before a step that raises a prompt outside these (a Claude Code permission prompt, a guard ask, a subagent's probe), say it first: `EXPECTED APPROVAL: <what runs>, <where>, <why>` (since 0.2.37). The guard's asks that say what `devproc ship`, `push` and `pr` will do start with such a line too, since a phone shows the ask but not the chat (since 0.2.50).

A hook reads the owner's click. A typed answer (the free-text field) is never read as a switch or a go: ask again. The one exception is a typed Mandate answer that names a range: it becomes the Range (the Mode click still does the switch).

- **Mode** (header exactly `Mode`; labels exactly `Step-gated (devproc)`, `Autonomous (devproc)`, `Unattended (devproc)`): switches the current task's mode. The Recommended mode comes from the task; the question is short, and the options' descriptions say whether autonomous and unattended are clean for it (skill `/devproc:decision`, Mode question). Autonomous and unattended need the mandate's Range in `TASK.md`: a Mode click alone keeps a Range already there, and on an empty Range means the whole task (the hook writes `Whole task to close ask · retries 2 · no extra stops`, never merge or release). For another range ask a **Mandate** question (header exactly `Mandate`; 2-3 sets, Recommended first; the labels name only what differs from the default, which the question says once: on a task branch `Merge + release`, `Merge, no release`, `PR only, I review`, on main `Release`, `No release`, with units when the range stops early (since 0.2.42); or the owner's own words when they name a range: "units 1-3", "the whole task") in the same prompt as the Mode question. A typed answer that is no range (a question, a remark) switches nothing; the hook says so. The Mode question is asked once per task; again only after a pause for a real problem, or on `/devproc:mode`. For autonomous or unattended the hook writes the owner's Mandate answer to the `Range:` line, then switches: one click each. Step-gated ignores it; a Mandate answer without a Mode question records nothing. Never write `.claude/devproc/UNATTENDED`, `AUTONOMOUS`, `PAUSED` or `PUSHPASS` yourself; the guard refuses even a command that names them.
- **Push** (header exactly `Push`; the question carries one line `devproc push: <remote> <ref>=<sha> ...`, each sha as the first 12 characters of what `git rev-parse <ref>` prints now (the full id works too); options `Push (devproc)` and `Not yet`): on `Push (devproc)` the hook gives a one-time pass for 10 minutes; then run exactly the `git push <remote> <ref> ...` its note names, plain and alone. Details: skill `/devproc:decision`.
- **Commit + push** in one Push question: stage the files, then put `devproc commit+push: <remote> <branch> tree=<git write-tree> parent=<git rev-parse <branch>>` in it (12 characters of each id) instead of the `devproc push:` line; on `Push (devproc)` commit the staged files as one commit, then run the `git push <remote> <branch>` the note names. For a release add `tag=v<X> notes=run/<notes file>` to the line, the notes written in the task's `run/` folder (since 0.2.31; the file by name since 0.2.33, `notes=<sha256>` for a file elsewhere): after the commit, `git tag -a v<X> -m <message> HEAD`, then `git push <remote> <branch> v<X>`, then `gh release create v<X> --verify-tag --notes-file <file>`, each alone, each let through once.
- **Post** (header exactly `Post`; the question names the item and carries one line `devproc post: <id> file=run/<path>`, the file in the task's `run/` folder (or `sha256=<the file's sha256>` for a file elsewhere); options `Post (devproc)` and `Not yet`): on `Post (devproc)` the hook gives a one-time pass for 10 minutes; then run exactly the `tracker.py post <id> <file> --sha256 <sha>` its note names, from the project's root, alone. At close it is one question for all items, one line per item (` done` after the line of an item to set Done; items that share the file and the ` done` share one line, `devproc post: 3,27-30 file=run/<path> done`, since 0.2.48; the words `devproc post:` appear only at the start of those lines, or the hook refuses the click), with the options `Post, close, Done (devproc)`, `Post and close (devproc)`, `Post (devproc)` and `Not yet` (since 0.2.39): on a close label the hook closes the task at the click (the CLOSED record and the Status line) and its note gives one `tracker.py post` per item, with `--done` for an item set Done (the task shipped: its work committed after its baseline, origin's default branch and, when origin has `v*` tags, one of them at HEAD; `doneCommand` set). A close with nothing to post: header `Close`, label `Mark closed (devproc)`.
- Never write `.claude/devproc/POSTPASS`, `RELEASEPASS` or `CLOSED` yourself: the guard refuses those files like `PUSHPASS`. Never set a task's Status line to closed either: since 0.2.39 the close click's hook does. Once the CLOSED record exists, a Status edit frees nothing; before that, the Status line still frees `CURRENT`.
- **Tracker setting `doneCommand`** (since 0.2.39): a word list with `{id}` and `{file}`, run by `tracker.py post <id> <file> --done`: the close note and the item set Done in one write, such as `["gh-board", "done", "{id}", "--note-file", "{file}", "--as", "<session name>"]`. Without it the close never sets Done.
- **Setting `endWithPrompt`** (since 0.2.45, item 68): `false` in `.claude/devproc/config.json` turns off, for the project, the rule that a step-gated or autonomous turn ends with a choice prompt: a turn may end with plain text, and the Stop hook gives no note. A missing key, or any other value, means on. Rulings, gates and the Mode, Mandate, Push, Post and close clicks are still choice prompts. The agent changes it only on the owner's word.

## Feedback about devproc itself

Off by default. The owner turns it on in `.claude/devproc/config.json`: `"feedback": {"enabled": true}` (`"file"` sets the log, default `.claude/devproc/FEEDBACK.md`).

- When it is on, the agent adds an entry when its trigger shows up, never in a batch at the end: a mistake logged, the owner frustrated, a reviewer catch, a rule that cost more than it gave, something that worked well.
- Entry format: `F-nn [gap|friction|works] <title> - <date>`, then What / Why / Suggestion, with evidence ids (`A-nnn`, `D-nn`). No local paths, host names or user data.
- `/devproc:feedback` (owner only) merges duplicates, sorts by tag, scans the block for private data and prints it. Nothing is sent anywhere: the owner decides whether to share it.

## Fewer permission prompts

devproc ships no permission rules of its own (item 25). Claude Code's built-in `/fewer-permission-prompts` (owner only) reads your recent sessions and adds allow rules for the read-only commands you run most.

- Run it after a few sessions of real work: it needs that history, so in a new setup it finds almost nothing. Run it again now and then.
- Keep the rules in `.claude/settings.local.json` (ignored by git), not `.claude/settings.json`: an untracked or changed file there makes the tree dirty for devproc's commit, verify and shipped checks.
- Never allow an interpreter or a shell (`python3`, `bash`, `node`, `npx`) or a wide pattern such as `gh api *`: that allows any command. Most prompts in devproc work come from these, so expect a modest gain.

## After an install or upgrade

- `/reload-plugins` in an open session loads the new guard, hooks, skills and agent.
- The rule files load at session start, `/clear` and compaction: start a new session, or read `.claude/rules/devproc/` again.
- The first session start after a version change says so once; then read this page and the rules again.
- `install.sh --status <dir>` shows the installed version and which rule files the project changed (an upgrade keeps those and prints a diff hint).
