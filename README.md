# devproc

A general dev procedure (`docs/PROCEDURE.md`) packaged as Claude Code config, installed **per project directory**. Each project gets its own copy of the rules and changes them as it evolves. Nothing applies to directories where devproc is not installed.

- Docs for deciding whether to adopt it: `docs/01-why-and-what.md`, `docs/02-how-it-works.md`, `docs/03-adopting.md`.
- Design and research: `DESIGN.md`.

Requirements: `python3` 3.8 or later, `git`, and the Claude Code CLI. Tested on Linux with Claude Code 2.1.310 and git 2.43. macOS is untested; Windows is not supported.

## What a project gets

| Piece | Where | What it does |
|---|---|---|
| Rules (4 files, about 50 lines) | `<dir>/.claude/rules/devproc/` | always-on procedure: precedence, modes and stop list, git and DB safety, baseline / verify / mistakes / decisions. Project-owned: edit freely. |
| Config | `<dir>/.claude/devproc/config.json` | typecheck / test / lint / build commands, extra leak patterns, ignored paths, privacy exceptions |
| Private names (optional, per user) | `~/.config/devproc/private-names` | this machine's host, user, client and project names, one per line; never in a repo. Not written by the installer |
| Mistakes ledger | `<dir>/.claude/devproc/MISTAKES.md` | rules, ledger, recurrence ladder |
| Plugin `devproc@devproc-<id>` (local scope) | read-only snapshot `<dir>/.claude/devproc/dist/<version>/`, enabled in `<dir>/.claude/settings.local.json` | hook + skills + reviewer agent, for this directory only. Sessions load this snapshot, never the clone |
| Hook (PreToolUse) | plugin | see below |
| Hook (PostToolUse on AskUserQuestion) | plugin | reads the owner's real answer to the `Mode` question (`/devproc:start`, `/devproc:mode`, or the agent's restore question after a pause): "Step-gated (devproc)", "Autonomous (devproc)" or "Unattended (devproc)" sets the mode (since 0.2.16; unattended since 0.2.14); "Push (devproc)" for a `Push` question writes a one-time push pass (since 0.2.17) |
| Hook (SessionStart) | plugin | tells the agent when a PermissionRequest hook is registered (devproc has none), so it warns the owner: such a hook can answer the guard's asks (since 0.2.16); once per devproc version per folder, tells it to read `/devproc:usage` and the rules again (`.claude/devproc/session-version` records the version it said; since 0.2.18) |
| Command `devproc status\|pause\|ship\|push\|pr` | plugin `bin/` | the mode's status; `pause "<reason>"` switches to step-gated (the agent may run it); `ship`, `push`, `pr` for unattended mode. `devproc-unattended` is the old name, kept since 0.2.16 (still there in 0.2.18); its `on` and `off` were removed |
| Skills | plugin | `/devproc:start`, `mode`, `baseline`, `verify`, `decision`, `mistake`, `present`, `close`, `feedback`, `usage`; `mode`, `close` and `feedback` only the owner can run; `start` the agent may run too (since 0.2.19), only after the task in `CURRENT` is closed. `usage` (since 0.2.18) is the guide: each command, who runs it, its exact arguments, what it does, the choice prompts devproc reads, the feedback log ([docs/04-usage.md](docs/04-usage.md)) |
| Agent | plugin | `devproc-reviewer`: fresh-context review, read-only by instruction (it has Bash) |

What the hook does:
- **Ask** on every `git push` spelling it recognises, with one exception (since 0.2.17): the push the owner clicked.
- **The Push click:** the agent asks the push go as a choice prompt with the header `Push`, whose question carries one line `devproc push: <remote> <ref>=<sha> ...` (each sha as `git rev-parse <ref>` prints it). When the owner picks "Push (devproc)", the hook checks each ref is at its sha and writes `.claude/devproc/PUSHPASS` (task, repo, remote, refs, a fingerprint of git's config and hooks; 10 minutes). The guard then **allows** exactly that push once, without a second ask: a plain `git push <remote> <ref> ...` (no options, nothing else in the command; `-u` and `--force` ask), the leak scan clean, the same repo, remote, refs and shas, git's config and hooks unchanged; it deletes the pass first. Anything else asks as before. Every answer to a `Push` question first removes an earlier pass. No pass is given when one of these git settings is set, since they change where or what a push sends: `remote.<r>.push`, `pushurl`, `mirror`, `receivepack`; `url.*.pushInsteadOf`; `push.followTags`, `recurseSubmodules`, `pushOption`; `submodule.recurse` (also when git cannot read its settings): such a push asks. The hook's note and the gate line name the push URL the remote resolves to (its `url`, also after `url.*.insteadOf`; a `user:token@` part is left out). The agent writing the pass is **denied** for the common spellings, as for the other switch files; an agent with a full shell can still write it (as it can push by other means): the owner's go is the limit.
- **Commit + push in one click** (since 0.2.19): when a commit comes right before the push, the `Push` question carries `devproc commit+push: <remote> <branch> tree=<git write-tree> parent=<the branch's sha>` instead; the click is the commit's word and the push's go. The hook checks the branch is checked out at that parent and the staged files are that tree; the guard then allows the plain `git push <remote> <branch>` once only if the pushed commit has exactly that tree and that one parent (a second commit, more staged files, another branch: ask). The commit message is not bound; the leak scan still reads it.
- **The Post click** (since 0.2.19): a tracker post (`tracker.py post`) asks as a `Post` question with one line `devproc post: <id> sha256=<the file's sha256>`. On "Post (devproc)" the hook writes `.claude/devproc/POSTPASS` (task, item, sha256, `config.json` pinned; 10 minutes); the guard allows exactly `python3 -I <devproc's tracker.py> post <id> <file> --sha256 <sha>`, alone, in plain words (no `$`, backticks, globs or spaces), from the project's root, once, when the file and the config are unchanged; `tracker.py` refuses a file whose sha256 differs. Anything else asks as before. The config is checked when the command starts; `tracker.py` reads it again a moment later.
- Before a **local** push, it scans the commits not yet on the target remote; a leak-pattern hit means **deny**.
- If it cannot pin the push to a local repo (ssh, `GIT_DIR`, `--git-dir`, quoted text), it **asks** and says the scan was **not** run.
- **Ask** on DB writes and migration commands.
- **Ask** on every `gh` command it does not know as read-only, and on every GitHub or GitLab MCP tool that is not a read; a merge or branch change on GitHub asks as a push; `gh pr create` without `--head` is **denied** (since 0.2.12).
- **Ask** on a `git commit` in a devproc folder with no open task (`.claude/devproc/CURRENT`), since its decisions and evidence would not be recorded; edits are not gated (since 0.2.13).
- **Unattended mode** (since 0.2.14): the agent runs the whole task without asking for each step, commits included, on the task's one branch; since 0.2.15 it takes the Recommended option for questions and decisions and records each as auto-taken, except the four hard stops (security finding, shared or production DB write, deploy or tracker Done, environment failure), which still ask. A `git commit` is **denied** unless it records exactly what the task's latest `/devproc:verify` checked: every check at 0 in its `checks.tsv`, the files unchanged since its `tree.txt` (`guard.py --tree-state`, a hash of HEAD, the changes and the untracked names, `.claude/devproc/` left out), nothing untracked, nothing unstaged (unless `-a`), no paths, `-o`, `-i`, `--pathspec-from-file`, `-p` or `--interactive` (nor git's short forms of them, such as `--patc`), no path flagged assume-unchanged or skip-worktree; `git merge` and `git commit-tree` are denied. The push and the pull request still **ask** the owner, once together: `devproc ship --title T --body-file F` checks the PR first, then pushes, then opens the PR (`push` and `pr` alone ask once each). Since 0.2.22 the same one ask can end the task (items 39, 41): `devproc ship ... --merge [--release V --notes N]`, when the mandate's Range names merge (and release), then fast-forwards main (or `--base`) on origin to the shipped commit with a plain push (no force: a main that moved stops it), and tags that commit `vV`, pushes the tag and creates the GitHub release. Everything is checked before the first push (the base exists on origin, the tag exists nowhere, plugin.json's version is V when the project has a plugin.json, the tagger is a noreply address); the ask names the base, the commit, the tag, the release title and the notes file, whose text is privacy-scanned; an argument the guard cannot read is **denied**, and options are taken only as two words (`--base main`). The local main follows only as a fast-forward and only when no worktree has it checked out. `devproc push` (after a clean leak scan) and `devproc pr --title T --body-file F` (text scanned clean) build the exact commands, `git push --no-follow-tags --recurse-submodules=no <origin's recorded push URL> HEAD:refs/heads/<task branch>` and `gh pr create --repo <origin's recorded GitHub repo> --head <task branch> ...`, run git and gh without `GIT_*`, `GH_REPO` or `GH_HOST`, and refuse when git's config or hooks changed since switch-on or a remote is configured under a URL; the hook's ask names the branch and the URL or repo. `--dry-run` only prints the command and needs no ask. The mandate (`.claude/devproc/UNATTENDED`) is valid while it names the task in `CURRENT`, that task is open, the checkout is on its branch (the task folder's name without the date; never `main`, `master` or a deploy-like name such as `develop`, `gh-pages`, `release`), and the repo and origin's one push URL are the recorded ones. The agent may not write, move or remove the mandate: **deny**.
- **Modes** (since 0.2.16): step-gated (the default), autonomous and unattended. Only the owner's click in a choice prompt with the header `Mode` sets one, at any time while the task is open: `/devproc:start` asks it, and `/devproc:mode` asks it later, both together with a `Mandate` question in the same prompt (since 0.2.19): for autonomous or unattended the hook writes the owner's Mandate answer to the mandate's Range first, then switches, so one click each is enough. The Mode question recommends the cleanest mode for the task and says in one line each whether autonomous and unattended are clean for it, and why (since 0.2.21; skill `/devproc:decision`). Since 0.2.22 it is asked once per task: every mode covers the whole task (the Mandate's Recommended set is all units to the close ask), and it comes again only after a pause for a real problem or on `/devproc:mode`. A typed Mandate answer counts only when it names a range (units 1-4, all units, the whole task) without asking or negating it; anything else switches nothing and the hook says so. The hook writes `.claude/devproc/AUTONOMOUS` or `UNATTENDED`, bound to the task in `CURRENT`, and sets `TASK.md`'s `Mode:` line. The agent may switch down only: `devproc pause "<reason>"` removes both switches, writes `PAUSED` (the previous mode, the reason, the time) and sets the Mode line to step-gated; the agent then asks the `Mode` question once, the previous mode first and marked Recommended, and only the owner's click restores it. The agent writing, moving or removing `AUTONOMOUS`, `UNATTENDED`, `PAUSED`, `PUSHPASS` or `POSTPASS`, or running `devproc on|off`: **deny**. Changing `CURRENT` while the task it names is open or parked: **deny** (since 0.2.19: a new task starts only after the old one is closed), also through quotes inside the name, `$PWD/`, `$(echo …)`, backticks, braces and globs. **Limit (D-05):** the checks on the switch, pass and `CURRENT` files are a backstop for the common spellings, not a wall. An agent running as your user can still write them another way: a folder copied or moved in, an archive unpacked into `.claude/devproc`, `find … -delete` or `-exec` over the folder, `git clean`, `git reset --hard` or `git checkout` of the folder, a script it wrote earlier, an edit of `TASK.md`'s Status line before `CURRENT`, or an edit of devproc's own installed scripts. The rule is the skills and your clicks; a push still goes through the leak scan, and the forge's own protections (item 24) are the hard limit.
- **Privacy:** it scans what a command records or sends before it runs, and a hit means **deny**:
  - `git commit`: staged lines, file names, the message (`-m`, `-F`, `--trailer`, here-documents and here-strings), the author (also one set with `GIT_AUTHOR_EMAIL=` or `-c user.email=`);
  - `git tag`, `git merge -m`, `git notes add`, `git commit-tree`, git aliases for them, also inside `if`, `{ }` or after `sudo`, `nice` and the like;
  - `gh` posts (release, PR, issue, gist, `gh api` fields) and GitHub or GitLab MCP write tools.

  A push scans messages, your own commits' authors, binaries and new branch and tag names too; notes only when the push names `refs/notes`. Text it cannot read (stdin from a pipe, also as `/dev/stdin`; a missing `-F` file; a folder that is not a repo) gets an **ask** that says the scan was not run.
- **Ask** on `gh release create|edit|upload|delete`, `gh issue create`, `gh gist create|edit`, `gh repo create|edit` and `gh api` writes (a method other than GET, fields without `-X GET`, a graphql `mutation`): they publish without a push.

The privacy checks refuse:
- session links and ids (and a `Claude-Session` commit trailer);
- tailnet names (`*.ts.net`), tailnet addresses (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) and Tailscale keys;
- Slack and Discord webhooks, bearer tokens and SSH public keys, on top of the credentials above;
- emails, real UUIDs, home paths;
- binary files other than common assets (images, fonts, `.jar`): they cannot be read. A file marked `-diff` in `.gitattributes` that is text is read and scanned (up to 20 MB);
- this machine's user and host name (unless common words, such as `ubuntu`);
- the names in the private-names list and in `<main .git folder>/privacy-local`.

Placeholders and well-known values pass:
- `example.com`, `*.invalid` and noreply addresses;
- `/home/user`, and `/home/<name>` with no path below it (often a web route);
- `tail0000.ts.net` and the address ranges themselves;
- UUIDs made of at most three different digits (`77777777-7777-4777-8777-777777777777`), RFC 4122 namespaces, the Bluetooth base UUID, and ids in Visual Studio and Xcode project files.

A hit names the check and the place, never the matched text; a private part of a file or tag name is shown as `[check]`. A commit author with a real email is a hit: the owner switches to a noreply address or allows it once (`privacyAllow`, paths `<author>` and `<committer>`). Other people's commits already on a remote are not checked for it.

Task folders are created by `/devproc:start` under `<dir>/.claude/devproc/tasks/<date>-<slug>/` (`TASK.md`, `DECISIONS.md`, `run/`). `TASK.md` has a `Status:` line (open, parked with a reason, or closed with date and SHA). `/devproc:start` refuses to replace an open task: you close it (`/devproc:close`), park it or cancel. `install.sh --upgrade` notes an open task, since its session must restart to load the new rules.

## Install, upgrade, remove

```bash
git clone https://github.com/AnapatAut/Claude-Procedure.git devproc && cd devproc
```

Run the commands below from that folder. Every command is a dry run unless `--apply` is given. Each user runs it as themselves.

```bash
./install.sh <dir>                    # show the plan
./install.sh --apply <dir>            # install
./install.sh --status <dir>           # state of each file, and a health check of the install (exit 0 ok, 1 not installed, 4 problems)
./install.sh --upgrade --apply <dir>  # move this directory to the clone's version; keeps evolved files
./install.sh --repair --apply <dir>   # restore a damaged, moved or copied install at the same version
./uninstall.sh --apply <dir>          # remove what devproc put there and the project did not change
```

- `<dir>` in a git repo must be the **top level of the main checkout**: Claude Code keeps local plugin settings there. A subdirectory or a linked worktree is refused, and the message names the right directory.
- After an install, upgrade or repair, the installer ends with what to tell open Claude Code sessions in `<dir>`: run `/reload-plugins` (it loads the guard, hooks, skills and agent); the rule files load at session start, `/clear` or compaction; read the skill `/devproc:usage`. The next session start in `<dir>` says once that the version changed (since 0.2.18).
- Each installed directory runs **its own read-only snapshot** of the plugin, `<dir>/.claude/devproc/dist/<version>/`, registered as a marketplace of its own (`devproc-<id>`). Editing or pulling the clone changes no installed directory, and directories can be on different versions.
- **A version's code never changes.** After any change under `plugin/`, raise `version` in `plugin/.claude-plugin/plugin.json` and `VERSION` in `plugin/scripts/guard.py` to the same value (`tests/selftest.py` fails when they differ), then run `install.sh --upgrade --apply <dir>` per directory. An upgrade from a changed source with the same version is refused.
- Moved or copied a project folder? `--status` reports it and `--repair` fixes it (or `--upgrade`, when the source is at a newer version: it fixes the same problems). The folder gets a marketplace named for its new place; the original is not touched. Until the repair, a session in a moved folder runs without devproc, and a session in a copy loads the original's snapshot.
- devproc 0.2.0 ran the plugin live from the clone in every directory (its docs wrongly said it ran a cached copy). `--upgrade` moves a 0.2.0 directory to its own snapshot.
- **Install only with `install.sh`.** Do not add this repo with `/plugin marketplace add`: that gives the hook and skills without the rules and config, and possibly at user scope, so in every project.
- Installed directories do not use the clone, so it can be moved or deleted. Run `--upgrade` and `--repair` from a clone at the version you want.

## Adapting it

- **Per project, after install:** the project owns `.claude/rules/devproc/*.md`, `.claude/devproc/config.json` and `.claude/devproc/MISTAKES.md`. Edit them as the project's procedure evolves. Upgrades never overwrite a changed file.
- **`config.json`** example:

  ```json
  {
    "commands": { "typecheck": "npx tsc --noEmit", "test": "npm test", "lint": "npm run lint", "build": "npm run build" },
    "leakPatterns": { "internal-host": "\\bbuild-[0-9]+\\.corp\\b" },
    "leakIgnorePaths": ["fixtures/*"],
    "privacyAllow": [{ "check": "email", "match": "^security@acme\\.io$", "paths": ["SECURITY.md"], "reason": "the project's public contact" }],
    "feedback": { "enabled": false, "file": ".claude/devproc/FEEDBACK.md" },
    "tracker": { "kind": "github-project", "idField": "ID", "refFormat": "item {id}", "commitSubject": "({ref})" }
  }
  ```

  - `commands`: what `/devproc:verify` runs. An empty string means not set yet: verify asks once what to run and saves it.
  - `leakPatterns`: an object of `name: Python regex`. Double each backslash in JSON. A name equal to a built-in one replaces it: `private-key`, `aws-access-key-id`, `aws-secret-key`, `github-token`, `slack-token`, `anthropic-key`, `openai-key`, `jwt`, `assigned-secret`, `url-credentials`, and the privacy checks `session-link`, `session-trailer`, `tailnet-name`, `tailnet-ip`, `tailnet-ipv6`, `tailscale-key`, `webhook-url`, `bearer-token`, `ssh-public-key`, `board-node-id`, `email`, `uuid`, `home-path`, `local-user`, `local-host`, `private-name`. To turn a built-in off, set it to `"(?!)"`. An invalid regex, or a list instead of an object, makes scans report "could NOT run".
  - `leakIgnorePaths`: a list of `fnmatch` globs on repo-relative paths; `*` also matches `/`. Anything other than a list of strings makes scans report "could NOT run".
  - `privacyAllow`: narrow exceptions to the leak and privacy checks, each one the owner's call. An entry has a `reason` and at least one of:
    - `check`: a check name, or `binary-file`;
    - `match`: a regex the matched text must fit;
    - `paths`: globs. Labels such as `<message>`, `<author>` and `<ref branch>` stand for text that is not a file.

    A hit is allowed when every key the entry gives fits. A bad entry makes scans report "could NOT run".
  - **Private names:** `~/.config/devproc/private-names` (or under `$XDG_CONFIG_HOME`), mode 600, one name per line; `#` starts a comment. A name matches in any case where no letter or digit touches it, so `_`, `-` and `.` count as edges. List what a scan cannot know: host and machine names, logins, client and private project names. The scan also reads `<main .git folder>/privacy-local` if a repo has one; other tools read that file too.
  - `tracker`: which tracker tasks link to and what an item id is (`kind` `github-project`, `github-issues`, `jira`, `linear` or `none`; `idField`, `idPattern`, `refFormat`, `commitSubject`, optional `readCommand` and `postCommand` as word lists). `/devproc:start` asks once when it is missing. docs/03-adopting.md, "Tracker setup", has the details and examples.
  - `feedback`: off by default. When `enabled` is true, Claude keeps a log about devproc itself in `file` (gaps, friction, what worked), adding an entry when the issue shows up. `/devproc:feedback` prints it as one block to paste to the maintainers. devproc never sends it.
- **Sharing the rules with a team:** see `docs/02-how-it-works.md`, "Files in a project". Never commit `.claude/devproc/` as a whole.
- **Changing the base (a fork):**
  - seed files are in `plugin/templates/`; an upgrade applies them only to directory copies still as seeded;
  - skills, agent and hook are in `plugin/skills/`, `plugin/agents/`, `plugin/scripts/guard.py`;
  - after a change, run the tests, raise `version` in `plugin/.claude-plugin/plugin.json` and `VERSION` in `plugin/scripts/guard.py` to the same value, then run `install.sh --upgrade --apply <dir>` in each directory.
- **Renaming:** the plugin name `devproc` is fixed in `lib/devproc_install.py`, `.claude-plugin/marketplace.json`, `plugin/.claude-plugin/plugin.json`, `tests/installer-e2e.sh`, the docs, and every `/devproc:` reference in the rules and skills. Change them all together. The folder names `.claude/devproc/` and `.claude/rules/devproc/` are separate and can stay.

## Safety

- Writes only inside `<dir>/.claude/`, the repo's local `.git/info/exclude` (never committed), and Claude Code's plugin registry through the `claude plugin` CLI. Claude Code also keeps a cache copy, which sessions do not load; after uninstall it marks that copy orphaned and deletes it 14 days later. Never edits `~/.claude/settings.json`. (Where Claude Code never ran, the `claude` CLI itself creates its config files on first use.) No sudo. devproc itself makes no network calls.
- **Never replaces a file it did not write**, or one changed since it wrote it. A file already identical to a template is recorded as the project's own and is never updated or removed. In `settings.local.json` and the exclude file it only adds and removes its own entries. A second install changes nothing.
- **Preflight, before writing anything:**
  - the guard smoke test (`tests/smoke.py`, a few cases, under a second) passes, and fails on a do-nothing mutant guard;
  - `claude plugin validate` passes for the plugin and the marketplace.
- **No rollback, as dpkg.** The first step of every install, upgrade, repair and uninstall writes the manifest, marked pending, with everything the run will do (the original bytes of `settings.local.json` included). A failed step, an interrupt or a kill (SIGKILL, power loss) stops the run part-way. Rerunning the same command finishes it; uninstall removes it from any state. `--status` reports a run that did not finish.
  - Every file write is atomic (temp file, fsync, rename, fsync of the folder): a kill or a power cut leaves a file's old bytes or its new ones, never a cut file.
  - The first Ctrl-C, SIGTERM or SIGHUP stops the run after the current step; a second stops it at once. A running `claude` call is never killed by an interrupt: it finishes by itself. Under `nohup`, SIGHUP is ignored and the run goes on.
  - Once the work is done and checked, the last steps only tidy up (old snapshots, old records). A failure or an interrupt there keeps the work and lists the tidying steps not done.
- **One run at a time** per directory: `--apply` locks the directory; a second run is refused. Runs in different directories queue (up to 300 s) on Claude Code's plugin registry, which they share. Each `claude` CLI call times out after 300 s (set `DEVPROC_CLI_TIMEOUT` to change it); a call that hangs is killed with what it started.
- **Exit codes:** 0 done; 1 refused, nothing changed; 2 usage; 3 stopped part-way (rerun the same command to finish, or uninstall); 4 `--status` found problems.
- **Refused before writing anything:** a symlink at a devproc folder or file (writes would follow it out of the directory; uninstall and status refuse it too when a manifest is found through it, since that is another directory's install), a tracked `settings.local.json`, a worktree whose main checkout git cannot name (bare or `--separate-git-dir` repository), and any git error other than "not a git repository" (for example a repo owned by another user).
- **Uninstall works from any state with a manifest**, an install that did not finish included. On a failure it stops, says how many steps were done, and a rerun finishes it. While an uninstall is unfinished, install refuses.
- **Uninstall removes only:**
  - seeded files unchanged since install;
  - this directory's marketplace (which also removes its plugin records) and its plugin snapshots. In a copy never repaired, the original's marketplace stays and only the copy's own records are removed;
  - the exclude lines for paths left empty, in this directory's own exclude file, and the `settings.local.json` line when that file existed before install (it goes back to how it was);
  - its own entries in `settings.local.json`: a file that existed before goes back to its exact bytes if the project did not change it; a file devproc created is removed if it is now empty;
  - directories devproc created and left empty.

  It lists every file it keeps, and keeps the exclude lines for kept task data so evidence is not committed by accident.
- The hook script is stdlib Python. It reads the event on stdin and git state. It answers "allow" only for the one push or tracker post the owner clicked (`PUSHPASS`, `POSTPASS`, above); never otherwise. The only files it changes: it deletes a stale `UNATTENDED`, `AUTONOMOUS`, `PAUSED`, `PUSHPASS` or `POSTPASS` file (its task closed, parked or no longer current; a pass after 10 minutes), and a pass when it lets that push or post through. On an internal error it asks (if the command looks like a push or DB command) or stays silent.
- Keep the devproc folder writable only by you: installs and upgrades copy the plugin from it.

## Limits

- Hooks and rules are best-effort, as the Claude Code docs say.
- **Pushes it cannot see:** a push from inside a script file, a `gh` command that pushes, or a shell alias or function that wraps `git push`. Git aliases (`git p` = push) are seen.
- **Leak scan range:** it covers commits not on the target remote's tracking refs. A remote with no tracking refs, or a URL target, means the whole history is scanned.
  - A secret on another local branch also blocks the push. This is on purpose.
  - Above 20 MB of diff the scan does not run, and the hook asks.
- **DB guard:** it is a backstop; only a read-only database role truly protects a database. It reads `-c`, `-f`, `<` and heredocs, and does not see SQL built at run time. An MCP tool counts as a database tool by its server or tool name (`db`, `sql`, `postgres`, `supabase`, …).
- **False asks:** a commit message or quoted text that mentions "git push" triggers an ask that says the scan was not run. This is on purpose.
- **Privacy scan:** it sees what passes through the hook (Bash `git commit`, `git tag`, `git push`, `gh`, GitHub/GitLab MCP tools) and the CLI scans.
  - It does not see text posted by other tools (a tracker, chat, a browser form), a commit made by a script file, or a message built at run time (`-m "$(printf …)"`, a variable filled by another command, a file written by `printf … > f` in the same command, which is read from disk as it was before): check such text with `guard.py --scan-text FILE`. A push scans it later. A here-document kept in a variable (`MSG=$(cat <<EOF …)`) is scanned.
  - It knows a private name only if the name is listed, or is this machine's user or host name.
  - An email or UUID a project has to publish needs a `privacyAllow` entry.
  - `--scan-history` checks every commit; `--scan-unpushed` checks only what a push would send.
- **Permission modes:** an "ask" still prompts in every interactive mode, `bypassPermissions` included (tested with Claude Code 2.1.336). In `dontAsk` mode and headless `claude -p` there is no one to ask, so an "ask" becomes a refusal. A "deny" blocks in every mode. A command you type yourself with `!` is not checked: hooks do not fire on it.
- **Unattended mode never pushes without the owner's go.** The agent runs as the same user with a full shell, so nothing local can stop it from steering git another way (three review rounds kept finding config, shell and hook tricks): the owner's go on the push and the pull request is the limit. A no-ask push needs a limit the agent cannot change, on the forge (a token for one repo, branch rules on main); that is a later item. The guard's refusal of the agent's writes to the switch files is a tripwire: a script file, an alias, a run-time-built name or a glob (`rm UNATT*`) is not seen. There is no expiry: the mandate ends when the owner picks another mode (`/devproc:mode`), when the agent runs `devproc pause`, or when the task is closed or parked or `CURRENT` names another task; then the next hook call deletes it, so setting the task back to open does not bring it back. A checkout on another branch only pauses `ship`, `push` and `pr`; the commit gate still applies there. A change made outside Claude Code and undone before the next tool call is not seen. Claude Code's own permission mode still decides about tool calls: devproc does not set, check or advise it (the rule against `bypassPermissions` stays), and it is a session setting that stays after the task. The commit gate trusts `checks.tsv` and `tree.txt` as the verify run wrote them; an agent that writes false ones by hand is not stopped. It sees `git commit`, `git merge` and `git commit-tree`; `cherry-pick`, `revert`, `am`, `rebase`, `pull` and `update-ref` make commits it does not see; a commit with `GIT_DIR` or `--git-dir` asks instead (the scan cannot run); a `-c filter.<x>.clean=...` override can change what is recorded; in a project that tracks `.claude/devproc/config.json`, a commit in a linked worktree is not gated. `git commit --amend` right after a commit needs a fresh verify (HEAD is part of the hash), and `git merge --ff-only` or `--no-commit` is denied too. With `core.ignoreStat=true`, git flags every added file assume-unchanged, so every unattended commit is denied. A submodule left dirty (untracked build output, even where `submodule.<name>.ignore` hides it) denies a plain `git commit` as unstaged; `-a` gets through, and a build that dirties it during verify needs a second verify. An abbreviated long option that takes a value (`--mess x`) is read as a path: denied, so spell options in full. Without `ship --merge`, the owner still reviews the pull request and merges. With it, the Range check is a guard against a slip, not a control (the agent can edit `TASK.md`): the owner's one ask, which names the merge and the release, is the control.
- **A PermissionRequest hook can answer the guard's asks.** In an interactive session (tested with Claude Code 2.1.337), a PermissionRequest hook's "allow" also answers the prompt of a guard "ask", push included; in headless `claude -p` it does not. devproc registers none. Such a hook in user, project or managed settings, or in an enabled plugin, is outside devproc's reach: `install.sh --status` prints a WARNING line for each one, and the SessionStart hook has the agent tell the owner at the start of a session. Hooks in agent or skill frontmatter and plugins loaded with `--plugin-dir` are not scanned. Fewer permission prompts in autonomous and unattended mode (item 25) were tried in 0.2.16 and left out: two review rounds found calls an allow decided from the command line let through.
- **Hook failure blocks:** the hook has `"onFailure": "block"`. By the Claude Code docs (2.1.295 or later), a guard that times out (150 s), cannot start or prints bad JSON then blocks the command instead of letting it run. Tested: `claude plugin validate` accepts the field and rejects other values; a missing guard script makes `python3` exit 2, which Claude Code treats as a block even without the field. Not tested: a live timeout, and Claude Code before 2.1.336 (an older version may refuse the field). If `python3` is missing or broken, every Bash, MCP, Write and Edit call is blocked until it is fixed. A bug inside the guard asks on the commands it guards (git, gh, push, DB) and lets others run. A session still running on a snapshot that an uninstall or a second upgrade removed cannot start the guard either, so every Bash, MCP, Write and Edit call in it is blocked until `/reload-plugins` or a new session.

## Tests

```bash
python3 -I tests/selftest.py plugin/scripts/guard.py   # guard: 612 cases, exit 0 (SELFTEST_FAIL_FAST=1 stops at the first red case)
python3 -I tests/selftest.py tests/mutant_noop.py      # must exit 1
python3 -I tests/tracker-test.py plugin/scripts/tracker.py  # tracker link: ids, refs, commands, Ticket line, commit subjects
python3 -I tests/unattended-test.py                    # modes: the Mode, Mandate, Push, commit+push and Post answer hook, pause, status, push, pr and ship (with --merge and --release): 153 cases (--mutants: 125 planted defects, each must turn it red)
python3 -I tests/tracker-mutants.py                    # 43 planted defects in tracker.py, each must turn its test red
python3 -I tests/usage-test.py                         # the usage guide (skill usage) against the plugin's skills, devproc subcommands and prompt labels, a "what it does" text and example per command, the feedback section, the Mode question's reading, the Mode question once per task and ship's end, plus 54 planted changes it must report
python3 -I tests/smoke.py plugin/scripts/guard.py      # the installer's few cases, under a second (exit 1 on tests/mutant_noop.py)
python3 -I tests/guard-mutants.py --changed            # the planted defects on guard lines changed since the last tag, and new ones (all of them when the self-test, tracker.py, bin/ or plugin.json changed); seconds to minutes
python3 -I tests/guard-mutants.py                      # all 304 planted defects in the privacy, gh, task, tracker-post, modes, ship end, push-pass, post-pass, commit+push, CURRENT, PermissionRequest-warning, session-start version note and commit-gate checks, each must turn the self-test red; one per CPU (-j N), fail-fast, after a control run of the unchanged guard (about 17 min on 8 CPUs; before a release)
python3 -I tests/e2e-parallel.py                       # the e2e below as 53 independent units, one per CPU, real CLI (about 3 min on 8 CPUs)
tests/installer-e2e.sh                                 # the same checks in one serial run: sandbox CLAUDE_CONFIG_DIR + throwaway dirs (about 18 min; before a release; needs the v0.2.0 tag, or OLD_SRC)
tests/installer-killsweep.sh                           # SIGKILL before every step of install, upgrade, uninstall: 190 checks
python3 -I tests/installer-mutants.py --changed        # mutants on installer lines changed since the last tag, each runs only the e2e units of its check
python3 -I tests/installer-mutants.py                  # all 118 mutants, one per CPU (about 12 min on 8 CPUs; before a release)
```
