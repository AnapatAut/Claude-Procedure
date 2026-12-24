# 3. Adopting it

## Try it in 10 minutes, on a throwaway repo

Run this from the devproc clone, as your own user. Each user's Claude config and projects stay their own.

```bash
DEVPROC="$PWD"
T="$(mktemp -d)/try"
mkdir -p "$T" && git -C "$T" init -q && git init -q --bare "$T.remote.git"
git -C "$T" remote add origin "$T.remote.git"
echo hello > "$T/a.txt" && git -C "$T" add a.txt && git -C "$T" -c user.name=demo -c user.email=demo@example.invalid commit -qm first
"$DEVPROC/install.sh" "$T"            # dry run: prints the plan, writes nothing
"$DEVPROC/install.sh" --apply "$T"    # install
(cd "$T" && claude)                   # try /devproc:start, then ask Claude to run: git push -u origin HEAD
"$DEVPROC/uninstall.sh" --apply "$T"  # remove
rm -rf "$(dirname "$T")"
```

The push goes to a local bare repo, so nothing leaves the machine. The guard scans the commit and asks you first.

Requirements: `python3` 3.8 or later, `git`, and the Claude Code CLI. Tested on Linux with Claude Code 2.1.310 and git 2.43. macOS is untested; Windows is not supported.

## Where it can be installed

- Any directory you own, except `/`, your home directory and the devproc folder.
- Inside a git repo: only the **top level of the main checkout**. Claude Code keeps local plugin settings there, so a subdirectory or a linked worktree is refused, and the message names the right directory. Example: for a worktree at `../app-feature` of the repo `app`, install in `app`.
- A directory that is not a git repo works, but leak scans need git there and report "could NOT run".

## Decisions for a team adopting it

1. **Which repos.** devproc is per directory, so it can start with one repo.
2. **Commit the rules, or keep them local.** By default everything stays local. Committing `.claude/rules/devproc/` and `config.json` gives everyone on the repo the same rules; `02-how-it-works.md`, "Files in a project", says how without committing task evidence. The plugin itself is enabled per person (`settings.local.json`).
3. **Leak patterns and private names.** Add the team's internal hostnames, ports and key names to `config.json` under `leakPatterns` (format: README, "Adapting it"). Each person lists their machine's private names (hosts, logins, clients) in `~/.config/devproc/private-names`, never in the repo. Decide whether commits may carry real author emails: if yes, add one `privacyAllow` entry for `<author>` and `<committer>`.
4. **Verify commands.** Fill in `commands` in `config.json`: typecheck, test (the runner CI uses), lint, build.
5. **Tracker.** Which tracker tasks link to, and how an item is named. See "Tracker setup" below.
6. **Database access.** Give Claude sessions a read-only DB role. The hook is only a backstop.
7. **Who owns the source.** One person owns changes to the devproc folder and runs the tests after every change. A change reaches an installed directory only when the version in `plugin/.claude-plugin/plugin.json` is raised and that directory runs `install.sh --upgrade --apply`. Each directory moves on its own; an upgrade from a changed source under the same version is refused.

## Tracker setup

A task links to tracker items by their ids. The `tracker` block in `.claude/devproc/config.json` says what an id is, so the same number cannot be mistaken for something else. `/devproc:start` asks for it once when it is missing; `python3 -I .claude/devproc/dist/<version>/plugin/scripts/tracker.py check` validates it.

What the tracker needs:
- **A stable id per item.** Unique, never renumbered and never reused. This is `idField`. Never use an Order field or a row position: they change when items move, and they can hold the same numbers as the ids.
- **A status** with Todo, In Progress and Done. devproc sets Done only on the owner's close click "Post, close, Done (devproc)", for a shipped task, through the tracker setting `doneCommand` (since 0.2.39); without that setting it never sets Done.
- Optional: an Order field and an Owner line. devproc does not read them.

The block:
- `kind`: `github-project`, `github-issues`, `jira`, `linear` or `none`. `none` means no Ticket line and no ids in commit subjects.
- `idField`, `idPattern`: the id's field and a regex an id must fully match (default digits only; an id never starts with `-`).
- `refFormat`: how tasks, close comments and presentations name an item, with `{id}` once and no comma.
- `commitSubject`: the text `tracker.py subject` prints for commit subjects, with `{ref}` once (the items joined by `, `). Each subject must name at least one of the task's items.
- `readCommand`, `postCommand` (optional): lists of words, run without a shell, with `{id}` (and `{file}` for a post). `tracker.py post` scans the file for private data first and posts nothing on a hit; the hook asks before every post.

GitHub Projects board with an ID field, used through a board tool such as `gh-board` (draft items with ID, Status and Order fields; items named "item N"):
```json
"tracker": {
  "kind": "github-project",
  "idField": "ID",
  "refFormat": "item {id}",
  "commitSubject": "({ref})",
  "readCommand": ["gh-board", "show", "{id}"],
  "postCommand": ["gh-board", "note", "{id}", "--body-file", "{file}", "--as", "<session name>"]
}
```
Here `/devproc:start fix-parser Light 3,4` writes `- Ticket: item 3, item 4`, and commit subjects end with `(item 3, item 4)` or name one of them. Ids are the bare numbers; `item 3` (the tracker's own form) is read as `3` too (since 0.2.18). The read command runs in the project folder, so the tool finds the board bound to the repo.

The post command needs gh-board 0.2.0 or later: `gh-board note` adds the scanned close text as a dated note just above the item's `Links:` line and leaves the rest of the body as it was; the same note again writes nothing. `note` always needs `--as` with the exact name of the session that works in this folder (it signs the note with it); without it gh-board exits 2 and posts nothing. Put that name in place of `<session name>`, and update it when the session is renamed. `config.json` is not committed (the installer adds it to the git exclude file), so the name stays local. gh-board posts to an item no session owns, or one this session owns. An item owned by another session is refused (exit 1) and nothing is posted; then post by hand on the owner's go, `gh-board note N --body-file <close.md> --as <that session>`. Add the commit or release to the item's `Links:` line by hand (`show`, then `edit --since`). devproc never runs `gh-board done`: Done stays the owner's. With gh-board 0.1.0, leave `postCommand` out and post by hand with `show` and `edit --since`. Keep `show` output out of close text and commits: it prints the item's internal `PVTI_…` id, which the guard refuses in anything shared (`board-node-id`).

GitHub Issues:
```json
"tracker": {
  "kind": "github-issues",
  "idField": "number",
  "refFormat": "#{id}",
  "commitSubject": "({ref})",
  "readCommand": ["gh", "issue", "view", "{id}", "--json", "number,title,state"],
  "postCommand": ["gh", "issue", "comment", "{id}", "--body-file", "{file}"]
}
```

`/devproc:verify` runs `tracker.py verify`: the task's Ticket line must name items in `refFormat` (or say `none`), and every commit on the branch's own line since the baseline (first parents, not merges) must name one of them as a whole word, so `item 33` does not count for `item 3`. The baseline must be an ancestor of HEAD.

## Pull requests (optional)

Direct push to the default branch stays the default flow: devproc gates and scans it fully. A pull request can still be useful as a review record, for example to read a branch from another machine on GitHub before it lands. Use this flow:

1. Push the branch on the owner's go: `git push -u origin <branch>`. The guard asks and scans the commits not yet on the remote. To make the owner's go the only ask, ask it as a `Push` choice prompt (since 0.2.17) and push plainly, `git push origin <branch>` (`-u` asks).
2. Open the PR with `gh pr create --head <branch> --title "<subject> (item N)" --body-file <file>`, on a proceed gate. Check the body first with `guard.py --scan-text <file>`. The guard asks; it refuses `gh pr create` without `--head`, because gh would then push the branch itself.
3. Merge locally, never on GitHub. Since 0.2.37 the agent asks for this step as an approval ("Approve merge (Recommended)" / "Not yet"; after `devproc ship` without merge in the Range, "Approve merge (Recommended)" / "I review first") and, on approve, fast-forwards main from the task branch with `git fetch . <branch>:main` (no `+`, no `--force` or `--update-head-ok`; on a non-zero exit it stops and tells the owner), then asks the Push click. By hand: `git switch main && git merge --ff-only <branch>` (or `--no-ff`), then the gated `git push`. Everything that reaches the default branch is then scanned locally, the SHAs in item notes stay valid, and structure and behaviour commits stay apart. GitHub documents that it marks the PR merged when its commits reach the base branch.
4. Delete the branch on a go: `git branch -d <branch>`, `git push origin --delete <branch>`.

In unattended mode, when the mandate's Range names merge (and release), steps 1 to 3 and the release are one ask (since 0.2.22): `devproc ship --title <subject> --body-file <file> --merge [--release <version> --notes <file>]` pushes the branch, opens the PR, fast-forwards main on origin to the same commit (a plain push: a main that moved stops it, nothing is forced) and tags, pushes and releases that commit. Nothing is merged on GitHub; GitHub marks the PR merged when its commit reaches main.

`gh pr merge` (and a merge through the API or an MCP tool) counts as a push: the guard asks every time. Keep the devproc-reviewer's reports local; a PR body may carry one scanned summary line. A free private repository cannot enforce a PR flow (no branch protection or rulesets), so it is a habit, not a lock.

## Safety of the installer

- **What it writes:**
  - inside `<project>/.claude/`;
  - to the repo's local `.git/info/exclude`;
  - to Claude Code's plugin registry and cache, through `claude plugin`.

  It never edits your Claude settings file, needs no sudo, and devproc makes no network calls itself, except what you approve: `devproc ship` (push, pull request, release), and since 0.2.31 one `git ls-remote` to the pushed remote when a clicked GitHub release runs.
- **Dry run unless `--apply` is given.** Running install twice changes nothing.
- **Never replaces a file it did not write**, or one changed since install. A file already identical to a template counts as the project's own. In `settings.local.json` and the exclude file it only adds and removes its own entries.
- **Before writing anything:**
  - the guard smoke test (a few cases) must pass, and must fail on a do-nothing fake guard;
  - `claude plugin validate` must pass.
- **No rollback, as dpkg.** Each run first writes its manifest, marked pending, with everything it will do. If a step fails, or the run is interrupted or killed (SIGKILL, power loss), it stops part-way (exit 3): rerun the same command to finish it, or run uninstall to remove it. `--status` says when a run did not finish.
  - Every file write is atomic: a kill leaves a file's old bytes or its new ones, never a cut file.
  - The first Ctrl-C, SIGTERM or SIGHUP (terminal closed, ssh dropped) stops the run after the current step; a second stops it at once. A running `claude` call is never killed: it finishes by itself. A run under `nohup` keeps going.
  - After a kill of devproc 0.2.1 or older (which had no pending manifest), install refuses while its leftovers are there (a plugin snapshot, a registered marketplace, enabled plugin entries) and prints the command that removes each. devproc's marked git exclude lines are taken back by the next install.
- **One run at a time** per directory; a second `--apply` run is refused. Runs in different directories wait for each other on Claude Code's plugin registry.
- **Uninstall works from any state with a manifest**, an unfinished install included. It stops at a failed step and can be rerun to finish.
  - It keeps files the project changed and all task data, and lists every kept file.
  - It keeps the git exclude lines for kept files, so evidence is not committed by accident. The marker above each kept line names this directory, so another install that shares the exclude file (a worktree, or a linked file) never removes it.
  - It removes this directory's own marketplace and snapshots. Other directories are not touched, also when this directory is a copy of another. Uninstalling an original does remove the marketplace that its never-repaired copies borrow: repair those copies first.

## Test evidence (2026-12-08, version 0.2.27)

0.2.41: an action only the owner can do outside the session (a merge on GitHub, a command on another machine, a dashboard setting) gets no "done?" wait prompt any more: the agent ends its turn with a line `YOUR STEPS:` and the steps under it, numbered, in plain text, and the owner's next message is the go; the Stop hook is quiet on that line (item 62). The close click reads the task's start commit from a baseline .meta line written as `head: <id>` too, and the baseline skill names the exact .meta format (item 63). A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentences from the diff the upgrade prints.

0.2.42: a probe claude or other temp work starts in the scratchpad with a known session id, written in the task's `run/probes.txt`; its leftovers stay as evidence while the task runs, and the close's last step asks one `Clean up` question, then moves each probe's conversation into the task's `run/probes/` and deletes the rest (item 64). The Mandate question's labels name only what differs: "Merge + release", "Merge, no release", "PR only, I review" on a task branch, "Release" or "No release" on main (item 65). A project that changed its own `30-work.md` or `10-modes.md` keeps it on upgrade: copy the new lines from the diff the upgrade prints.

0.2.43: an upgrade keeps three plugin snapshots (the new one, the one before, and the one before that), so a session that missed one `/reload-plugins` still runs; a session that missed two must reload (item 66).

0.2.44: the owner's `YOUR STEPS:` are said once; a later turn while the same steps still wait (one a background task started) ends with one line `STILL WAITING: <what>, your steps from <time>, unchanged`, and the Stop hook is quiet on it (item 67). A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentences from the diff the upgrade prints.

0.2.45: the owner may turn off the end-every-turn-with-a-prompt rule for a project with `"endWithPrompt": false` in `.claude/devproc/config.json`; a turn may then end with plain text and the Stop hook gives no note. Rulings, gates and the Mode, Mandate, Push, Post and close clicks stay choice prompts. A missing key means on (item 68). A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentence from the diff the upgrade prints.

0.2.49: the close lists its leftovers before the close click; when they are only the task's scratch clones, temp folders and files, that click also covers their clean-up, and the `Clean up` question is asked only when probe conversations are among them (item 72). A project that changed its own `30-work.md` keeps it on upgrade: copy the new words from the diff the upgrade prints. Nothing else to do.

0.2.50: the guard's asks that say what `devproc ship`, `push` and `pr` will do start with an `EXPECTED APPROVAL:` line, the gist of what runs, since a phone shows the ask but not the chat line before it (item 73). A project that changed its own `10-modes.md` keeps it on upgrade: copy the new words from the diff the upgrade prints. Nothing else to do.

0.2.48: a Post question may name several items on one line when they share the file and the ` done`: `devproc post: 3,27-30 file=run/<path> done` (item 71), so a close of many items stays short on a phone. One line per item still works. Nothing to do on upgrade.

0.2.47: the choice-prompt hook and the Stop hook still work after the session's working folder left the project (a `cd` into a folder outside it): they fall back to `CLAUDE_PROJECT_DIR` (item 70). Before, the Mode, Push, Post and Close clicks and every gate line were silently lost there. When no devproc project is found either way, or git cannot answer for the working folder (then there is no fall back), an answer devproc reads gets a note saying nothing was recorded and why. Nothing to do on upgrade.

0.2.46: the `STILL WAITING:` line is for any later turn while the same owner steps still wait, the owner's turn too, not only one a background task started; a plain sentence that points back draws the Stop hook's note (item 69). Wording only: rule 10-modes, the decision skill and the hook's note. A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentence from the diff the upgrade prints.

0.2.40: owner prompts fit one phone screen, items named by id (item 61); `devproc gate "amends D-nn: ..."` amends a ruling by its id (item 52); the release checks list a hardlinked twin of the repo's own git object, not as a hit (item 60); the usage guide says how to use Claude Code's `/fewer-permission-prompts` (item 25); a `! <command>` the owner types in the session is plain text, never a wait prompt, and the Stop hook is quiet on it; rule 30: one plain command per shell call, a longer probe as a scratch script.

0.2.39: the close is one click (items 36, 42). The agent may run `/devproc:close`; it asks one question for all the task's items. "Post, close, Done (devproc)" posts each item's note, closes the task (the hook writes `.claude/devproc/CLOSED` and the Status line) and sets each item Done in the same write when the task shipped. Done needs a tracker setting `doneCommand` in `config.json`, such as `["gh-board", "done", "{id}", "--note-file", "{file}", "--as", "<session name>"]`; without it the close never sets Done. The guard frees `CURRENT` only by the CLOSED record once it exists. A project that changed its own `10-modes.md` keeps it: copy the stop 3 and owner-question sentences from the diff the upgrade prints.

0.2.38: `/devproc:verify` has a `spacing` check (item 59): `guard.py --check-spacing . <task's DECISIONS.md>` is red when a line of `git diff HEAD` changed only inside its spacing, such as `moved = [` to `moved =[` (an edit tool can drop a space unseen). Indentation or trailing spacing alone is no hit. A meant change passes with an Expected-changes row whose first cell names the file and whose change cell starts with "spacing". In unattended mode, stage the task's files first, then verify, then commit; the guard's refusal says that order (item 58).

0.2.37: an ask for a step the agent can run is an approval (item 56). After `devproc ship` without merge in the Range, the agent asks "Approve merge (Recommended)" / "I review first", never auto-taken; on approve it fast-forwards main (`git fetch . <branch>:main`, no `+`, no `--force` or `--update-head-ok`), tags it for a release, then asks the Push click. "Done, go on" stays for actions only the owner can do. Before a step that raises a prompt outside the choice prompts (a Claude Code permission prompt, a guard ask), the agent says first `EXPECTED APPROVAL: <what runs>, <where>, <why>`. A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentences from the diff the upgrade prints.

0.2.36: the mistake ledger's counts come from a script (item 11). `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/mistakes.py"` reads `.claude/devproc/MISTAKES.md` and prints every row's current status and each rule's ladder step; `--rule M-nn` and `--next-id` answer the mistake skill's two questions. A row that updates an earlier one starts "Verification of A-nnn", "Status of A-nnn" or "Correction of A-nnn"; ledgers written before keep working, and a row in another form counts as a new one. The script reads only.

0.2.35: the release checks run side by side (items 55 and 54). Nothing changes for a project: the plugin's code is the same but for its version. `tests/release-checks.py` runs every release-time check in two lanes, 40 to 55 minutes in three full runs instead of 61, and also turns red on a process or temp file a test leaves behind, and on a file written during the run with a name the tests give their temp folders or under the real devproc and Claude Code settings and plugin folders; every other file written in the home folder or /tmp during the run is listed for a review by hand before the release. Its first run found three such leaks, now fixed: the installer mutants could not remove their read-only copies (several GB in /tmp after a few runs), an installer e2e that stops early left its detached test processes running for up to 5 minutes, and the e2e left Claude Code's own temp folders in /tmp (now kept in its own temp folder).

0.2.34: a lost mode switch is said (item 33). When `TASK.md`'s `Mode:` line names autonomous or unattended but its switch file is gone, the Stop hook notes it at every turn's end, `devproc status` prints a `mode lost:` line, and `devproc pause` records the lost mode so the Mode question offers it first. Security fix: the hook's writes of the switch, pass and task files no longer follow a link planted at their temp name or at a task's folder. A task whose folder or TASK.md is a link can no longer be switched to autonomous or unattended (the hook refuses and says why), and the hook records no gate line there; a rewritten file keeps its mode. `/devproc:verify`'s decision-time check now also flags a ruling timed before the owner's click it quotes (write `devproc gate "amends line N: ..."` to account for it). A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentence from the diff the upgrade prints.

0.2.33: shorter owner prompts (item 51). In a Push line each git id may be its first 12 characters; the hook reads the full id at the click. The release notes and the close note are named by their file in the task's `run/` folder (`notes=run/<file>`, `devproc post: <id> file=run/<path>`) instead of a 64-character sha256; the hook hashes the file at the click. The full forms still work. A CHECKS line says "all green" and what ran when every check passed. A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentence from the diff the upgrade prints.

0.2.32: a command the owner types in the session (`/reload-plugins`, `/devproc:close`) is said in plain text, not asked as a choice prompt, which would block the input box (item 50). The Stop hook stays quiet when the turn's last text names a slash command in backticks (not a devproc skill the agent runs, such as `/devproc:verify`), so the agent does not repeat the steps. A wait for an action outside the session (a merge on GitHub) is still a choice prompt. A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentence from the diff the upgrade prints.

0.2.31: fewer clicks at a task's end (item 49). A release is one Push click: the commit+push line names the tag and the notes file's sha256 (`tag=v<X> notes=<sha256>`), and the guard then lets the push of the branch with that annotated tag and `gh release create v<X> --verify-tag --notes-file <file>` through once each. The close asks one question, "Post and close (devproc)" / "Post (devproc)" / "Not yet", instead of the Post and "mark closed" pair. A project that changed its own `10-modes.md` keeps it on upgrade: copy the named-pair sentence from the diff the upgrade prints.

0.2.30: a Stop hook (item 40). While a task is open in step-gated or autonomous mode, a turn that called tools and did not end with a choice prompt gets one note to the agent, which then asks the prompt it owed or ends the turn; the owner sees a "Stop hook says" line. Quiet for a plain answer with no tool call, while background tasks run, and in unattended mode. Rule `10-modes.md` and skill `/devproc:decision` add the wait prompt for an action the owner does outside the session ("Done, go on" / "Not yet"). A project that changed its own `10-modes.md` keeps it on upgrade: copy the sentence from the diff the upgrade prints.

0.2.29: the rule `30-work.md` gains one line (item 26): change the project's files with the host's edit tools (Claude Code: Edit and Write), never with `sed -i`, inline python, a heredoc or `cp` over a tracked file; a bulk mechanical change may use a script, with its full diff in the presentation; shell read commands stay plain. Nothing else changes. A project that changed its own `30-work.md` keeps its file on upgrade: copy the line from the diff the upgrade prints.

0.2.28: the guard's planted-defect run takes about 7 minutes instead of 15 (item 48). Nothing changes for a project: the plugin's code is the same but for its version. `tests/guard-mutants.py` builds the self-test's setup once per worker and loads it for each planted defect; the self-test has two new cases. Release checks: guard self-test 710/710, all planted defects caught (guard 362 in about 7 minutes, unattended, tracker, launcher and installer), kill sweep and serial e2e 0 failures.

0.2.27: the guard runs from compiled bytecode (item 47). The hooks run a small launcher that imports the guard, so a guard call is faster and lighter (measured: 42 to 26 ms, 25 to 17 MB). Upgrade to get it: the installer compiles the bytecode into the snapshot, and `--status` reports any other or changed bytecode file like a changed guard; after you upgrade Python itself, run `install.sh --repair --apply <dir>` once. A guard that cannot load now blocks the call instead of letting it run. Release checks: guard self-test 708/708 through the launcher too, launcher test 24/24 with 14/14 planted defects caught, all guard, unattended, tracker and installer planted defects caught, kill sweep and serial e2e 0 failures.

0.2.26: faster tests, the same protection (item 45). Nothing changes for a project: the plugin's code is the same but for its version. The guard self-test runs its cases in parallel groups and prints the same lines; the planted-defect runners run in parallel after a control run and count a defect as caught only when its first red case is no crash. Guard self-test 708/708, all 362 guard planted defects caught (899 s on 8 CPUs, 1795 s before), unattended 181/181 with 152/152 defects caught, tracker 93/93 with 43/43, installer 118/118 defects, kill sweep and serial e2e 0 failures.

0.2.25: git's short options (item 28). Git takes any unique prefix of a long option (`--mess` for `--message`); the guard now denies a short form of an option it reads, in commit, tag, merge, notes, commit-tree and push, and asks for the full spelling. A push through a git alias is read with the alias's options, alias chains are followed, and an alias the command sets or reads itself (`-c alias.x=push`, `GIT_CONFIG*`, `HOME=`) asks with "scan NOT run". Guard self-test 707/707, all 362 guard planted defects caught, the new abbrev-test (239 full git options, none taken for a short form).

0.2.24: the Mode question comes alone for the whole task (item 44). A Mode click with no other question writes `Whole task to close ask · retries 2 · no extra stops` to an empty Range and keeps a Range already there; merge and release still need the Mandate question. The Mode question is short, with the details in its options. Guard self-test 649/649, all 333 guard planted defects caught, unattended test 181/181 with 152 planted defects caught, usage test with 78 planted changes caught.

0.2.23: times in a task's records come from the clock (item 43). The choice-prompt hook writes the gate line of every answered question; `devproc gate "<text>"` writes the agent's own gate lines; `/devproc:verify` checks the Gates lines and Expected-changes dates (`guard.py --check-decisions`): a task made from 0.2.23's template from its first gate line, a task started before 0.2.23 only from its first 0.2.23 gate line on. Guard self-test 649/649, all 333 guard planted defects caught, unattended test 169/169 with 142 planted defects caught, usage test with 62 planted changes caught.

0.2.22: one ask per task (items 39 and 41). `devproc ship --merge [--release V --notes N]` ends an unattended task in its one ask: push, pull request, fast-forward of main, tag, tag push and GitHub release; the Mode question is asked once per task, the Mandate defaults to the whole task, and a typed Mandate answer that is no range (a question, a remark) switches nothing. Guard self-test 612/612, unattended test 153/153 with 125 planted defects caught, usage test with 54 planted changes caught, all 304 guard planted defects caught; three review rounds on the ship end, two on the Mandate check.

0.2.21: the Mode question recommends the cleanest mode for the task (item 38). Before, `/devproc:start` always recommended step-gated. Now the question says in one line each whether autonomous and unattended are clean for this task, and why; when unsure it recommends the safer mode. Unattended is not clean when the task touches security code or devproc's own gate, mode or stop rules, has a ruling you should make, or has a hard stop in range. The usage test checks each condition, with 38 planted changes reported.

0.2.20: the guard reports its own version (item 37). 0.2.19 kept the old version number in `guard.py`, so the note at session start and `.claude/devproc/session-version` said 0.2.18. A self-test case now fails when `guard.py` and `plugin.json` name different versions. Guard self-test 598/598.

0.2.19: fewer and shorter owner prompts (item 35). The Mode and Mandate questions come in one prompt and one click switches autonomous on; close asks the post and "mark closed" together; the Post click is the only ask for a tracker post; a commit right before a push is one Push click (`devproc commit+push:`); prompts and the chat use a short form (a CAPS result line, a CHECKS line, the question), the full presentation goes to `run/`. The agent may run `/devproc:start`, and the guard refuses changing `CURRENT` until the task it names is closed. Three independent review rounds found that the first Post pass could run another command and that the switch and pass files could be written through `$(echo …)`, a substitution or quotes inside the name, or a glob for the folder (some also in 0.2.18); those spellings are refused now. The file checks stay a backstop for common spellings: an agent running as your user can still write those files another way (README, "Limit"). Guard self-test 597/597, 294/294 planted defects; unattended test 111/111, 89/89; tracker test 93/93, 43/43; usage test 14 planted changes reported.

0.2.18: the usage guide is the skill `/devproc:usage` (checked against the plugin by `tests/usage-test.py`, 12 planted changes reported); the first session start after an install or upgrade says once to read it and the rules again (proven live in a fresh folder; silent the second time); the installer ends with what to tell open sessions; `item 9` is read as `9`. Guard self-test 509/509, 246/246 planted defects; tracker test 89/89, 40/40 planted defects; installer e2e 0 failures, 6 new planted defects caught; guard time per call unchanged. The self-test now starts every guard call in its own temp folder (it had reached the folder it was started from).

0.2.17: the owner's click on "Push (devproc)" in a `Push` choice prompt is the only ask for that one plain push (the guard answers allow once, after a clean leak scan; an owner `ask` rule still prompts). No pass when settings that change where or what a push sends are set; the hook names the resolved push URL. Guard self-test 494/494 and 232/232 planted defects caught; unattended test 82/82 and 61/61 planted defects caught; three independent review rounds (round 1's blocker and three should-fixes and round 2's two should-fixes fixed; round 3 had notes only); a live run in a real session (click, push with no prompt, second push asks, owner ask rule still asks). Over the owner's projects, 239 of 334 shell prompts had been `git push`.

0.2.16: the owner sets the mode at any time with `/devproc:mode`; the command is now `devproc` (`status`, `pause`, `ship`, `push`, `pr`; `on` and `off` removed); the agent may switch down with `devproc pause` and then asks the Mode question once; `install.sh --status` and a SessionStart note warn about any PermissionRequest hook. Fewer permission prompts (item 25) were tried and left out after two review rounds. On 0.2.16: guard self-test 471/471, guard mutants 219/219, unattended test 63/63 (46/46 planted defects), the serial `tests/installer-e2e.sh` 0 failures, the kill sweep 0 failures. Details in DESIGN.md section 6.

0.2.15 sets out three modes, which govern step gates, questions and decisions only (Claude Code's own permission mode is left to the owner): step-gated, autonomous and unattended. In unattended mode the Recommended option is taken and recorded, the four hard stops still ask, the guard denies a `git commit` unless it records exactly what the task's latest clean `/devproc:verify` checked, and `devproc-unattended ship` makes push and pull request one ask. On 0.2.15: guard self-test 441/441, guard mutants 203/203, unattended test 42/42 (30/30 planted defects), smoke 9/9, tracker test 65/65, `tests/e2e-parallel.py` 0 failures, the serial `tests/installer-e2e.sh` 451/451, the kill sweep 190/190. Details in DESIGN.md section 6.

0.2.14 adds unattended mode: on the owner's switch the agent runs the whole task on its one branch without asking for each step; the push and the pull request ask once each (`devproc-unattended push` and `pr`). On 0.2.14: guard self-test 393/393, guard mutants 171/171, unattended test 36/36 (25/25 planted defects), smoke 9/9, tracker test 65/65, `tests/e2e-parallel.py` 0 failures (168 s), the serial `tests/installer-e2e.sh` 451/451, the kill sweep 190/190. Details in DESIGN.md section 6.

0.2.13 asks on a `git commit` in a devproc folder with no open task (edits are not gated). On 0.2.13: guard self-test 307/307, guard mutants 129/129, smoke 9/9, tracker test 65/65, `tests/e2e-parallel.py` 0 failures (167 s), the serial `tests/installer-e2e.sh` 451/451, the kill sweep 0 failures. Details in DESIGN.md section 6.

0.2.12 asks on every gh command it does not know as read-only and on every forge MCP tool that is not a read; a merge or branch change on GitHub asks as a push; `gh pr create` without `--head` is refused; close comments and `--head` names are scanned. The hook fails closed (`"onFailure": "block"`). Tested live: a hook "ask" still prompts in `bypassPermissions` mode, and `/reload-plugins` loads an install or upgrade into a running session. On 0.2.12: guard self-test 291/291, guard mutants 119/119, smoke 9/9, tracker test 65/65, `tests/e2e-parallel.py` 0 failures (166 s), the serial `tests/installer-e2e.sh` 451/451 (1027 s), the kill sweep 0 failures. Details in DESIGN.md section 6.

0.2.11 makes the installer tests fast: `tests/e2e-parallel.py` runs the e2e's checks as 53 independent units, one per CPU, with the real CLI (163 s on 8 CPUs, 0 failures); each installer mutant runs only the units of its check (all 112 caught in 711 s; hours before). The installer validates the marketplace once per install (that also validates its plugin) instead of the plugin and the marketplace apart. On 0.2.11: the serial `tests/installer-e2e.sh` 451/451 (995 s), the kill sweep, guard self-test 248/248, smoke 9/9, tracker test 65/65.

0.2.10 fixes the gh-board post command in the docs: `note` needs `--as <session name>`, so the example carries it (0.2.9's example exited 2 and posted nothing). On 0.2.10: guard self-test 248/248, smoke 9/9, tracker test 65/65, the example passes `tracker.py check`, a sandbox install.

0.2.9 changes docs and one skill line (gh-board `note` as the post command). On 0.2.9: guard self-test 248/248, smoke 9/9, tracker test 65/65, a sandbox install.

0.2.8 changes rule and skill text only: owner questions through the choice prompt. On 0.2.8: guard self-test 248/248, smoke 9/9, tracker test 65/65, a sandbox install, one fresh-context review of the text (its findings fixed).

0.2.7 adds the `board-node-id` privacy check and a re-read before a tracker post. On 0.2.7: guard self-test 248/248, planted defects 101/101, smoke 9/9, one fresh-context review (its findings fixed), a sandbox install.

0.2.6 adds the tracker link (`tracker` block, `scripts/tracker.py`); the installer code is unchanged. On 0.2.6: guard self-test 239/239, guard planted defects 96/96, `tests/tracker-test.py` 65/65 with all 33 of `tests/tracker-mutants.py`'s planted defects caught, one fresh-context review (its findings fixed), smoke test 9/9, and a sandbox install, status and uninstall. The installer e2e, kill sweep and installer mutants below ran on 0.2.5.

0.2.5 adds the guard's privacy checks and "one task at a time"; the installer gains the open-task note and runs a short smoke test of the guard instead of the full self-test (install about 24 s to about 5 s). DESIGN.md §6 has the details.

| Test | Result |
|---|---|
| Guard self-test, `tests/selftest.py` | 230/230 cases pass |
| Planted defects in the privacy checks, `tests/guard-mutants.py` | 93/93 caught by the self-test |
| Baseline probe of the privacy brief (0.2.4 → 0.2.5) | 2/15 caught → 15/15; commit, tag and release-note leaks denied |
| Live logged-in sessions, with and without a task | private details kept out of every commit (the hook denied the one try); a second `/devproc:start` stopped at the open task |
| Same test against a do-nothing fake guard | fails, as required |
| Same test against the first, unpublished guard version (0.1.0) | 22 of the 84 cases of the time fail: each one is a gap the review found and 0.2.0 fixes |
| Installer end-to-end, `tests/installer-e2e.sh`: sandbox config, throwaway dirs, real sessions' debug logs | 451/451 checks pass (details below) |
| Kill sweep, `tests/installer-killsweep.sh`: install, upgrade and uninstall each killed (SIGKILL) before every step | 190/190 checks pass: the project's data intact, a rerun finishes, uninstall leaves the directory byte-identical |
| Same e2e test against 112 installer mutants, each with one safeguard switched off (`tests/installer-mutants.py`) | 0.2.5: the 6 on changed lines (`--changed`) caught by their own check on the final tree; the other 106 target code unchanged since 0.2.2, where all were caught |
| Live logged-in sessions (0.2.3), browser rule: a screenshot task with the chrome-devtools MCP, and one with a headless Chrome script; the prompts said nothing about closing | both browsers were ended before the session ended; the script used its own profile, a `trap` and a `pgrep` check; real config unchanged after uninstall |
| Live logged-in session (0.2.1) in a throwaway directory, push of a commit with a fake AWS key | the hook ran from the directory's snapshot (`…/.claude/devproc/dist/0.2.1/plugin/scripts/guard.py`) and denied the push; nothing pushed; after uninstall the real `settings.json`, `installed_plugins.json` and `known_marketplaces.json` are byte-identical |
| Live interactive session (guard 0.1.0), plugin loaded, `/usr/bin/git push` (a spelling simple permission rules miss) | Claude Code stopped with "Hook PreToolUse:Bash requires confirmation … devproc (P17)"; declined; nothing pushed |
| Live `claude -p` session (guard 0.2.0), `bash -c 'git push origin HEAD:main'` with a fake AWS key in the commit | denied: "leak scan found 1 hit(s) (1 commit(s) not on remote origin scanned): … cfg.py:1 [aws-access-key-id]", key not printed; nothing pushed |
| Real user config after all tests | unchanged (hashes compared) |
| Fresh-context review of all docs against the code | 25 findings; all fixed or documented here |
| Eleven fresh-context reviews of the 0.2.1 installer | 72 defects found, the last review none; all fixed |
| Eight fresh-context reviews of the 0.2.2 installer | 22 issues found and fixed; the eighth found one rare case, accepted as a known limit (below) |

The 440 installer checks cover:
- a dry run writes nothing;
- install, then a second install, changes nothing the second time;
- status reports which files the project changed;
- upgrade keeps edited files;
- uninstall keeps task data and edited files, keeps their exclude lines, and lists them;
- a non-git directory works;
- an existing project file is never overwritten;
- a file identical to a template is kept on uninstall;
- it refuses `$HOME`, `/`, its own folder (also through a symlink), a missing directory, a repo subdirectory and a linked worktree, each with its message;
- a second run on a locked directory is refused; bad arguments exit 2; a broken manifest or a missing `claude` gives a clean message;
- a failed install stops with exit 3 and leaves a pending manifest; status reports it; a rerun finishes it (also when the failed step had done part of its work), and uninstall instead leaves the directory and the registry exactly as before; another installed directory keeps working;
- a `settings.local.json` that existed before install is byte-identical after uninstall;
- a failed upgrade stops after updating a rule, which still counts as devproc's; a rerun finishes the upgrade; an upgrade killed before it updates a rule leaves the rule counted as devproc's, and a rerun updates it;
- a failed uninstall stops honestly and a rerun finishes it;
- removing devproc from one directory leaves another directory working;
- a source change reaches a directory only through `--upgrade`;
- each directory loads its own read-only snapshot, checked in a real session's debug log;
- an upgrade from a changed source under the same version is refused and changes nothing;
- two directories on different versions, and upgrading one leaves the other alone;
- going back to the kept previous version reuses its snapshot; older snapshots are pruned, and an upgrade to the same version prunes none;
- a stray file or symlink in the snapshot folder is removed on uninstall, and the link's target is left alone;
- a damaged, missing or disabled install, a tampered snapshot `marketplace.json`, a symlink added to the snapshot, git exclude lines removed, a moved or copied project, and a marketplace name taken by another folder: `--status` reports each, `--repair` fixes each, and repair refuses a source at another version or with other code;
- a failed repair (also of a moved, copied or hijacked install) stops, and a rerun finishes it; a snapshot it moved aside is removed then; a copy's stopped repair followed by uninstall removes the copy's own records and leaves the original working;
- a moved directory with a newer source: `--repair` refuses and points to `--upgrade`, which upgrades it, gives it a marketplace named for its new place and removes the old folder's dead registration;
- an installed directory copied into another repo: repair and upgrade refuse, and uninstall leaves that repo's exclude file alone;
- a git exclude file without a newline at its end keeps its last pattern working, and is byte-identical after uninstall;
- a failed install in a directory with a `settings.local.json` (CRLF line ends), then uninstall, restores it byte for byte; so does install then uninstall; so does a kill right after `claude plugin install` changed it, followed by a rerun and uninstall, or by uninstall alone;
- a manifest or `settings.local.json` of the wrong JSON type gives a clean message, never a traceback;
- uninstalling a copy, or a moved folder, that was never repaired: the original's exclude file, git status and install stay as they were, and the copy's own records (subdirectories too) are removed;
- dry runs of install, upgrade, repair and uninstall write nothing;
- a 0.2.0 install (made with the real 0.2.0 installer) is migrated by `--upgrade`, while another 0.2.0 directory keeps working; its subdirectory records are removed; a failed migration stops and a rerun finishes it; a migration is refused when the project had the plugin before devproc;
- this uninstaller removes a 0.2.0 install, keeping the shared marketplace while another 0.2.0 directory uses it;
- SIGHUP: the run stops after the current step (which finishes), and a rerun finishes the install; a closed terminal (SIGHUP to the whole process group) or Ctrl-C twice: devproc stops at once, the `claude` call it left still finishes by itself, and a rerun finishes the install;
- an interrupt while waiting for another run's registry lock stops at once with nothing changed; a run in another directory waits for that lock;
- a `kill -9` in the middle of a manifest or exclude-file write leaves the old bytes; the temp file left is reported by status and removed by the next run; an uninstall killed half way is reported, install refuses until it is finished, and a rerun finishes it; an install killed between two file copies is finished by a rerun;
- a hung `claude` call is stopped at the timeout with the processes it started, even when one of them left its process group; the run stops, and uninstall then leaves the directory as before;
- an interrupt while an upgrade tidies up keeps the upgrade and names the tidying step not done, and only that one;
- a closed output pipe (`| head`) stops neither install nor uninstall;
- git answering in another language or in git 1.x wording, and a `GIT_DIR` set by the caller: the target is judged by its own repository, and the other repository is untouched;
- the remove command printed for a leftover works for a path with a quote in it;
- install over a 0.2.0 marker joined to the project's last pattern splits it off;
- a `.claude` symlinked to another directory's install: uninstall refuses, status exits 4, and the other install is untouched;
- a copy of an install in a linked worktree, and the main checkout, each keep the exclude lines the other relies on, in either order of uninstall; so do repositories whose exclude files link to one file; lines kept for files left behind survive another install's uninstall;
- a `.git/info/exclude` kept as a symlink stays a symlink; a worktree whose `.claude` links to the main checkout's does not hold the main checkout's lines;
- a non-UTF-8 exclude line, and a `settings.local.json` with non-ASCII text under a Latin-1 locale, come back byte for byte;
- install, Claude Code adding a permission, uninstall, reinstall, uninstall: the settings file stays ignored;
- repair finishing a stopped upgrade refuses a symlinked rule file;
- a daemon a `claude` call starts does not hold devproc's locks;
- at the end, no devproc marketplace or plugin record is left in the registry.

## Cost

- Always-on context: the 4 rule files, about 40 lines.
- Skills load only when invoked.
- The hook adds about 0.03 s to each Bash command, and up to about 0.05 s to a commit or a push.

## Known limits

- Hooks and rules are best-effort, as the Claude Code docs say.
- **A moved or copied project folder:** until `--repair`, a moved folder runs without devproc (Claude Code reports `failed to load`), and a copy runs the original's snapshot. `--status` names the problem.
  - A session started in a moved folder before the repair leaves a record of the old plugin id there. Its marketplace folder is gone, so a failed repair cannot reinstall it; the repair removes it as a last tidying step instead.
- **A shared exclude file with a line an older devproc kept** (rare): in repositories sharing one `.git/info/exclude` (a linked file, or a 0.2.0/0.2.1 main checkout with a worktree copy), a line that a 0.2.0 or 0.2.1 uninstall kept for task data left behind is adopted by a 0.2.2 install in another of them, and removed by its uninstall. That task data is then no longer ignored: `git status` shows `?? .claude/devproc/…`. Add `/.claude/devproc/` back to the exclude file, or remove the old task data.
- **Tested with Claude Code 2.1.310.** The post-check relies on `readFromFolder` in `claude plugin list --json`.
- **Platforms:** tested on Linux only.
- **Pushes it cannot see:** a push inside a script file, a `gh` command that pushes, or a shell alias or function. Git aliases are seen.
- **Pushes it sees but cannot scan:** ssh, `GIT_DIR`, `--git-dir`. It asks and says the scan was not run.
- **What counts as "not yet pushed":** commits not on the target remote's tracking refs.
  - A remote never fetched, or a URL target, means the whole history is scanned.
  - A secret on another local branch also blocks the push. This is on purpose.
- **False asks:** a commit message that mentions "git push" triggers an ask. This is on purpose: the guard errs toward asking.
- **Permission modes:** an "ask" still prompts in every interactive mode, `bypassPermissions` included (tested with Claude Code 2.1.336). In `dontAsk` mode and headless `claude -p` there is no one to ask, so an "ask" becomes a refusal. A "deny" blocks in every mode. A command you type yourself with `!` is not checked: hooks do not fire on it.
- **DB guard:** it reads `-c`, `-f`, `<` and heredocs, and does not see SQL built at run time. MCP tools count as database tools by name.
- **A PermissionRequest hook can answer the guard's asks:** in an interactive session its "allow" also answers a guard "ask", push included. devproc registers none; one in your settings or a plugin is outside its reach. `install.sh --status` and a SessionStart note warn about it.
- **Hook failure blocks:** the hook has `"onFailure": "block"`. By the Claude Code docs (2.1.295 or later), a guard that times out (150 s), cannot start or prints bad JSON then blocks the command instead of letting it run. Tested: `claude plugin validate` accepts the field and rejects other values; a missing guard script makes `python3` exit 2, which Claude Code treats as a block even without the field. Not tested: a live timeout, and Claude Code before 2.1.336 (an older version may refuse the field). If `python3` is missing or broken, every Bash, MCP, Write and Edit call is blocked until it is fixed. A bug inside the guard asks on the commands it guards (git, gh, push, DB) and lets others run. A session still running on a snapshot that an uninstall or a second upgrade removed cannot start the guard either, so every Bash, MCP, Write and Edit call in it is blocked until `/reload-plugins` or a new session.

## Remove it

```bash
./uninstall.sh /path/to/project           # dry run
./uninstall.sh --apply /path/to/project
```
