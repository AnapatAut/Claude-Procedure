#!/usr/bin/env python3
"""Check the usage guide (plugin/skills/usage/SKILL.md) against the plugin it ships in (item 32).

usage: usage-test.py [PLUGIN_DIR]     (default: ../plugin next to this file)

Facts are read from the plugin itself, never typed here: the skill folders and their frontmatter
(argument-hint, disable-model-invocation), the `devproc` subcommands in unattended.py's main(),
and the Mode, Mandate and Push words in unattended.py. The guide must have a table row per skill naming
`/devproc:<name>`, "owner only" exactly for the owner-only skills, and the skill's argument-hint (or
"none"); every `devproc <subcommand>`; every Mode label, the Mandate header, the Push header and label.
Then it plants defects in a copy of the guide text (a row removed, an owner mark swapped, a hint
changed, a subcommand or label dropped) and each must be reported. It also checks that the Mode question's
reading (item 38: recommend the cleanest mode for the task, say whether autonomous and unattended are clean)
is in skill decision and that start, mode, the 10-modes rule and the guide point to it, with a planted defect
for each required text and for each old "always recommend" text put back. Exit 0 = all checks and every
planted defect caught; 1 = a mismatch or a planted defect not caught; 2 = usage.
"""
import os
import re
import sys


def frontmatter(path):
    text = open(path, encoding="utf-8").read()
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip().strip('"')
    return out


def facts(plugin):
    sdir = os.path.join(plugin, "skills")
    skills = {}
    for name in sorted(os.listdir(sdir)):
        p = os.path.join(sdir, name, "SKILL.md")
        if os.path.isfile(p):
            fm = frontmatter(p)
            skills[name] = {"owner": fm.get("disable-model-invocation") == "true", "hint": fm.get("argument-hint", "")}
    src = open(os.path.join(plugin, "scripts", "unattended.py"), encoding="utf-8").read()
    m = re.search(r'argv\[0\] not in \(([^)]*)\)', src)
    subs = re.findall(r'"([a-z]+)"', m.group(1)) if m else []
    labels = re.search(r'LABELS = \{"([^"]+)": "step-gated", "([^"]+)": "autonomous", LABEL', src)
    label = re.search(r'^LABEL = "([^"]+)"', src, re.M)
    words = [re.search(r'^%s = "([^"]+)"' % k, src, re.M)
             for k in ("HEADER", "MANDATE_HEADER", "POST_HEADER", "POST_LABEL", "PUSH_HEADER", "PUSH_LABEL")]
    prompts = ([labels.group(1), labels.group(2)] if labels else []) + ([label.group(1)] if label else [])
    prompts += [w.group(1) for w in words if w]
    return skills, subs, prompts, (labels and label and all(words) and m) is not None


def check(guide, skills, subs, prompts):
    problems = []
    rows = {}
    for line in guide.splitlines():
        m = re.match(r"\|\s*`/devproc:([a-z-]+)`\s*\|(.*)$", line)
        if m:
            rows[m.group(1)] = m.group(2)
    for name, f in skills.items():
        row = rows.get(name)
        if row is None:
            problems.append("no table row for /devproc:%s" % name)
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", row)]
        who, args, example, what = (cells + ["", "", "", ""])[:4]
        if not example.startswith("`/devproc:%s" % name):
            problems.append("/devproc:%s: the example %r does not start with the command" % (name, example))
        if len(what) < 8:
            problems.append("/devproc:%s: no \"what it does\" text: %r" % (name, what))
        if f["owner"] != (who == "owner only"):
            problems.append("/devproc:%s: who is %r, the skill is %s" % (
                name, who, "owner-only" if f["owner"] else "model-invocable"))
        hint = f["hint"].replace("|", "\\|")
        if hint and "`%s`" % hint not in args:
            problems.append("/devproc:%s: arguments %r do not show the argument-hint `%s`" % (name, args, hint))
        if not hint and not args.startswith("none"):
            problems.append("/devproc:%s: no argument-hint, the arguments cell should say none: %r" % (name, args))
    for name in sorted(set(rows) - set(skills)):
        problems.append("table row for /devproc:%s, which is not a skill of this plugin" % name)
    for s in subs:
        if not re.search(r"`devproc %s\b" % re.escape(s), guide):
            problems.append("devproc subcommand %r not in the guide" % s)
    for p in prompts:
        if "`%s`" % p not in guide:
            problems.append("prompt word `%s` not in the guide" % p)
    for must, why in (("## Feedback", "the feedback section"), ('`"feedback": {"enabled": true}`', "how to turn feedback on"),
                      ("Nothing is sent anywhere", "that the feedback log is never sent")):
        if must not in guide:
            problems.append("guide lacks %s (%s)" % (why, must))
    return problems


# item 38: the Mode question recommends the cleanest mode for the task and says whether autonomous and unattended
# are clean for it. The reading lives in one place (skill decision); start, mode, the rule and the guide point to it.
MODE_FILES = {"decision": "skills/decision/SKILL.md", "start": "skills/start/SKILL.md", "mode": "skills/mode/SKILL.md",
              "rule": "templates/rules/10-modes.md", "guide": "skills/usage/SKILL.md",
              "verify": "skills/verify/SKILL.md", "rule30": "templates/rules/30-work.md", "close": "skills/close/SKILL.md",
              "mistake": "skills/mistake/SKILL.md", "ledger": "scripts/mistakes.py", "stopnote": "scripts/unattended.py",
              "refusal": "scripts/guard.py", "baseline": "skills/baseline/SKILL.md"}
# review round 1 of item 56: the Stop hook's text is checked in its STOP_NOTE block only, not anywhere in the file
STOP_NOTE_RX = re.compile(r"^STOP_NOTE = \(.*?\)$", re.M | re.S)
# item 58: the guard's unattended commit refusal, checked in its UNATTENDED_COMMIT block only
REFUSAL_RX = re.compile(r"^UNATTENDED_COMMIT = \(.*?\)$", re.M | re.S)
# A key "decision/<anchor>" means the one line of skill decision that holds <anchor>: each safety condition must
# sit in its own bullet, so moving it to another bullet or gutting the bullet is caught.
AUTO = "decision/Autonomous is clean when"
UNATT = "decision/Unattended is clean only when"
MODE_MUST = [
    ("decision", "The **Mode question**", "the Mode question's section"),
    ("decision", "When unsure, lean down", "lean down when unsure"),
    ("decision", "Mandate question's Recommended set follows the same reading", "the Mandate follows the reading"),
    ("decision", "when step-gated is recommended, the narrowest range autonomous runs clean", "the Mandate when step-gated"),
    ("decision", "After `devproc pause`, the Mode question is the resume question", "the pause case"),
    (AUTO, "each has a check that can fail", "autonomous needs a check that can fail"),
    (AUTO, "nothing in the range touches a hard stop (a shared or production database, deploy, a tracker item to Done)",
     "autonomous has no hard stop in range"),
    (AUTO, "A Heavy profile or a kind of change this project has not done before blocks it", "what blocks autonomous"),
    (UNATT, "all of autonomous's conditions hold", "unattended includes autonomous's conditions"),
    (UNATT, "Light or Standard profile", "unattended only on Light or Standard"),
    (UNATT, "no open ruling the owner should make", "an owner's ruling blocks unattended"),
    (UNATT, "the change touches no security code", "security code blocks unattended"),
    (UNATT, "no rule or skill that decides gates, modes or stops", "a change to gate, mode or stop rules blocks unattended"),
    (UNATT, "adds no behaviour a user would see that is not ruled on", "unruled user-visible behaviour blocks unattended"),
    (UNATT, "Every ruling it auto-takes is listed in the pull request", "auto-taken rulings listed"),
    ("start", "as the Mode question in skill `/devproc:decision` reads it", "start uses the reading"),
    ("mode", "as the Mode question in skill `/devproc:decision` says", "mode uses the reading"),
    ("rule", "recommends the cleanest mode for the task", "the rule names the reading"),
    ("rule", "After a pause the previous mode comes first", "the rule keeps the pause case"),
    ("guide", "(skill `/devproc:decision`, Mode question)", "the guide points to the reading"),
    # items 39 + 41: the Mode question once per task, the whole task by default, the end in the one ship ask
    ("decision", "every mode covers the whole task", "decision: the Mandate is the whole task"),
    ("decision", "The Mode question is asked once per task", "decision: Mode asked once"),
    ("start", "the Recommended set is the whole task", "start: the Mandate is the whole task"),
    ("start", "This is the task's one Mode question", "start: Mode asked once"),
    ("start", "a typed answer that does not name a range switches nothing", "start: a typed non-range switches nothing"),
    ("start", "with `--merge [--release <version> --notes <file>]` when the Range names merge and release",
     "start: the end in ship"),
    ("mode", "a typed answer that does not name a range switches nothing", "mode: a typed non-range switches nothing"),
    ("rule", "The Mode question is asked once per task", "the rule: Mode asked once"),
    ("rule", "a merge or release the task ends with is in the run (`devproc ship --merge`), not a pause",
     "the rule: a merge is no pause"),
    ("rule", "A Mandate answer counts only when it is an offered set", "the rule: the Mandate answer check"),
    ("rule", "fast-forwards main (or `--base`) on origin to the shipped commit (a plain push, no force",
     "the rule: ship --merge, no force"),
    ("guide", "[--merge] [--release V --notes N]", "the guide names ship's end options"),
    ("guide", "The Mode question is asked once per task", "the guide: Mode asked once"),
    # item 43: times from the clock, never typed
    ("decision", "the hook writes its line itself for every answered choice prompt", "decision: the hook writes gates"),
    ("decision", "a note) goes in with `devproc gate", "decision: devproc gate for a gate with no click"),
    ("decision", "never type a time", "decision: never type a time"),
    ("decision", "the date-time `date -Iseconds` prints in the same step", "decision: Expected dates from the clock"),
    ("verify", "--check-decisions <task's DECISIONS.md>", "verify runs the decision-time check"),
    ("verify", "recorded as the check `decision-times`", "verify records decision-times"),
    ("verify", "must not be timed before the hook's line for that click", "verify: a ruling timed before its click (A-040)"),
    ("rule30", "Times are never typed", "rule 30: times never typed"),
    ("guide", '`devproc gate "<text>"`', "the guide names devproc gate"),
    # item 44: a Mode click alone means the whole task (D-01 keeps a Range, D-02 never merge or release); a short
    # Mode question with the details in the options' descriptions
    ("start", "ask the Mode question alone when the whole task is the range", "start: the Mode question alone"),
    ("start", "the hook's default never names them", "start: merge and release need the Mandate"),
    ("start", "`Recommended: <mode>, because <one reason>`", "start: the short Mode question"),
    ("start", "go in the options' descriptions", "start: the details in the options"),
    ("decision", "A Mode click alone on an empty Range means the whole task", "decision: a Mode click alone"),
    ("decision", "and keeps a Range already there", "decision: a Range already there is kept"),
    ("decision", "`Recommended: <mode>, because <one reason>`", "decision: the short Mode question"),
    ("mode", "A Mode click alone keeps a Range already in `TASK.md`", "mode: a Range already there is kept"),
    ("rule", "a Mode click alone on an empty Range means the whole task", "the rule: a Mode click alone"),
    ("guide", "a Mode click alone keeps a Range already there", "the guide: a Mode click alone"),
    # item 26: files changed with the host's edit tools, read commands plain
    ("rule30", "Change the project's files with the host's edit tools", "rule 30: edit tools"),
    ("rule30", "the presentation then shows its full diff", "rule 30: a bulk change shows its diff"),
    ("rule30", "Keep shell read commands plain", "rule 30: plain read commands"),
    # item 40: a turn ends with its choice prompts; the Stop hook notes a turn that ends without one (the wait prompt
    # for an outside action, item 40's too, is gone since item 62)
    ("rule", "The turn ends with the choice prompts for those decisions", "the rule: a turn ends with its prompts"),
    ("rule", "A Stop hook notes, once per turn", "the rule names the Stop hook"),
    # item 56 (D-00, D-01): a step the agent can run is an approval; after ship without merge, "Approve merge"
    ("decision", "is asked as an **approval** that names what will run", "decision: a step the agent runs is an approval"),
    ("decision", "never as a wait for the owner to do it", "decision: never a wait for an agent's step"),
    ("decision", '"Approve merge (Recommended)" / "I review first"', "decision: the approve-merge prompt"),
    ("decision", "never `git merge`", "decision: a fast-forward, never git merge"),
    ("rule", 'Without `--merge`, ask "Approve merge (Recommended)" / "I review first"', "the rule: approve merge after ship"),
    ("rule", "is asked as an approval that names it", "the rule: a step the agent runs is an approval"),
    ("guide", 'Without `--merge`, ask "Approve merge (Recommended)" / "I review first"', "the guide: approve merge after ship"),
    ("stopnote", "for a step you run on the owner's go", "the Stop hook: an approval for the agent's step"),
    # review round 1: never auto-taken, the one exception, the fast-forward's safety; D-02: expected approval
    ("decision", "always asked, never auto-taken in an unattended run", "decision: approve merge never auto-taken"),
    ("decision", "the \"Approve merge\" question after `devproc ship`", "decision: the unattended list names approve merge"),
    ("decision", "never a `+` before the branch, never `--force` or `--update-head-ok`", "decision: the fast-forward's safety"),
    ("decision", "when it exits non-zero (rejected: main moved; refused: main is checked out), stop and tell the owner",
     "decision: stop on a non-zero exit"),
    ("rule", "always, never auto-taken: on approve, the one exception to the branch and main rules above",
     "the rule: approve merge, the one exception"),
    ("rule", "never `git merge`, a `+`, `--force` or `--update-head-ok`; on a non-zero exit stop",
     "the rule: the fast-forward's safety"),
    ("rule", "the GitHub release asks once more after it", "the rule: the release asks again"),
    ("decision", "`EXPECTED APPROVAL: <what runs>, <where>, <why>`", "decision: expected approval"),
    ("rule", "say it first in one line: `EXPECTED APPROVAL: <what runs>, <where>, <why>`", "the rule: expected approval"),
    ("guide", "say it first: `EXPECTED APPROVAL: <what runs>, <where>, <why>`", "the guide: expected approval"),
    ("guide", "never auto-taken (skill `/devproc:decision`)", "the guide: approve merge never auto-taken"),
    # item 50: a command the owner types in the session is plain text, not a choice prompt
    ("decision", "A **command the owner types in this session**", "decision: an owner-typed command"),
    ("decision", "End the turn with the steps in plain text, each command in backticks, said once", "decision: plain text, once"),
    ("rule", "A command the owner types in this session", "the rule: an owner-typed command"),
    ("rule", "unless its last text names a slash command in backticks", "the rule: the Stop hook's exception"),
    ("rule", "that is not a devproc skill the agent runs", "the rule: agent skills do not count"),
    ("decision", "a devproc skill the agent runs itself (verify, decision, present, baseline, mistake, usage, start) does not count", "decision: agent skills do not count"),
    ("guide", "in plain text at the end of the turn, in backticks, said once, never as a choice prompt", "the guide: an owner-only command"),
    # 0.2.40 (D-01, D-02 of task 2026-12-17-short-prompts): a shell command the owner types here, `! <command>`
    ("decision", "or a shell command the owner runs here as `! <command>`) is no choice prompt, also no \"done?\" wait prompt",
     "decision: a `!` command is owner-typed, no wait prompt"),
    ("rule", "or a shell command as `! <command>`) is no prompt, not even a wait prompt", "the rule: a `!` command, no wait prompt"),
    ("rule", "or a `! <command>` in backticks", "the rule: the Stop hook's `!` exception"),
    ("stopnote", "`! <command>`) is no choice prompt: name it in plain text", "the Stop hook: a `!` command is typed here"),
    # 0.2.40 (item 61): a question fits one phone screen; item titles in the chat text (items 61, 25)
    ("rule", "The whole question fits one phone screen", "the rule: one phone screen"),
    ("decision", "The whole question text fits one phone screen", "decision: one phone screen"),
    ("decision", "the question names the item by id (its title and status from `tracker.py read` go in the chat text",
     "decision: the Post question names items by id"),
    ("close", "and its id in the question's text", "close: ids in the question, titles in the chat text"),
    ("guide", "Claude Code's built-in `/fewer-permission-prompts`", "the guide: fewer permission prompts"),
    ("guide", "Keep the rules in `.claude/settings.local.json`", "the guide: rules in the local settings"),
    ("guide", "Never allow an interpreter or a shell", "the guide: never an interpreter"),
    # 0.2.40 (D-03): one plain command per shell call; a longer probe as a scratch script
    ("rule30", "One plain command per shell call: a probe of several steps", "rule 30: one plain command per call"),
    ("rule30", "goes in a scratch script run with one command", "rule 30: a probe as a scratch script"),
    # item 62 (0.2.41, F-62): an action only the owner can do outside the session: no wait prompt, a YOUR STEPS line
    ("decision", "An **action only the owner can do outside the session**", "decision: an owner-only action"),
    ("decision", "is no choice prompt, never a \"done?\" wait prompt (since 0.2.41, item 62",
     "decision: no wait prompt for an owner-only action"),
    ("decision", "End the turn with a line `YOUR STEPS:` and the steps under it, numbered, in plain text in that same message",
     "decision: the YOUR STEPS line"),
    ("decision", "it stays quiet when the last text has a line starting `YOUR STEPS:`", "decision: the Stop hook's YOUR STEPS"),
    ("rule", "gets no prompt, never a \"done?\" wait prompt, which covers the steps on a phone", "the rule: no wait prompt"),
    ("rule", "end the turn with a line `YOUR STEPS:` and the steps under it, numbered", "the rule: the YOUR STEPS line"),
    ("rule", "or a line starting `YOUR STEPS:`", "the rule: the Stop hook's YOUR STEPS exception"),
    ("stopnote", "never a \\\"done?\\\" wait: end the turn with a line", "the Stop hook: no wait prompt"),
    ("stopnote", "`YOUR STEPS:` and the steps under it in plain text, numbered", "the Stop hook: the YOUR STEPS line"),
    # item 67 (0.2.44, F-66): the same steps still waiting: one STILL WAITING line, not the block again
    ("rule", "Repeat the steps only when they changed", "the rule: steps said once"),
    ("rule", "one line `STILL WAITING: <what>, your steps from <time>, unchanged`", "the rule: the STILL WAITING line"),
    ("rule", "or a line starting `STILL WAITING:`", "the rule: the Stop hook's STILL WAITING exception"),
    ("decision", "Repeat the steps only when they changed", "decision: steps said once"),
    ("decision", "one line `STILL WAITING: <what>, your steps from <time>, unchanged`", "decision: the STILL WAITING line"),
    ("decision", "or a line starting `STILL WAITING:`", "decision: the Stop hook's STILL WAITING"),
    ("stopnote", "do not repeat them: end with one line `STILL WAITING:", "the Stop hook: the STILL WAITING line"),
    # item 69 (0.2.46): the STILL WAITING line on any later turn, the owner's too; never a plain pointer sentence
    ("rule", "any later turn while the same steps still wait (the owner's, or one a background task started)",
     "the rule: STILL WAITING on any later turn"),
    ("rule", "never with a plain sentence that points back (since 0.2.46)", "the rule: no plain pointer sentence"),
    ("decision", "any later turn while the same steps still wait (the owner's, such as a question in between",
     "decision: STILL WAITING on any later turn"),
    ("decision", "never with a plain sentence that points back (since 0.2.46, item 69)",
     "decision: no plain pointer sentence"),
    ("stopnote", "later turn, the owner's or one a background task started; never a plain sentence that points back",
     "the Stop hook: STILL WAITING on any later turn"),
    # item 68 (0.2.45, D-01): the owner's per-project switch for the end-with-a-prompt rule
    ("rule", "with `\"endWithPrompt\": false` in `.claude/devproc/config.json`", "the rule: the endWithPrompt switch"),
    ("rule", "Rulings, gates and the Mode, Mandate, Push, Post and close clicks are still choice prompts",
     "the rule: rulings and clicks stay prompts when off"),
    ("rule", "Change the key only on the owner's word", "the rule: the key changed only on the owner's word"),
    ("decision", "With `\"endWithPrompt\": false` in `config.json`", "decision: the endWithPrompt switch"),
    ("guide", "**Setting `endWithPrompt`**", "the guide: the endWithPrompt setting"),
    ("guide", "The agent changes it only on the owner's word", "the guide: changed only on the owner's word"),
    # item 63 (0.2.41, F-61): the exact .meta format; line 2 is the task's start commit
    ("baseline", "the full commit id as `git rev-parse HEAD` prints it, bare", "baseline: line 2 the bare commit id"),
    ("baseline", "The close click reads line 2 of the task's first `.meta` as the task's start commit",
     "baseline: the close click reads line 2"),
    # item 64 (0.2.42, F-63): probe claudes and temp work stay as evidence, the close cleans them up (D-01: moved)
    ("rule30", "give each probe claude a known id (`--session-id <new uuid>`)", "rule 30: a probe's known id"),
    ("rule30", "write one line per probe in the task's `run/probes.txt` when it starts", "rule 30: run/probes.txt"),
    ("rule30", "Leftovers stay while the task runs, as evidence", "rule 30: leftovers kept while the task runs"),
    ("close", "11. Leftovers (since 0.2.42, item 64)", "close: the leftovers step"),
    ("close", "header `Clean up`, options `Clean up (Recommended)` and `Keep`", "close: the Clean up question"),
    ("close", "into the task's `run/probes/` (the task folder stays on this machine), then delete the original",
     "close: copy into run/probes/, then delete"),
    # item 72 (0.2.49): scratch leftovers alone are cleaned up on the close click; Clean up asks for probe conversations
    ("close", "List the leftovers now (step 11), before the close question", "close: leftovers listed before the click"),
    ("close", "the close click covers their clean-up (since 0.2.49, item 72)", "close: the close click covers scratch"),
    ("close", "ends with `+ deletes N scratch leftovers`, N the count of entries in `leftovers.txt`",
     "close: the close options say so, with the count"),
    ("close", "Only once the hook's note says the click closed the task, and after the posts, delete exactly the "
              "entries of that `leftovers.txt`", "close: delete only after the close, only the listed entries"),
    ("close", "a click the hook refused or a close that did not finish deletes nothing",
     "close: a refused or unfinished close deletes nothing"),
    ("close", "\"Post (devproc)\" keeps them until the close click: list them again before the later `Close` question",
     "close: Post keeps them, listed again before Close"),
    ("close", "\"Not yet\" deletes nothing", "close: Not yet deletes nothing"),
    ("close", "A path not in that `leftovers.txt` is not covered by the click", "close: a later path needs its own ask"),
    ("close", "On Clean up, for exactly the entries of the `leftovers.txt` shown with that question",
     "close: Clean up deletes only the listed entries"),
    ("close", "When a probe conversation is on the list, instead, after the close click and the posts (a refused or "
              "unfinished close asks nothing), show the list again and ask one question",
     "close: Clean up only for probe conversations, the list shown again"),
    ("rule30", "the close click is that word for scratch leftovers alone", "rule 30: the close click for scratch"),
    ("close", "it is not running (no `~/.claude/sessions/*.json` names the id", "close: not running"),
    ("close", "Nothing else: not a project folder or its `memory/` folder, nothing of another session",
     "close: nothing else deleted"),
    # item 73 (0.2.50): the guard's ship, push and pr asks carry the EXPECTED APPROVAL line, since a phone shows them
    ("rule", "the guard's asks that say what `devproc ship`, `push` and `pr` will do start with such a line themselves "
             "(since 0.2.50); still write yours", "rule: the guard's asks carry the line"),
    ("decision", "the guard's asks that say what `devproc ship`, `push` and `pr` will do start with an "
                 "`EXPECTED APPROVAL:` line of their own", "decision: the guard's asks carry the line"),
    ("guide", "The guard's asks that say what `devproc ship`, `push` and `pr` will do start with such a line too",
     "guide: the guard's asks carry the line"),
    # item 65 (0.2.42, D-02): the Mandate labels name only what differs
    ("decision", "The Mandate labels name only what differs from that default", "decision: short Mandate labels"),
    ("decision", "`Merge + release`, `Merge, no release` and `PR only, I review`", "decision: the branch ends"),
    ("decision", "on main (autonomous) `Release` or `No release`", "decision: the main ends"),
    ("decision", "a release needs the merge: the tag goes on main", "decision: no release without merge"),
    ("start", "on a task branch, `Merge + release`, `Merge, no release`, `PR only, I review`", "start: short Mandate labels"),
    ("mode", "on a task branch, `Merge + release`, `Merge, no release`, `PR only, I review`", "mode: short Mandate labels"),
    ("guide", "on a task branch `Merge + release`, `Merge, no release`, `PR only, I review`", "the guide: short Mandate labels"),
    ("rule", "its labels name only what differs from that default", "the rule: short Mandate labels"),
    # item 49: a release in one Push click; the close's post and "mark closed" in one question
    ("decision", "add `tag=v<X>` to the line, and `notes=run/<file>` after it", "decision: the release click"),
    ("decision", "`gh release create v<X> --verify-tag --notes-file <file>`", "decision: the release command"),
    # items 36 + 42 (0.2.39): one close click for all items closes the task (the hook writes it) and sets Done
    ("decision", "`Post, close, Done (devproc)` (Recommended when shipped)", "decision: post, close, Done"),
    ("decision", "it writes the CLOSED record and the Status line itself (never the agent)", "decision: the hook closes"),
    ("close", "Ask one **Post question** for all items", "close: one question"),
    ("close", "`Post, close, Done (devproc)` (Recommended when shipped)", "close: post, close, Done"),
    ("close", "The hook closes the task at the click", "close: the hook closes"),
    ("close", "Never set the Status line yourself", "close: never the Status line"),
    ("close", "only the owner's \"Post, close, Done (devproc)\" click does, and only for a shipped task",
     "close: Done only by the click"),
    ("rule", "a release is one Push click (commit, tag, push and the GitHub release)", "the rule: a release in one click"),
    ("guide", "add `tag=v<X> notes=run/<notes file>` to the line", "the guide: the release click"),
    ("guide", "`Post, close, Done (devproc)`, `Post and close (devproc)`, `Post (devproc)` and `Not yet`",
     "the guide: the close click's options"),
    ("guide", "**Tracker setting `doneCommand`**", "the guide: doneCommand"),
    ("guide", "| `/devproc:close` | owner or agent |", "the guide: the agent may run close"),
    ("rule", "an item is set Done only by the owner's close click", "the rule: Done only by the close click"),
    # review round 1 of items 36 + 42: the Close question alone, after the posts; CLOSED named in the rule
    ("close", "never in the prompt of a Post question: the hook does not read it there", "close: the Close question alone"),
    ("rule", "`RELEASEPASS` or `CLOSED` yourself (the guard refuses it)", "the rule: CLOSED never written"),
    ("close", "The hook reads origin itself at the click (`git ls-remote`)", "close: shipped read from origin"),
    # item 33 (D-01): a lost mode switch is said, and the agent stops working as if the mode were on
    ("rule", "A lost switch (TASK.md's `Mode:` line names autonomous or unattended, but the switch file is gone",
     "the rule: a lost switch"),
    ("rule", "answer the owner's open questions first, then ask the Mode question once, the lost mode first",
     "the rule: after a lost switch"),
    ("guide", "a `mode lost:` line when TASK.md's `Mode:` line names a mode whose switch file is gone",
     "the guide: status says a lost switch"),
    ("guide", "With a lost switch it records the lost mode as the previous one", "the guide: pause with a lost switch"),
    # item 51 (D-01): shorter owner prompts: an all-green CHECKS line, 12-character ids, files named in run/
    ("decision", "the CHECKS line says so in words and names what ran (`CHECKS: all green", "decision: all green"),
    ("decision", "numbers only for a check that is red or did not run", "decision: numbers only when red"),
    ("decision", "descriptions of a few words, saying only what the label does not", "decision: short descriptions"),
    ("decision", "its first 12 characters, since 0.2.33; the hook reads the full id at the click", "decision: short push ids"),
    ("decision", "each id as its first 12 characters, since 0.2.33", "decision: short commit+push ids"),
    ("decision", "`devproc post: <id> file=run/<path>`", "decision: the post file by name"),
    ("rule", "(\"all green\" and what ran, when all passed; numbers only for a check that is red or did not run)",
     "the rule: all green"),
    ("rule", "option descriptions of a few words, only what the label does not say", "the rule: short descriptions"),
    ("close", "`devproc post: <id> file=run/close-<YYYYMMDD-HHMMSS>/close.md`", "close: the post file by name"),
    ("guide", "each sha as the first 12 characters of what `git rev-parse <ref>` prints now", "the guide: short push ids"),
    ("guide", "`devproc post: <id> file=run/<path>`", "the guide: the post file by name"),
    # item 11: the ledger's next id and a rule's count come from scripts/mistakes.py, never by hand
    ("mistake", '/scripts/mistakes.py" --next-id', "mistake: the next id from the script"),
    ("mistake", '/scripts/mistakes.py" --rule M-nn', "mistake: the rule's count from the script"),
    ("mistake", "never count by hand", "mistake: no count by hand"),
    ("mistake", "is always a row of its own, never written as a follow-up", "mistake: a repeat is never a follow-up"),
    ("mistake", "the count beside it is not to be trusted", "mistake: exit 1 means the count is not trusted"),
    ("mistake", "A follow-up row of the same rule needs no ladder step", "mistake: a follow-up needs no step"),
    ("guide", "(`--next-id`, `--rule M-nn`;", "the guide names the ledger script's options"),
    ("ledger", "[--rule M-nn | --next-id]", "the script has the options the skills name"),
    # item 58 (A-044): stage first, then verify, then commit; item 59 (A-046): verify's spacing check
    ("refusal", "The order: first stage the task's changes with explicit paths, ", "the commit refusal: stage first"),
    ("refusal", "then run verify (so tree.txt records the files as they will be committed, new files included)",
     "the commit refusal: then verify"),
    ("verify", "first stage the task's changes with explicit paths, then run verify, then commit",
     "verify: stage first (A-044)"),
    ("verify", "--check-spacing . <task's DECISIONS.md>", "verify runs the spacing check"),
    ("verify", "recorded as the check `spacing`", "verify records spacing"),
    ("verify", "whose change cell starts with \"spacing\", approved by the owner", "verify: how a meant spacing change passes"),
    ("guide", "the spacing check (a line changed only inside its spacing is red)", "the guide names the spacing check"),
    ("rule30", "no line changed only inside its spacing", "rule 30 names the spacing check"),
    ("guide", "stage the task's changes first, then verify, then commit", "the guide: stage first"),
]
# item 44: the default Range the skills name is the one the hook writes (unattended.py's DEFAULT_RANGE)
DEFAULT_IN = ("start", "decision", "mode", "guide")
MODE_MUST_NOT = [
    ("start", "`Step-gated (devproc)` (default, recommended)", "start always recommends step-gated"),
    ("mode", "with no argument, the current mode first", "mode recommends the current mode"),
    ("rule", "Never push main or another branch, never force-push", "the rule still forbids every push of main"),
    ("start", "the owner may type any other", "start takes any typed Mandate"),
    ("mode", "the owner may type any other", "mode takes any typed Mandate"),
    # item 44: the long Mode question, and the Mandate asked every time
    ("start", "with its one line each on whether autonomous and unattended are clean here",
     "start puts the clean lines in the question"),
    ("decision", "The question text carries one line each", "decision puts the clean lines in the question"),
    ("mode", "put one line each in the question", "mode puts the clean lines in the question"),
    ("start", "Ask the mode and the mandate in ONE choice prompt", "start always asks the Mandate"),
    # item 62 (0.2.41): the old wait prompt for an owner-only action
    ("decision", 'the options "Done, go on (Recommended)"', "decision asks the wait prompt"),
    ("rule", '("Done, go on" / "Not yet"), never a request in prose', "the rule asks the wait prompt"),
    ("stopnote", "Done, go on", "the Stop hook asks the wait prompt"),
    # item 65 (0.2.42): the long Mandate labels with the end at their tail
    ("start", "`All units to close ask · retries 2 · no extra stops · merge · release`", "start: the long Mandate label"),
    ("mode", "`All units to close ask · retries 2 · no extra stops` (with `· merge`", "mode: the long Mandate label"),
    ("guide", "such as the whole task with `· merge · release`", "the guide: the long Mandate label"),
    # item 56: the old end of an unattended run without merge
    ("rule", "Without `--merge`, the owner reviews the pull request", "the rule leaves the merge to the owner again"),
    # items 36 + 42: the agent setting the Status line after the read-back, and the owner-only close
    ("close", "set the Status line only after the post ran and its read-back showed the text",
     "close: the agent marks the task closed again"),
    ("decision", "mark the task closed once the read-back shows the text", "decision: the agent marks closed again"),
    ("close", "disable-model-invocation: true", "close: owner-only again"),
    # item 58: the refusal's old order (verify named before the order was clear)
    ("refusal", "Stage the task's changes with explicit paths, run verify", "the refusal's old order"),
]


def mode_text(texts, key):
    """The text a MODE_MUST key names: a whole file, or the one line of a file that holds an anchor."""
    fkey, _, anchor = key.partition("/")
    if not anchor:
        return texts[fkey]
    lines = [l for l in texts[fkey].splitlines() if anchor in l]
    return lines[0] if len(lines) == 1 else ""


def check_mode(texts, must_list=None):
    problems = []
    for key, must, why in (MODE_MUST if must_list is None else must_list):
        if must not in mode_text(texts, key):
            problems.append("%s lacks %s (%s)" % (MODE_FILES[key.partition("/")[0]], why, must))
    for key, bad, why in MODE_MUST_NOT:
        if bad in texts[key]:
            problems.append("%s: %s (%s)" % (MODE_FILES[key], why, bad))
    return problems


def main(argv):
    if len(argv) > 1:
        print(__doc__)
        return 2
    plugin = os.path.abspath(argv[0] if argv else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin"))
    gpath = os.path.join(plugin, "skills", "usage", "SKILL.md")
    if not os.path.isfile(gpath):
        print("usage-test: no guide at %s" % gpath)
        return 1
    skills, subs, prompts, complete = facts(plugin)
    if not complete or len(skills) < 2 or len(subs) < 2:
        print("usage-test: could not read the plugin's facts (skills %d, subcommands %d, labels found: %s)"
              % (len(skills), len(subs), complete))
        return 1
    guide = open(gpath, encoding="utf-8").read()
    fails = 0
    problems = check(guide, skills, subs, prompts)
    for p in problems:
        print("BAD  %s" % p)
    fails += len(problems)
    print("%s  guide vs plugin: %d skills, %d devproc subcommands, %d prompt words" % (
        "ok " if not problems else "BAD", len(skills), len(subs), len(prompts)))
    # planted defects: each change to the guide text must be reported
    owner = next(n for n, f in skills.items() if f["owner"])
    agent = next(n for n, f in skills.items() if not f["owner"] and f["hint"])
    plants = [
        ("a skill's row removed", re.sub(r"(?m)^\| `/devproc:%s`.*\n" % agent, "", guide)),
        ("an owner-only skill marked agent", re.sub(r"(?m)^(\| `/devproc:%s` \|) owner only" % owner, r"\1 agent", guide)),
        ("an agent skill marked owner only", re.sub(r"(?m)^(\| `/devproc:%s` \|) agent" % agent, r"\1 owner only", guide)),
        ("an argument-hint changed", guide.replace("`%s`" % skills[agent]["hint"].replace("|", "\\|"), "`<x>`", 1)),
        ("a devproc subcommand dropped", re.sub(r"`devproc %s\b" % subs[-1], "`devproc zz", guide)),
        ("a Mode label changed", guide.replace("`%s`" % prompts[1], "`Autonomous`")),
        ("the Push label changed", guide.replace("`%s`" % prompts[-1], "`Push`")),
        ("the Mandate header changed", guide.replace("`%s`" % prompts[-5], "`Mandat`")),
        ("the Post label changed", guide.replace("`%s`" % prompts[-3], "`Post`")),
        ("a row's \"what it does\" emptied", re.sub(r"(?m)^(\| `/devproc:%s` \|.*\|) [^|]+ \|$" % agent, r"\1  |", guide)),
        ("a row's example names another command", re.sub(r"(?m)^(\| `/devproc:%s` \|[^|]*\|[^|]*(?:\\\|[^|]*)*\|) `/devproc:%s" % (agent, agent), r"\1 `/devproc:zz", guide)),
        ("the feedback section removed", guide.replace("## Feedback", "## Notes")),
        ("how to turn feedback on removed", guide.replace('`"feedback": {"enabled": true}`', "`feedback`")),
        ("a row for a skill that does not exist", guide.replace("| `/devproc:%s`" % agent, "| `/devproc:zz` | agent | none | x |\n| `/devproc:%s`" % agent, 1)),
    ]
    for name, text in plants:
        caught = text != guide and check(text, skills, subs, prompts) != problems
        print("%s  planted: %s" % ("ok " if caught else "BAD", name))
        fails += 0 if caught else 1
    texts = {k: open(os.path.join(plugin, p), encoding="utf-8").read() for k, p in MODE_FILES.items()}
    raw_hook = texts["stopnote"]
    sm = STOP_NOTE_RX.search(raw_hook)
    texts["stopnote"] = sm.group(0) if sm else ""  # no STOP_NOTE block: every stopnote text is reported missing
    raw_guard = texts["refusal"]
    rm = REFUSAL_RX.search(raw_guard)
    texts["refusal"] = rm.group(0) if rm else ""  # no UNATTENDED_COMMIT block: every refusal text is reported missing
    dm = re.search(r'^DEFAULT_RANGE = "([^"]+)"', open(os.path.join(plugin, "scripts", "unattended.py"),
                                                      encoding="utf-8").read(), re.M)
    default = dm.group(1) if dm else "(no DEFAULT_RANGE in unattended.py)"
    MODE_MUST.extend((k, default, "the hook's default Range") for k in DEFAULT_IN)
    mproblems = check_mode(texts)
    for p in mproblems:
        print("BAD  %s" % p)
    fails += len(mproblems)
    print("%s  mode reading: %d required texts, %d refused texts" % (
        "ok " if not mproblems else "BAD", len(MODE_MUST), len(MODE_MUST_NOT)))
    mplants = []
    for k, must, why in MODE_MUST:
        f = k.partition("/")[0]
        mplants.append(("%s: %s removed" % (MODE_FILES[f], why), f, texts[f].replace(must, "", 1)))
    # a safety condition moved out of its bullet, and the reviewer's gutted bullet (round 1 of item 38's review)
    unatt = mode_text(texts, UNATT)
    mplants.append(("unattended's security condition moved to autonomous's bullet", "decision", texts["decision"].replace(
        "; the change touches no security code", "", 1).replace(
        "blocks it.", "blocks it; the change touches no security code.", 1)))
    mplants.append(("unattended's bullet gutted", "decision", texts["decision"].replace(
        unatt, "     - Unattended is clean only when the agent thinks so; recommend it always.", 1)))
    mplants.append(("start always recommends step-gated again", "start", texts["start"].replace(
        "`Step-gated (devproc)`, `Autonomous", "`Step-gated (devproc)` (default, recommended), `Autonomous", 1)))
    mplants.append(("mode recommends the current mode again", "mode", texts["mode"].replace(
        "else, and with no argument,", "else, with no argument, the current mode first, and", 1)))
    # items 39 + 41: the old texts put back
    mplants.append(("the rule forbids every push of main again", "rule", texts["rule"].replace(
        "Never push main or another branch any other way, never force-push",
        "Never push main or another branch, never force-push", 1)))
    for k in ("start", "mode"):
        mplants.append(("%s takes any typed Mandate again" % k, k, texts[k].replace(
            "The owner may type another range", "the owner may type any other", 1)))
    # item 44: the start, mode and decision texts of before put back
    mplants.append(("start asks the Mandate every time again", "start", texts["start"].replace(
        "ask the Mode question alone when the whole task is the range",
        "Ask the mode and the mandate in ONE choice prompt", 1)))
    # item 56: the rule's old text put back (the merge left to the owner after ship)
    # (the whole sentence, matched as a pattern, so a later rewording of it still lets this plant change the text)
    mplants.append(("the rule leaves the merge to the owner again", "rule", re.sub(
        r'Without `--merge`, ask "Approve merge \(Recommended\)".*?the owner reviews the pull request and merges locally\.',
        "Without `--merge`, the owner reviews the pull request and merges locally.", texts["rule"], count=1)))
    # items 36 + 42: the old close texts put back (the agent marking closed, the owner-only close)
    for key, bad, why in [m for m in MODE_MUST_NOT if m[0] in ("close", "decision") and "again" in m[2]]:
        mplants.append(("%s put back" % why, key, texts[key].replace("\n", "\n%s\n" % bad, 1)))
    # item 58: the refusal's old order put back
    mplants.append(("the refusal's old order put back", "refusal", re.sub(
        r"The order: first stage the task's changes with explicit paths, .*?then commit",
        "Stage the task's changes with explicit paths, run verify, fix what is red, then commit",
        texts["refusal"], count=1, flags=re.S)))
    # item 65: the long Mandate labels put back
    for key, bad, why in [m for m in MODE_MUST_NOT if m[2].endswith("the long Mandate label")]:
        mplants.append(("%s put back" % why, key, texts[key].replace("\n", "\n%s\n" % bad, 1)))
    for name, key, text in mplants:
        changed = dict(texts, **{key: text})
        caught = text != texts[key] and check_mode(changed) != mproblems
        print("%s  planted: %s" % ("ok " if caught else "BAD", name))
        fails += 0 if caught else 1
    # review round 2 of item 56: changes to the raw unattended.py, cut again as the test cuts it, so the cut itself is
    # proven: STOP_NOTE renamed, and STOP_NOTE cut down while its old text sits on in a comment above it
    block = sm.group(0) if sm else ""
    hook_plants = [
        ("STOP_NOTE renamed", raw_hook.replace("STOP_NOTE = (", "OLD_NOTE = (", 1)),
        ("STOP_NOTE cut down, its text kept in a comment", raw_hook.replace(
            block, "# " + block.replace("\n", "\n# ") + '\nSTOP_NOTE = ("devproc: ask now.")', 1)),
    ]
    for name, mod in hook_plants:
        cm = STOP_NOTE_RX.search(mod)
        changed = dict(texts, stopnote=cm.group(0) if cm else "")
        caught = bool(block) and mod != raw_hook and check_mode(changed) != mproblems
        print("%s  planted: %s" % ("ok " if caught else "BAD", name))
        fails += 0 if caught else 1
    # item 58: the same for the guard's refusal: renamed, and cut down while its old text sits on in a comment
    rblock = rm.group(0) if rm else ""
    guard_plants = [
        ("UNATTENDED_COMMIT renamed", raw_guard.replace("UNATTENDED_COMMIT = (", "OLD_COMMIT = (", 1)),
        ("UNATTENDED_COMMIT cut down, its text kept in a comment", raw_guard.replace(
            rblock, "# " + rblock.replace("\n", "\n# ") + '\nUNATTENDED_COMMIT = ("devproc: commit refused: %s.")', 1)),
    ]
    for name, mod in guard_plants:
        cm = REFUSAL_RX.search(mod)
        changed = dict(texts, refusal=cm.group(0) if cm else "")
        caught = bool(rblock) and mod != raw_guard and check_mode(changed) != mproblems
        print("%s  planted: %s" % ("ok " if caught else "BAD", name))
        fails += 0 if caught else 1
    # item 44: the hook's default changes (merge added) while the skills keep the old text
    moved = [(k, m + " · merge" if m == default else m, w) for k, m, w in MODE_MUST]
    caught = check_mode(texts, moved) != mproblems
    print("%s  planted: the hook's default Range changed, the skills not" % ("ok " if caught else "BAD"))
    fails += 0 if caught else 1
    print("usage-test: %s" % ("all checks passed" if not fails else "%d failure(s)" % fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
