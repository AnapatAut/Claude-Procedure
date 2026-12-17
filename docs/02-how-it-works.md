# 2. How it works

## A task under devproc

1. `/devproc:start fix-login-redirect Light 123`
   - Checks `123` against the project's tracker block (`tracker.py`; asks once which tracker when there is none), looks the item up when a read command is set, and writes `- Ticket: item 123` after the owner confirms it.
   - Creates `.claude/devproc/tasks/2026-10-24-fix-login-redirect/` with `TASK.md`, `DECISIONS.md` and `run/`.
   - Records the profile (Light, Standard or Heavy) and the mode: step-gated by default, autonomous under a written mandate, or unattended when the owner picks "Unattended (devproc)" (the task then runs on its own branch up to a pull request, taking the Recommended option for questions and decisions).
2. `/devproc:baseline capture login -- curl -s localhost:3000/login -i`
   - Saves the output before any edit, with the git SHA and the exact command.
   - A baseline is never replaced afterwards.
3. Claude makes the change.
4. `/devproc:baseline compare login`
   - Diffs the new output against the baseline.
   - Every difference must be listed under "Expected changes" in `DECISIONS.md`. Anything else counts as a regression.
5. `/devproc:verify`
   - Runs typecheck, tests, lint and build from `config.json`, plus `git status`, a leak scan and a failure-mode check.
   - Since 0.2.38 it also flags a line that changed only inside its spacing (`moved = [` to `moved =[`), the check `spacing`.
   - In unattended mode, stage the task's files first, then verify, then commit.
   - Raw output goes to `run/verify-<time>/`.
   - Any non-zero exit is red.
6. `/devproc:present`
   - Shows the step in a fixed format: diff, check table, mistakes made, SAFE / CORRECT / SECURE, manual test steps, decisions needed, out-of-scope finds.
   - Then Claude stops and waits for you.
7. You say "commit". Later you say "push":
   - The hook runs a leak scan on the commits that are not yet on the target remote.
   - If the scan finds a secret, the push is blocked, and the message names the file, line and pattern (never the secret itself).
   - If the scan is clean, Claude Code asks you to confirm the push.
   - Since 0.2.17 your go can be the only ask: Claude asks it as a choice prompt with the header `Push` and the line `devproc push: <remote> <branch>=<commit>`. When you pick "Push (devproc)", that one plain push runs without a second prompt (still after a clean leak scan). Your own `ask` rule on `git push`, if you have one, still prompts.
8. `/devproc:close`
   - Drafts the tracker comment, with every number taken from a command.
   - It is posted only on your go. Done is never set by Claude.

Three more skills cover the rest of the procedure:
- `/devproc:decision` records your rulings, quoted and dated.
- `/devproc:mistake` logs mistakes and applies the recurrence ladder:
  - first repeat of a rule: automate it or add a checklist line;
  - second repeat: the step cannot close until the owner acknowledges it in writing.
  The count comes from `scripts/mistakes.py` (since 0.2.36), which reads the append-only ledger: a later row that starts "Verification of A-nnn", "Status of A-nnn" or "Correction of A-nnn" sets that row's current status and is no repeat of the same rule. With no option it prints every row's current status and each rule's step.
- `/devproc:feedback` prints the feedback log about devproc itself, when you turned it on in `config.json`. Claude adds an entry when an issue shows up; the log never leaves the machine unless you share it.

## Files in a project

```
<project>/
  .claude/
    rules/devproc/        00-precedence.md  10-modes.md  20-safety.md  30-work.md
    devproc/
      config.json         commands, leak patterns, ignored paths
      MISTAKES.md         rules, ledger, ladder
      manifest.json       what devproc installed, with hashes (used by status, upgrade, repair, uninstall)
      dist/<version>/     read-only plugin snapshot: what Claude Code loads in this directory
      CURRENT             name of the active task folder
      session-version     the devproc version the last session start here saw (since 0.2.18; removed by uninstall)
      tasks/<date>-<slug>/ TASK.md  DECISIONS.md  run/
    settings.local.json   registers the snapshot as this directory's marketplace and enables the plugin, for this directory only
```

In a git repo, devproc must be installed at the top level of the main checkout, and these paths go into `.git/info/exclude`, which is local and never committed. Nothing is committed by accident, also after uninstall: the exclude lines stay while task data stays.

To share the rules with a team:
- in `.git/info/exclude`, delete the `/.claude/rules/devproc/` line and the `# devproc: …` line above it, then commit that folder;
- add the config with `git add -f .claude/devproc/config.json`. Its `leakPatterns` then become readable by everyone with the repo: in a public repo, keep internal host names out of it;
- keep the `/.claude/devproc/` line: that folder also holds `manifest.json` (with the absolute path of the devproc source), the plugin snapshot, `CURRENT` and task evidence.

After that:
- an uninstall deletes the committed rule files and `config.json` that are still as seeded, and git shows them as deleted;
- a teammate who runs `install.sh` gets the exclude line added again in their clone. Tracked files stay tracked, but a new rule file they create is hidden from `git status` until they add it with `git add -f`;
- committed rule files identical to the templates count as the project's own in a teammate's install, so upgrades never change them. Update them by hand and commit.

## The rules (always loaded)

| File | Says |
|---|---|
| `00-precedence.md` | which document wins on a conflict; how to use devproc is in the skill `/devproc:usage` (since 0.2.18); facts come from commands, not memory; evidence lives in `run/`; a check must be proven able to fail |
| `10-modes.md` | step-gated by default; a wait for an outside action is a choice prompt too, and a Stop hook notes a turn that ends without one (since 0.2.30); a step the agent can run on the owner's go is an approval ("Approve merge" after `ship` without merge, never auto-taken), the wait only for owner-only actions, and a prompt outside the choice prompts is announced first with an `EXPECTED APPROVAL:` line (since 0.2.37); a command the owner types in the session is plain text in backticks, and the Stop hook stays quiet for it (since 0.2.32); every owner question asked with the host's choice prompt, one at a time (except the named pairs Mode + Mandate, when the range is not the whole task, and Post + mark closed, since 0.2.19; since 0.2.24 a Mode click alone means the whole task; since 0.2.39 the close is one Post question for all items, which closes the task and sets shipped items Done), in short text (a CAPS result line, a CHECKS line, the question), the best clean and safe option first and marked (Recommended); modes govern step gates, questions and decisions, never Claude Code's permission mode; only the owner sets a mode, with a click in the `Mode` choice prompt (`/devproc:start` or `/devproc:mode`, at any time); the agent may only switch down (`devproc pause "<reason>"`) and then asks the Mode question once to restore; autonomous runs only under a written mandate (step gates inside it skipped, questions and decisions still asked); unattended runs (only the owner's switch; the whole task without asks on its one branch, the Recommended option auto-taken and recorded, the four hard stops still asked, a commit only after a clean verify, push and pull request asked once together with `ship`; ends with the task); the 7-item stop list; work in a task (the hook asks on a commit with none open); one task at a time (a new task starts only after the one in `CURRENT` is closed; the guard refuses changing `CURRENT` until then); the presentation (the full one to `run/`, a short form in chat) |
| `20-safety.md` | push only on a go; staged paths explicit; DB read-only by default; protection only grows (no deleting tests to go green); privacy: what never leaves the machine, made-up values instead, the private-names list |
| `30-work.md` | baseline before the edit; differences need a DECISIONS row; the re-verify list; the mistake ladder; how decisions are recorded; files changed with the host's edit tools, read commands plain (since 0.2.29); browsers: each session its own, closed when done |

The project owns these files. Edit them as its procedure evolves. Upgrades never overwrite a file the project has changed.

## The guard hook

It runs before every Bash command, every MCP tool call and every Write, Edit, MultiEdit or NotebookEdit call. It takes about 0.03 s, or up to about 0.05 s for a commit or a push. It never auto-approves anything; the only files it ever changes are stale `UNATTENDED`, `AUTONOMOUS` and `PAUSED` switch files, which it deletes. Its messages name the procedure part they enforce: P8 (P8b for privacy), P17 or P18 in `docs/PROCEDURE.md`.

| Command | Decision |
|---|---|
| a local push: `git push`, `git -C x push`, `/usr/bin/git push`, `env X=1 git push`, `cd x && git push`, `(cd x; git push)`, `bash -c 'git push'`, `$(git push)`, `` `git push` ``, `eval git push`, alias `git p` = push | **ask**, after a leak scan of the commits not yet on the target remote (the reason says what was scanned) |
| any local push above, when those commits contain a secret pattern (also in a merge commit) | **deny** |
| exactly `git push <remote> <ref> ...` (no options, nothing else in the command) after the owner picked "Push (devproc)" for a `Push` question naming that remote, those refs and their current shas (`.claude/devproc/PUSHPASS`, 10 minutes, the same repo and git config and hooks), leak scan clean (since 0.2.17) | **allow**, once: the pass is deleted first; a second push, `-u`, `--force`, a commit made after the click, or a changed config **asks** as above. Every `Push` answer first removes an earlier pass; no pass when one of these settings is set: `remote.<r>.push`, `pushurl`, `mirror`, `receivepack`, `url.*.pushInsteadOf`, `push.followTags`, `recurseSubmodules`, `pushOption`, `submodule.recurse`; the hook's note names the resolved push URL |
| exactly `git push <remote> <branch>` after the owner picked "Push (devproc)" for a `Push` question with a `devproc commit+push: <remote> <branch> tree=<sha> parent=<sha>` line (the branch checked out at that parent, the staged files that tree, at the click; since 0.2.19; each id in full or its first 12 characters since 0.2.33, the pass holding the full ids), leak scan clean | **allow**, once, when the pushed commit has exactly that tree and that one parent; two commits, more staged files or another branch **ask** |
| exactly `git push <remote> <branch> v<X>` after such a click whose line also named `tag=v<X>` (new at the click): v<X> an annotated tag on that commit (since 0.2.31) | **allow** once; a lightweight tag, a tag on another commit, another tag or the branch alone **ask** |
| exactly `gh release create v<X> --verify-tag --notes-file <file>` in plain words, alone, from the project's root, after such a click whose line also named `notes=<sha256>` or `notes=run/<file>` (hashed at the click, since 0.2.33) (`.claude/devproc/RELEASEPASS`, 10 minutes): the file a regular file of at most 2 MiB, not named `-…`, with the clicked sha256, v<X> an annotated tag on a commit with the clicked tree and parent, the same tag object on the pushed remote, that remote the repo's only one, no `gh-resolved` setting, no `GH_REPO` or `GH_HOST`, git's config unchanged, privacy scan clean (since 0.2.31) | **allow** once; anything else, also the command split over two lines, **ask** |
| exactly `python3 -I <devproc's own tracker.py> post <id> <file> --sha256 <sha>` in plain words (no `$`, backticks, globs, spaces), alone, run from the project's root, after the owner picked "Post (devproc)" for a `Post` question with `devproc post: <id> sha256=<sha>` or `file=run/<path>` (hashed at the click, since 0.2.33) (`.claude/devproc/POSTPASS`, 10 minutes; since 0.2.19) | **allow**, once, when the file's sha256 and `config.json` are as at the click; anything else **asks** as below |
| `ssh box 'git push'`, `GIT_DIR=… git push`, `git --git-dir=… push`, quoted text such as a commit message mentioning git push | **ask**, and the reason says the leak scan was NOT run |
| git's short form of a long option the guard reads (git takes any unique prefix): `git commit --mess …`, `git commit --auth …`, `git tag --clean strip …`, `git merge --abo`, `git push --tag`, `git push --follow`, `git push --rep=…`, also through a git alias and in `git commit-tree` (since 0.2.25; spell the option in full) | **deny** |
| a push through a shell alias (`!git push …`), an alias that sets git options before `push`, or a git command that is no builtin and sets or reads its own config (`-c`, `--config-env`, `GIT_CONFIG*=`, `GIT_DIR`, `GIT_COMMON_DIR`, `--git-dir`, `HOME=`, `XDG_CONFIG_HOME=`, or a `git config`, a write to a `gitconfig` file or such an assignment earlier in the same command line), or a chain of more than 10 aliases (push only); the same for a commit through an alias the command sets or reads itself (since 0.2.25; a plain alias `push …` or `commit …` in the repo's config, also an alias of one, is read with its options and scanned) | **ask**, and the reason says the leak scan was NOT run |
| `git commit` (`-m`, `-F file`, `-F -` with a here-document or here-string, `-m "$(cat <<EOF …)"`, `--trailer`, `--author`, `GIT_AUTHOR_EMAIL=`, `-c user.email=`, `-a`, an alias), `git tag` (`-m`, `-F`, its name, the tagger of an annotated tag), `git merge -m`, `git notes add` whose text, staged lines, file names or identity hit a leak or privacy check | **deny** |
| the same with text the hook cannot read: `echo … \| git commit -F -` (or `-F /dev/stdin`), a missing `-F` file, a folder that is not a repo | **ask**, and the reason says the scan was NOT run |
| `gh release`, `gh pr`, `gh issue`, `gh gist` or `gh api` text (`--title`, `--body`, `--notes`, `-F file`, `-f field`), or a GitHub/GitLab MCP write tool's input, that hits a check | **deny** |
| `gh release create\|edit\|upload\|delete`, `gh issue create`, `gh gist create\|edit`, `gh repo create\|edit`, `gh api` with a non-GET method, or fields without `-X GET`, or a graphql `mutation`, an MCP tool that opens an issue, when its text is clean | **ask**: it publishes without a push |
| `psql -c 'DROP TABLE x'`, `psql -f migrate.sql` (file contains a write), `psql` with no visible statement, `sqlite3 db 'delete …'`, `dropdb`, `supabase db push`, `prisma migrate deploy`, `npm run db:push` | **ask** |
| `redis-cli set k v`, `mongosh --eval 'db.x.insertOne(…)'` | **ask** |
| an MCP tool whose server or tool name says database (`db`, `sql`, `postgres`, `supabase`, `mongo`, …) and whose input contains a write | **ask** |
| `devproc gate "<text>"` (since 0.2.23: a gate line with the clock's time, marked as the agent's) | **allow** |
| unattended mode (a valid mandate): `devproc ship --title T --body-file F` (or the old name `devproc-unattended`) with a clean leak scan and clean text, typed alone (also `push` and `pr` alone) | **ask** once, naming the branch, origin's recorded URL and repo and the PR title (`--dry-run`: no effect); since 0.2.22 with `--merge` also MERGE (the base and the commit it is fast-forwarded to) and with `--release V --notes N` also RELEASE (the tag, the release title and the notes file, title and notes privacy-scanned) |
| unattended mode: `devproc ship` with an argument the guard cannot read (an unknown option, `--opt=value`, an abbreviation), `--release` without `--notes` and `--merge`, or `--draft` with `--merge` | **deny** (since 0.2.22) |
| unattended mode: `git commit` when the task's latest verify run (its `checks.tsv` written last) is missing, has a non-zero check or none at 0, or has no `tree.txt`; when the files changed since that `tree.txt`; when a file is untracked or unstaged (unstaged allowed with `-a`) or flagged assume-unchanged or skip-worktree; a commit of some paths or hunks only (paths, `-o`, `-i`, `--pathspec-from-file`, `-p`, `--interactive`, or git's short form of one, such as `--patc`); `git merge` (not `--abort`) and `git commit-tree` | **deny** |
| unattended mode: a raw `git push` or `gh pr create`, `devproc push`, `pr` or `ship` with a prefix, path or other command, `gh pr merge` | **ask**, as without the mandate |
| writing, moving or removing `.claude/devproc/CURRENT` while the task it names is open or parked (no Status line counts as open): Write, Edit, a redirect, `tee`, `mv`, `rm`, `cd … && … > CURRENT`, `python3 -c`, a here-document a shell or python reads, quotes inside the name, `$PWD/`, `$(echo …)` or backticks, braces, globs (reading it with `cat`, `grep` or `git log` is fine, and since 0.2.39 with `$(< …)`, while awk and sed stay refused; a commit message naming it is fine; since 0.2.19). Since 0.2.39, once `.claude/devproc/CLOSED` exists, a task counts as closed only when that record, written by the owner's close click, names it | **deny** |
| writing, moving or removing `.claude/devproc/CLOSED`, the record of the tasks the owner's close click closed (since 0.2.39) | **deny** |
| writing, moving or removing `.claude/devproc/UNATTENDED`, `AUTONOMOUS`, `PAUSED`, `PUSHPASS`, `POSTPASS` or `RELEASEPASS` (also through `$(echo …)`, `$(printf …)`, backticks, braces, a variable or a glob right in that folder, since 0.2.19; Bash, Write, Edit, `git stash`/`add -f` of it), or running `devproc` (or `devproc-unattended`) with anything but `status`, `pause`, `push`, `pr` or `ship`, or the mode hook (also through `bash <path>`, a pipe into a shell, or a here-document a shell reads; `push`, `pr` and `ship` go to the rows above) | **deny** |
| `git status`, `git log --grep push`, `grep push`, `psql -c 'select 1'`, `psql -c "select replace(…)"`, `redis-cli get k`, everything else | no effect |

Built-in leak patterns:
- private keys;
- AWS key ids (`AKIA…`, `ASIA…`) and `aws_secret_access_key = …`;
- GitHub tokens (`ghp_…` and similar, `github_pat_…`), Slack, Anthropic and OpenAI keys;
- JWTs;
- `password = "…"`-style assignments;
- credentials inside URLs;
- your home path, alone or with a path below it, and another user's home with a path below it (`/home/<name>/…`, `/Users/<name>/…`, `C:\Users\<name>\…`); a bare `/home/<name>` is often a web route and passes, so does a placeholder name such as `user`, `runner`, `ubuntu` or `jovyan`. Your own name never passes. `$HOME` counts too when it ends in your user name (except `/root`).

Built-in privacy checks (P8b), on file lines and names, commit and tag messages, authors, branch and tag names, and `gh` text:
- session links and ids (`claude.ai/code/session_…`, `session_0…`) and a `Claude-Session:` line at the start of a message line;
- tailnet names (`<host>.<tailnet>.ts.net`), addresses (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) and Tailscale keys;
- Slack and Discord webhooks, bearer tokens, SSH public keys;
- GitHub Projects node ids (`PVT_…`, `PVTI_…`): a private board's internal ids; name items as `item N`. In a `gh api` call (fields, query, input) they are addresses and pass, so text sent that way that names one is not caught;
- emails, except noreply addresses, `git@` forge addresses, image names such as `icon@2x.png`, and reserved domains (`example.com`, `.example`, `.invalid`, `.test`, `.localhost`). On a push only your own commits' authors are checked;
- UUIDs, except test ones made of at most three different digits (`77777777-7777-4777-8777-777777777777`), RFC 4122 namespaces, the Bluetooth base UUID, and ids in `.sln`, `.csproj` and Xcode project files;
- binary files (they cannot be scanned), and any file over 20 MB, except common assets: images, fonts, `.jar`. A file git calls binary only because `.gitattributes` says `-diff` is read and scanned as text;
- this machine's user and host name, unless they are common words (`ubuntu`, `runner`, `localhost`);
- the private names listed in `~/.config/devproc/private-names` and `<main .git folder>/privacy-local`.

Placeholders pass: `tail0000.ts.net`, the range itself (`100.64.0.0`, `fd7a:115c:a1e0::`), `/home/user`. A hit names the check and where it is, never the matched text. `privacyAllow` in `config.json` adds the owner's narrow exceptions, each with a reason. The README, "Adapting it", gives the format.

Each project adds its own patterns (hostnames, ports, key names) in `config.json` under `leakPatterns`; the README, "Adapting it", gives the format. `leakIgnorePaths` excludes fixture folders. An invalid pattern makes the scan report "could NOT run", never "clean".

`/devproc:verify` also scans uncommitted and untracked files. Scans need git: in a directory that is not a git repo they report "could NOT run".

CLI scans, exit 0 clean, 1 hit, 2 could not run:
- `guard.py --scan-history DIR`: every commit, branch and tag; use it before a first public push or a release;
- `guard.py --scan-text FILE` (`-` for stdin): one text the hook cannot see, such as a tracker post or a feedback block. `/devproc:close` and `/devproc:feedback` run it.

## Other PermissionRequest hooks (since 0.2.16)

In an interactive session, a PermissionRequest hook's "allow" also answers the prompt of a guard "ask", push included (probed live with Claude Code 2.1.337). devproc registers no such hook. `guard.py --foreign-permission-hooks DIR` lists the ones registered in user, project, local and managed settings and in enabled plugins: exit 0 none, 1 found, 2 a file could not be read. `install.sh --status` prints a WARNING line for each, and a SessionStart hook (`guard.py --session-start`) has the agent tell the owner at the start of a session.

## After an install or upgrade (since 0.2.18)

The same SessionStart hook compares the plugin's version with `.claude/devproc/session-version`. When they differ, or the file is missing (the first session after an install), it tells the agent once to read the skill `/devproc:usage` and the rules again, then records the version. It runs once per session start (also on `/clear`, resume and compaction), never per tool call. A session that only runs `/reload-plugins` gets no session start: the installer's last lines say what to tell open sessions.

## The Stop hook (since 0.2.30)

A lost switch comes first (since 0.2.34, item 33): when the open task's `Mode:` line in `TASK.md` names autonomous or unattended and no switch file of that task backs it (a test run once deleted the live `AUTONOMOUS` file), the hook gives one note at every turn's end, whatever the turn did: the task runs step-gated now, so the agent stops working as if it did not, tells the owner, answers the owner's open questions, then asks the Mode question once with the lost mode first. `devproc status` prints the same as a `mode lost:` line, and `devproc pause` records the lost mode as the previous one and sets the `Mode:` line to step-gated, which ends the note. A mode that ends on purpose is no lost switch: when the guard deletes a switch file because its task was parked, closed or is no longer the one in `CURRENT`, it also sets that task's `Mode:` line to step-gated with the reason, so a parked task that is resumed runs step-gated with no note (D-02). Review round 2 found that this write, and the hook's older writes of the switch, pass and task files, wrote a fixed `<file>.tmp` name and could follow a link an agent planted there or at the task's folder (security finding S-1). Since 0.2.34 every such write goes through a new temp file (`mkstemp`) renamed over the target, a task's files are written only when its folder is itself under the real `.claude/devproc/tasks` and the file is no link, TASK.md is read with `O_NOFOLLOW` (so a link swapped in after that check is not followed either), and `DECISIONS.md` is appended with `O_NOFOLLOW`. A link swapped in at the task's folder between the check and the write is not covered: the write then lands in the link's target folder, but only as a file named TASK.md or DECISIONS.md (a new file renamed over that name, or a line appended to it), or a short-lived `.TASK.md.*.devproc-tmp` file, never under any other name. A Mode click on a task whose TASK.md is a link or no regular file is refused. A Mode click or a pause whose `Mode:` line cannot be written says so in its note.

Rule `10-modes.md` says a turn that waits on the owner ends with a choice prompt. When Claude Code is about to end a turn, `unattended.py --stop-hook` reads the turn from the transcript: the entries back to the first user entry of another prompt (user entries carry the turn's `prompt_id`; a subagent's entries are skipped). While the task in `CURRENT` is open in step-gated or autonomous mode, a turn that called tools and whose last call was not `AskUserQuestion` gets one note to the agent (`additionalContext`): the turn goes on, and the agent asks the prompt it owed or ends the turn. It stays quiet for a turn with no tool call (a plain answer), while background tasks run (their result wakes the agent), in unattended mode, when it already spoke in this turn (`stop_hook_active`), and when anything cannot be read. Since 0.2.32 it is also quiet when the turn's last text (`last_assistant_message`) names a slash command in backticks that is not a devproc skill the agent runs: a command the owner types next, said in plain text (item 50). It never blocks the owner. Rulings: task 2026-12-09-stop-prompt-warn, D-01 to D-03; task 2026-12-10-owner-command-plain-text, D-01 and D-02.

## The reviewer agent

`devproc-reviewer` has the Read, Grep, Glob and Bash tools and none of the session's context. It is read-only by instruction: Bash could write, so its prompt forbids edits, commits, pushes and DB writes. It reads the rules, the task files, the diff and `run/`, then lists findings with a severity: blocker, should-fix or note. Use it before presenting a Standard or Heavy step.
