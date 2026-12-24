#!/usr/bin/env python3
"""devproc's modes: the owner's switch (a choice prompt answer), the agent's pause, and the commands that push
the task branch and open its PR.

    devproc status                           (the mode of the current task, and who switched it on, when)
    devproc pause "<reason>"                 (from autonomous or unattended straight to step-gated; never up)
    devproc gate "<text>"                    (a gate line in the current task's DECISIONS.md, with the clock's
                                              time: for gates the agent records, never typed times; item 43)
    devproc push [--dry-run]                 (push the task branch to origin's recorded push URL)
    devproc pr --title T --body-file F [--base B] [--draft] [--dry-run]
                                             (open the task branch's pull request on origin's recorded repo)
    devproc ship --title T --body-file F [--base B] [--draft] [--merge] [--release V --notes N] [--dry-run]
                                             (push, then open the pull request: one command, one ask; --merge
                                              then fast-forwards main (or B) on origin to the shipped commit,
                                              --release then tags it vV, pushes the tag and creates the GitHub
                                              release with the notes file; both only when the mandate's Range
                                              names them)
    unattended.py --hook                     (PostToolUse hook on the choice prompt; event on stdin: the Mode
                                              and Push answers)
    unattended.py --stop-hook                (Stop hook, item 40: a note to the agent when a turn of an open
                                              step-gated or autonomous task called tools and did not end with
                                              the choice prompt)
`devproc-unattended` is the old name of the same command (status, push, pr, ship), kept for one release.

Modes are switched only by the owner's answer to a choice prompt whose header is "Mode" (/devproc:start,
/devproc:mode): "Step-gated (devproc)", "Autonomous (devproc)" or "Unattended (devproc)". This hook reads the
answer Claude Code recorded, which the agent cannot set. Autonomous needs TASK.md's mandate Range filled in: a
question with the header "Mandate" in the same choice prompt (item 35) gives it; for autonomous or unattended the
hook writes the owner's Mandate answer to the Range line first, then switches. Step-gated ignores it. A Mode
question asked alone (item 44) keeps a Range already there, and on an empty Range the hook writes the whole task,
"Whole task to close ask · retries 2 · no extra stops" (never merge or release); with any other question in the
prompt it writes no default, and a Range written in a form it does not read refuses the switch.

The owner's go for a push can be the only ask (item 25): a choice prompt with the header "Push" whose question
carries the line `devproc push: <remote> <ref>=<sha> ...` (each sha as `git rev-parse <ref>` prints it, in full or
its first 12 characters, item 51; the pass records the full id read at the click). When the
owner picks "Push (devproc)", this hook checks each ref is at its sha now and writes .claude/devproc/PUSHPASS:
the task, repo, remote, its push URLs, the refs, git's config and hooks fingerprint, 10 minutes. The guard lets
exactly that plain `git push <remote> <ref> ...` through once, without a second ask, and deletes the pass. Every
Push answer first removes an earlier pass. No pass is given when one of these git settings is set:
remote.<r>.push, pushurl, mirror, receivepack; url.*.pushInsteadOf; push.followTags, recurseSubmodules,
pushOption; submodule.recurse (or git cannot read its settings). The note and the gate line name the push URL
it resolves to (remote.<r>.url, also after url.*.insteadOf).

In unattended mode the agent runs the whole task without asks, commits included, on the task's one branch.
The push and the pull request still need the owner's go: `ship` does both, and the guard asks once and says
what goes where (`push` and `pr` alone ask too). They build the exact commands themselves (an explicit push URL and refspec,
no tags, no submodules, git and gh run without GIT_* or GH_REPO/GH_HOST variables) and refuse when git's
config or hooks changed since switch-on, or when a remote is configured under a URL. A local check cannot
stop an agent that runs as the same user from steering git another way: the owner's go is the limit.
Only the owner sets the mandate (.claude/devproc/UNATTENDED, git-excluded), by picking "Unattended (devproc)" in
a choice prompt whose header is "Mode" (the guard refuses writes that touch it). The branch comes from the task folder's
name, never from the agent: 2026-12-04-item-20-x -> item-20-x. A mandate counts only while CURRENT names
its task, that task is open, the checkout is on its branch, and the repo and origin's one push URL are the
recorded ones.
Exit 0 = done; 1 = refused (no open task, a default or deploy branch name, no single origin push URL, a
change since switch-on) or the push or gh failed; 2 = usage or not a devproc folder.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time

LABEL = "Unattended (devproc)"
LABELS = {"Step-gated (devproc)": "step-gated", "Autonomous (devproc)": "autonomous", LABEL: "unattended"}
HEADER = "Mode"
MANDATE = os.path.join(".claude", "devproc", "UNATTENDED")
AUTONOMOUS = os.path.join(".claude", "devproc", "AUTONOMOUS")
PAUSED = os.path.join(".claude", "devproc", "PAUSED")
# the Push click (item 25, D-02): one push the owner approved in a choice prompt, let through once by the guard
PUSH_HEADER = "Push"
PUSH_LABEL = "Push (devproc)"
PUSHPASS = os.path.join(".claude", "devproc", "PUSHPASS")
PASS_SECONDS = 600
# item 51 (D-01): a git id in a Push line, in full or as its first 12 characters; the hook compares it with the id
# it reads from the repo at the click and records that full id, so the guard's checks do not change
GIT_ID = r"[0-9a-f]{12}(?:[0-9a-f]{28})?"
# item 51 (D-01): a file a question names by its path in the task's run/ folder, hashed by the hook at the click
RUN_FILE = r"run/[A-Za-z0-9_][A-Za-z0-9._/-]*"
RUN_FILE_MAX = 2 * 1024 * 1024  # the guard's limit for a notes file (the privacy scan reads the first 2 MiB)
# the one line a Push question carries: devproc push: <remote> <ref>=<sha> [<ref>=<sha> ...]
PUSH_LINE = re.compile(r"(?m)^[ \t>*`-]*devproc push:[ \t]+([A-Za-z0-9_][A-Za-z0-9._-]*)"
                       r"((?:[ \t]+[A-Za-z0-9_][A-Za-z0-9._/-]*=" + GIT_ID + r")+)[ \t`]*$")
# commit + push in one click (item 35): the commit is not made yet; the line names its tree (git write-tree of the
# staged files) and its parent (the branch's commit now)
# item 49: the line may name a tag to make on that commit and push with the branch (tag=<name>), and with it the
# sha256 of the release notes file for one `gh release create <tag> --verify-tag --notes-file <file>` (notes=<sha256>)
# item 51 (D-01): tree and parent may be given as 12 characters, and the notes as the file (notes=run/<path>)
COMMIT_PUSH_LINE = re.compile(r"(?m)^[ \t>*`-]*devproc commit\+push:[ \t]+([A-Za-z0-9_][A-Za-z0-9._-]*)[ \t]+"
                              r"([A-Za-z0-9_][A-Za-z0-9._/-]*)[ \t]+tree=(" + GIT_ID + r")[ \t]+parent=(" + GIT_ID +
                              r")(?:[ \t]+tag=([A-Za-z0-9_][A-Za-z0-9._-]*)(?:[ \t]+notes=([0-9a-f]{64}|" + RUN_FILE +
                              r"))?)?[ \t`]*$")
# the one-time pass for the GitHub release of a commit+push click that named the notes (item 49, D-01)
RELEASEPASS = os.path.join(".claude", "devproc", "RELEASEPASS")
# the Post click (item 35): one tracker post the owner approved in a choice prompt, let through once by the guard
POST_HEADER = "Post"
POST_LABEL = "Post (devproc)"
# item 49: the close asks one question; this label is the post's go and the owner's word to mark the task closed
# once the post's read-back shows the text
POST_CLOSE_LABEL = "Post and close (devproc)"
# items 36 + 42 (D-01): the same click, and each item whose line says `done` set Done (its task shipped)
POST_CLOSE_DONE_LABEL = "Post, close, Done (devproc)"
POST_LABELS = (POST_LABEL, POST_CLOSE_LABEL, POST_CLOSE_DONE_LABEL)
# item 36 (D-01): closing with no post: a question with this header and label
CLOSE_HEADER = "Close"
CLOSE_LABEL = "Mark closed (devproc)"
POSTPASS = os.path.join(".claude", "devproc", "POSTPASS")
# the record of the tasks the owner's close click closed (the guard frees CURRENT by it, item 36)
CLOSED = os.path.join(".claude", "devproc", "CLOSED")
# the lines a Post question carries, one per item: devproc post: <id> sha256=<the file's sha256>
# item 51 (D-01): or devproc post: <id> file=run/<path>, the file in the task's run/ folder, hashed at the click
# item 42 (D-01): ` done` at the end sets that item Done in the same write, when the task shipped
# item 71: the id may be a comma list, with numeric ranges (3,27-30): one line for items that share the file
POST_ID = r"[A-Za-z0-9][A-Za-z0-9_-]*"
POST_LINE = re.compile(r"(?m)^[ \t>*`-]*devproc post:[ \t]+(" + POST_ID + r"(?:[ \t]*,[ \t]*" + POST_ID + r")*)[ \t]+"
                       r"(?:sha256=([0-9a-f]{64})|file=(" + RUN_FILE + r"))([ \t]+done)?[ \t`]*$")
# review rounds 1-2: every `devproc post:` in the question, wherever on its line, must start a line POST_LINE reads,
# so no item the owner read is dropped (a numbered `2. devproc post: 4 ...` line, or prose naming it, refuses)
POST_START = re.compile(r"devproc post:")
POST_RANGE = re.compile(r"([0-9]+)-([0-9]+)")
POST_IDS_MAX = 50  # item 71: the most items one Post question names, ranges counted out


def post_ids(text):
    """item 71: the item ids one `devproc post:` line names, in order: a comma list whose numeric parts `a-b` are
    ranges (a below b, no leading zeros). Raises Refused on a range it cannot read."""
    ids = []
    for part in re.split(r"[ \t]*,[ \t]*", text):
        m = POST_RANGE.fullmatch(part)
        if not m:
            ids.append(part)
            continue
        a, b = m.groups()  # review round 1: at most 9 digits, read before int() (a very long number raises)
        if (len(a) > 9 or len(b) > 9 or a[0] == "0" or b[0] == "0" or int(a) >= int(b)
                or int(b) - int(a) >= POST_IDS_MAX):
            raise Refused("the range %s in a `devproc post:` line is not a range of item numbers (low-high, the low "
                          "one first, no leading zeros, at most %d items)" % (part, POST_IDS_MAX))
        ids += [str(n) for n in range(int(a), int(b) + 1)]
    return ids


STATUS_LINE = re.compile(r"(?m)^([ \t]*[-*][ \t]*\**Status\**[ \t]*:\**[ \t]*)[^\n]*$")
MODE_LINE = re.compile(r"(?m)^([ \t]*[-*][ \t]*\**Mode\**[ \t]*:\**[ \t]*)[^\n]*$")
RANGE_LINE = re.compile(r"(?m)^[ \t]*[-*][ \t]*\**Range\**[ \t]*:\**[ \t]*(\S[^\n]*)?$")
RANGE_SUB = re.compile(r"(?m)^([ \t]*[-*][ \t]*\**Range\**[ \t]*:\**[ \t]*)[^\n]*$")
# the mandate asked in the same choice prompt as the Mode question (item 35, D-02): one click switches it on
MANDATE_HEADER = "Mandate"
# item 44: the Range a Mode answer with no Mandate question sets, when the task has none (never merge or release)
DEFAULT_RANGE = "Whole task to close ask · retries 2 · no extra stops"
# branches a mandate never names: default, deploy and release branches (the guard has the same list)
DEFAULT_BRANCHES = ("main", "master", "develop", "dev", "trunk", "gh-pages", "prod", "production", "staging",
                    "release")
TASK_STATUS = re.compile(r"(?im)^[ \t]*(?:[-*][ \t]*)?\**status(?::\**|\**[ \t]*:)[ \t]*\**[ \t]*([a-z]+)")
GITHUB = re.compile(r"^(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                    r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")


class Refused(Exception):
    pass


def clean_env():
    """The environment without variables that steer git or gh elsewhere (GIT_*, GH_REPO, GH_HOST)."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in ("GH_REPO", "GH_HOST")}


def git(cwd, *args):
    # a timeout raises (subprocess.TimeoutExpired): some callers read None as "nothing found", so a timeout must
    # never look like None (review of items 39 + 41); ship turns it into a clean stop
    r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=20, env=clean_env())
    return r.stdout.strip() if r.returncode == 0 else None


def git_list(cwd, *args):
    """A git read whose exit 1 means "none" (git config --get-regexp): its output, "" for none; any other failure
    raises Refused, so a check that could not run never passes."""
    r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=20, env=clean_env())
    if r.returncode not in (0, 1):
        raise Refused("could not read git's settings (git %s: exit %d)" % (args[0], r.returncode))
    return r.stdout.strip() if r.returncode == 0 else ""


def devproc_root(cwd):
    """The folder that holds .claude/devproc/config.json: the top level, or a linked worktree's main checkout."""
    out = git(cwd, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    if not out or len(out.splitlines()) != 2:
        return None
    top, common = out.splitlines()
    for root in (top, os.path.dirname(common)):
        if os.path.isfile(os.path.join(root, ".claude", "devproc", "config.json")):
            return root
    return None


def open_task(root):
    """The open task's folder name, or raise Refused."""
    dp = os.path.join(root, ".claude", "devproc")
    try:
        with open(os.path.join(dp, "CURRENT"), encoding="utf-8") as f:
            name = f.read().strip()
    except OSError:
        raise Refused("no task is open (no .claude/devproc/CURRENT): start one with /devproc:start")
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise Refused("CURRENT does not name a task folder")
    try:
        with open(os.path.join(dp, "tasks", name, "TASK.md"), encoding="utf-8") as f:
            m = TASK_STATUS.search(f.read())
    except OSError:
        raise Refused("the task %s has no TASK.md" % name)
    if m is not None and m.group(1).lower() != "open":
        raise Refused("the task %s is not open (%s)" % (name, m.group(1)))
    return name


def task_branch(name):
    return re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name)


def push_urls(cwd):
    out = git(cwd, "remote", "get-url", "--push", "--all", "origin")
    return out.splitlines() if out else []


def fingerprint(cwd):
    """A hash of git's config (every scope, branch.* left out) and of the hooks that git would run."""
    h = hashlib.sha256()
    cfg = git(cwd, "config", "--list", "--show-scope") or ""
    for line in sorted(cfg.splitlines()):
        if not line.split("\t", 1)[-1].lower().startswith("branch."):
            h.update(line.encode() + b"\n")
    hooks = git(cwd, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    if hooks and os.path.isdir(hooks):
        for name in sorted(os.listdir(hooks)):
            p = os.path.join(hooks, name)
            if name.endswith(".sample") or not os.path.isfile(p):
                continue
            h.update(b"hook " + name.encode() + b"\n")
            with open(p, "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def switch_on(root, by, cwd=None):
    cwd = cwd or root
    task = open_task(root)
    branch = task_branch(task)
    head = git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD") or ""
    if branch in DEFAULT_BRANCHES or branch == head.split("/", 1)[-1] or not re.match(r"^[A-Za-z0-9._/-]+$", branch):
        raise Refused("the task folder's name gives the branch %r, which may not be used" % branch)
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    urls = push_urls(cwd)
    if not common or len(urls) != 1:
        raise Refused("origin must have exactly one push URL to push the branch %s to (it has %d)"
                      % (branch, len(urls)))
    g = GITHUB.match(git(cwd, "remote", "get-url", "origin") or "")
    m = {"task": task, "branch": branch, "repo": os.path.realpath(common), "pushurl": urls[0],
         "ghrepo": "%s/%s" % g.groups() if g else None, "fingerprint": fingerprint(cwd), "by": by,
         "at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    write_json(os.path.join(root, MANDATE), m)  # S-1 (D-03)
    return m


def valid(root, cwd):
    """The mandate, when it is valid for a push or pull request from cwd now; else raise Refused."""
    try:
        with open(os.path.join(root, MANDATE), encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError):
        raise Refused("unattended mode is off (no readable mandate)")
    task = open_task(root)
    if not isinstance(m, dict) or m.get("task") != task or m.get("branch") != task_branch(task):
        raise Refused("the mandate is not for the current task %s" % task)
    if m["branch"] in DEFAULT_BRANCHES:
        raise Refused("the branch %s may not be used" % m["branch"])
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common or os.path.realpath(common) != m.get("repo"):
        raise Refused("the mandate is for another repo")
    if not m.get("pushurl") or push_urls(cwd) != [m["pushurl"]]:
        raise Refused("origin's push URL changed since unattended mode was switched on")
    if fingerprint(cwd) != m.get("fingerprint"):
        raise Refused("git's config or hooks changed since unattended mode was switched on: the owner switches "
                      "it on again (/devproc:mode)")
    if git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD") != m["branch"]:
        raise Refused("the checkout is not on the branch %s" % m["branch"])
    return m


def run(cmd, cwd, dry):
    print(("would run: " if dry else "running: ") + shlex.join(cmd))
    if dry:
        return 0
    return subprocess.run(cmd, cwd=cwd, env=clean_env()).returncode


def push(root, cwd, dry):
    m = valid(root, cwd)
    push_checks(cwd, m)
    rc = run(["git", "push", "--no-follow-tags", "--recurse-submodules=no", m["pushurl"],
              "HEAD:refs/heads/" + m["branch"]], cwd, dry)
    if rc == 0 and not dry:  # keeps the guard's leak scan to what is new next time
        git(cwd, "update-ref", "refs/remotes/origin/" + m["branch"], "HEAD")
    return rc


def pr_cmd(root, cwd, args, prog):
    """The exact gh command for the task branch's pull request; every argument is checked here."""
    # the guard reads the same words the ask shows: no abbreviated options, no --option=value (review of items
    # 39 + 41: `--ba production` or `--base=production` would merge where the ask did not say)
    odd = [a for a in args if a.startswith("--") and "=" in a]
    if odd:
        raise Refused("write each option and its value as two words, not %s" % odd[0])
    p = argparse.ArgumentParser(prog="devproc " + prog, allow_abbrev=False)
    p.add_argument("--title", required=True)
    p.add_argument("--body-file", required=True)
    p.add_argument("--base")
    p.add_argument("--draft", action="store_true")
    a = p.parse_args(args)
    m = valid(root, cwd)
    if not m.get("ghrepo"):
        raise Refused("origin is not a GitHub repo, so no pull request can be opened")
    if not os.path.isfile(os.path.join(cwd, a.body_file)):
        raise Refused("no such body file: %s" % a.body_file)
    if a.base is not None and not re.match(r"^[A-Za-z0-9._/-]+$", a.base):
        raise Refused("odd base branch name %r" % a.base)
    cmd = ["gh", "pr", "create", "--repo", m["ghrepo"], "--head", m["branch"], "--title", a.title,
           "--body-file", a.body_file]
    return cmd + (["--base", a.base] if a.base else []) + (["--draft"] if a.draft else [])


def pr(root, cwd, args, dry):
    return run(pr_cmd(root, cwd, args, "pr"), cwd, dry)


RELEASE_VERSION = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}(?:-[0-9A-Za-z.]+)?$")
PLUGIN_JSONS = ("plugin/.claude-plugin/plugin.json", ".claude-plugin/plugin.json")
# a tagger address that names no one: the guard's own rule (guard.py builtin_allowed, EMAIL_OK_DOMAIN)
TAGGER_OK = re.compile(r"^(?:no-?reply@[^@\s]+|[^@\s]+@(?:[^@\s]+\.)?users\.noreply\.github\.com)$")
# words that turn a Range part into "not this": "no merge", "never release", "everything except merge"
NEGATION = re.compile(r"\b(?:no|not|never|without|nor|skip|don'?t|except|excluding|but)\b")


def range_names(rng, word):
    """True when a part of the Range (split at · , and ;) names the word and does not negate it; "no tag/release"
    is one part, so its "no" counts for both."""
    return any(re.search(r"\b%s\b" % word, part) and not NEGATION.search(part) for part in re.split(r"[·,;]", rng))


def release_title(cwd, sha, ghrepo, version):
    """The tag message and the release title: the plugin's name at that commit, else the GitHub repo's name (both
    public already; never the local folder's name). The guard shows the same title in its ask."""
    name = (ghrepo or "").rsplit("/", 1)[-1] or "release"
    for p in PLUGIN_JSONS:
        text = git(cwd, "show", "%s:%s" % (sha, p))
        if text:
            try:
                n = json.loads(text).get("name")
            except (ValueError, AttributeError):
                n = None
            name = n if isinstance(n, str) and re.match(r"^[A-Za-z0-9._-]+$", n) else name
            break
    return "%s %s" % (name, version)


def push_checks(cwd, m):
    """Git settings that would send a push to the mandate's URL elsewhere: every push ship makes checks them."""
    rewrites = git_list(cwd, "config", "--get-regexp", r"^url\..*\.(insteadof|pushinsteadof)$")
    if any(v and m["pushurl"].startswith(v) for v in (ln.split(" ", 1)[-1] for ln in rewrites.splitlines())):
        raise Refused("a url.*.insteadOf rule would rewrite the push URL")
    # git reads remote.<URL>.* (pushurl, receivepack, vcs) even for a push to an explicit URL
    named = git_list(cwd, "config", "--name-only", "--get-regexp", r"^remote\.")
    if any(re.search(r"[:/]", ln[len("remote."):ln.rindex(".")]) for ln in named.splitlines() if ln.count(".") >= 2):
        raise Refused("a remote is configured under a URL (remote.<URL>.*): it could send the push elsewhere")


def range_text(root, task):
    try:
        m = RANGE_LINE.search(read_task(root, task))  # S-1 (round 3): no link followed
    except OSError:
        return ""
    return (m.group(1) or "").strip() if m else ""


def ship_opts(args):
    """ship's own options (items 39 + 41): --merge, --release V, --notes FILE; the rest are the pull request's."""
    rest, o = [], {"merge": False, "release": None, "notes": None}
    k = 0
    while k < len(args):
        a = args[k]
        if a == "--merge":
            o["merge"] = True
        elif a in ("--release", "--notes"):
            if k + 1 >= len(args):
                raise Refused("%s needs a value" % a)
            o[a[2:]] = args[k + 1]
            k += 1
        else:
            rest.append(a)
        k += 1
    return rest, o


def check_end(root, cwd, m, o, base):
    """Check --merge and --release before anything is pushed; returns the facts the steps use."""
    if not o["merge"] and not o["release"] and not o["notes"]:
        return None
    task = open_task(root)
    rng = range_text(root, task).lower()
    # D-03: the owner's Mandate answer names the end at the start of the task. The agent can edit TASK.md, so this
    # is a hint against a slip, not a control: the owner's one ask, which names MERGE and RELEASE, is the control
    if o["merge"] and not range_names(rng, "merge"):
        raise Refused("--merge: the mandate's Range does not name merge (the owner's Mandate answer decides it)")
    if o["release"] or o["notes"]:
        if not (o["release"] and o["notes"] and o["merge"]):
            raise Refused("--release needs --notes FILE and --merge")
        if not range_names(rng, "release"):
            raise Refused("--release: the mandate's Range does not name release")
        if not RELEASE_VERSION.match(o["release"]):
            raise Refused("odd release version %r" % o["release"])
        if not os.path.isfile(os.path.join(cwd, o["notes"])):
            raise Refused("no such notes file: %s" % o["notes"])
    sha = git(cwd, "rev-parse", "--verify", "-q", "HEAD")
    if not sha:
        raise Refused("no commit to ship")
    tag = None
    if o["release"]:
        tag = "v" + o["release"]
        # the tag records the tagger: only a noreply address leaves the machine (20-safety, privacy)
        ident = git(cwd, "var", "GIT_COMMITTER_IDENT") or ""
        mail = re.search(r"<([^>]*)>", ident)
        if not mail or not TAGGER_OK.match(mail.group(1).lower()):
            raise Refused("the tag would record a tagger address that is not a noreply address")
        if git(cwd, "rev-parse", "--verify", "-q", "refs/tags/" + tag):
            raise Refused("the tag %s exists already" % tag)
        for p in PLUGIN_JSONS:  # a plugin's version must be the one released
            text = git(cwd, "show", "%s:%s" % (sha, p))
            if text:
                try:
                    v = json.loads(text).get("version")
                except (ValueError, AttributeError):
                    v = None
                if v != o["release"]:
                    raise Refused("%s says version %r at %s, not %s" % (p, v, sha[:12], o["release"]))
                break
    # look at origin before anything is pushed: a push to a base that does not exist would create it, and a tag
    # only on origin would stop the run after the merge
    remote = git(cwd, "ls-remote", m["pushurl"], "refs/heads/" + base, *(["refs/tags/" + tag] if tag else []))
    if remote is None:
        raise Refused("could not read origin's branches and tags (git ls-remote failed)")
    refs = [ln.split("\t", 1)[-1] for ln in remote.splitlines()]
    if "refs/heads/" + base not in refs:
        raise Refused("origin has no branch %s: --merge only fast-forwards a branch that exists (give --base)"
                      % base)
    if tag and "refs/tags/" + tag in refs:
        raise Refused("the tag %s exists already on origin" % tag)
    # the title the guard's ask showed, fixed now: nothing read after the merge can change it
    title = release_title(cwd, sha, m["ghrepo"], o["release"]) if tag else None
    return {"sha": sha, "base": base, "tag": tag, "title": title}


def merge_main(cwd, m, end, dry):
    """Fast-forward the base branch on origin to the shipped commit: a plain push without force, so the remote
    takes it only as a fast-forward; a base that moved stops here."""
    base = end["base"]
    push_checks(cwd, m)
    old = git(cwd, "rev-parse", "--verify", "-q", "refs/remotes/origin/" + base)
    rc = run(["git", "push", "--no-follow-tags", "--recurse-submodules=no", m["pushurl"],
              "%s:refs/heads/%s" % (end["sha"], base)], cwd, dry)
    if rc:
        print("devproc: %s on origin was NOT fast-forwarded to %s (it moved, or the push failed): merge it by "
              "hand. The branch and the pull request are there. Do not run ship again." % (base, end["sha"][:12]),
              file=sys.stderr)
        return rc
    if not dry:
        git(cwd, "update-ref", "refs/remotes/origin/" + base, end["sha"])
        # the local base follows only when it was where origin's was, the move is a fast-forward, and no
        # worktree has it checked out (its files would show the shipped changes reversed); never reset
        out = git(cwd, "worktree", "list", "--porcelain")
        checked_out = out is None or ("branch refs/heads/" + base) in out.splitlines()  # unread: as checked out
        if (old and not checked_out and git(cwd, "rev-parse", "--verify", "-q", "refs/heads/" + base) == old
                and git(cwd, "merge-base", "--is-ancestor", old, end["sha"]) is not None):
            git(cwd, "update-ref", "refs/heads/" + base, end["sha"], old)
        elif git(cwd, "rev-parse", "--verify", "-q", "refs/heads/" + base) not in (None, end["sha"]):
            print("devproc: the local %s was left where it is: `git pull` it when you are ready." % base)
    return 0


def release(cwd, m, end, o, dry):
    """An annotated tag at the shipped commit, the tag pushed, the GitHub release with the notes file."""
    tag, title = end["tag"], end["title"]
    push_checks(cwd, m)
    for cmd in (["git", "tag", "-a", tag, "-m", title, end["sha"]],
                ["git", "push", "--no-follow-tags", "--recurse-submodules=no", m["pushurl"],
                 "refs/tags/%s:refs/tags/%s" % (tag, tag)],
                ["gh", "release", "create", tag, "--repo", m["ghrepo"], "--title", title, "--notes-file", o["notes"],
                 "--verify-tag"]):
        rc = run(cmd, cwd, dry)
        if rc:
            print("devproc: the release stopped at `%s` (exit %d); %s is merged. Finish the release by hand. "
                  "Do not run ship again." % (shlex.join(cmd), rc, end["base"]), file=sys.stderr)
            return rc
    return 0


def ship(root, cwd, args, dry):
    """Push the task branch, then open its pull request; with --merge, fast-forward main to it; with --release,
    tag and release it. Everything is checked first, so a bad argument pushes nothing."""
    args, o = ship_opts(args)
    cmd = pr_cmd(root, cwd, args, "ship")
    base = cmd[cmd.index("--base") + 1] if "--base" in cmd else "main"
    try:
        end = check_end(root, cwd, valid(root, cwd), o, base)
    except subprocess.TimeoutExpired as e:
        raise Refused("git timed out (%s); nothing was pushed" % shlex.join(e.cmd[3:5]))
    if end and "--draft" in cmd:
        raise Refused("--merge merges now: a draft pull request is not ready to merge")
    if end and "--base" not in cmd:  # the pull request's base is the branch the merge fast-forwards
        cmd += ["--base", base]
    rc = push(root, cwd, dry)
    if rc:
        return rc
    rc = run(cmd, cwd, dry)
    if rc:  # the branch is on origin now: a second ship would push again for nothing
        print("devproc: the branch was pushed, but the pull request was NOT opened (gh exit %d). "
              "Do not run ship again: fix the cause, then open it with `devproc pr`." % rc,
              file=sys.stderr)
        return rc
    if end:
        try:
            m = valid(root, cwd)
            rc = merge_main(cwd, m, end, dry)
            if rc or not end["tag"]:
                return rc
            rc = release(cwd, m, end, o, dry)
        except (subprocess.TimeoutExpired, Refused) as e:
            print("devproc: stopped after the pull request was opened (%s). Look at %s and the tags on origin "
                  "before anything else, and finish by hand. Do not run ship again."
                  % (e if isinstance(e, Refused) else "git timed out", end["base"]), file=sys.stderr)
            return 1
    return rc


def status(root):
    path = os.path.join(root, MANDATE)
    try:
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
    except OSError:
        return "unattended: off"
    except ValueError:
        try:
            os.remove(path)
        except OSError:
            pass
        return "unattended: off (the mandate file was not valid JSON and was removed; switch it on again)"
    try:
        task = open_task(root)
        if not isinstance(m, dict) or m.get("task") != task:
            raise Refused("the current task is %s" % task)
    except Refused as e:
        try:
            os.remove(path)
        except OSError:
            pass
        return ("unattended: off (the mandate for task %s was removed: %s; switch it on again for a task that is "
                "open)" % (m.get("task") if isinstance(m, dict) else "?", e))
    head = git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    ok = m.get("branch") == task_branch(task) and head == m.get("branch")
    return "unattended: %s for task %s, branch %s (set by %s at %s)%s" % (
        "on" if ok else "set but not valid now", m.get("task"), m.get("branch"), m.get("by"), m.get("at"),
        "" if ok else ": the checkout must be on that branch")


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else None
    except (OSError, ValueError):
        return None


def mode_status(root):
    """The current task's mode as the switch files give it, and a paused task's previous mode."""
    lines = [status(root)]
    try:
        task = open_task(root)
    except Refused:
        task = None
    a = read_json(os.path.join(root, AUTONOMOUS))
    if a is not None:
        if a.get("task") == task:
            lines.append("autonomous: on for task %s (set by %s at %s)" % (task, a.get("by"), a.get("at")))
        else:
            remove(root, AUTONOMOUS)
            lines.append("autonomous: off (the switch for task %s was removed: it is not the current, open task)"
                         % a.get("task"))
    else:
        lines.append("autonomous: off")
    p = read_json(os.path.join(root, PAUSED))
    if p is not None and p.get("task") == task:
        lines.append("paused at %s from %s mode: %s. The owner restores it by picking it in the Mode question"
                     % (p.get("at"), p.get("previous"), p.get("reason")))
    elif p is not None:
        remove(root, PAUSED)
    lost = lost_switch(root, task) if task else None
    if lost:  # item 33 (D-01)
        lines.append("mode lost: " + lost_text(task, *lost))
    return "\n".join(lines)


def remove(root, rel):
    try:
        os.remove(os.path.join(root, rel))
        return True
    except FileNotFoundError:
        return False


def safe_task_path(root, task, name):
    """S-1 (item 33, D-03): a file in the task's folder, for reading or writing. OSError when `tasks/` or the task's
    folder is a link or leads out of the real .claude/devproc/tasks; a link at the file itself is refused where it is
    opened (O_NOFOLLOW): the hook never writes, or copies into TASK.md, through a link an agent planted."""
    dp = os.path.join(root, ".claude", "devproc")
    tdir = os.path.join(dp, "tasks", task)
    if os.path.realpath(tdir) != os.path.join(os.path.realpath(dp), "tasks", task):
        raise OSError("the folder of task %s is a link or leads out of .claude/devproc/tasks" % task)
    # a link at the file itself: every read and append opens it with O_NOFOLLOW (review round 3), a write replaces it
    return os.path.join(tdir, name)


def task_file(root, task):
    return safe_task_path(root, task, "TASK.md")


def read_task(root, task):
    """S-1 (review round 3 of item 33): TASK.md's text, read without following a link, also one swapped in after
    safe_task_path's check: OSError for a link or anything but a regular file."""
    fd = os.open(task_file(root, task), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("TASK.md is not a regular file")
        f = os.fdopen(fd, encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with f:
        return f.read()


def file_mode(path):
    """The mode a rewritten file keeps (review round 3 of item 33): the old file's, or for a new file (or a link
    there) what a plain open gives, 0666 less the umask."""
    try:
        st = os.lstat(path)
        if stat.S_ISREG(st.st_mode):
            return stat.S_IMODE(st.st_mode)
    except OSError:
        pass
    mask = os.umask(0o022)
    os.umask(mask)
    return 0o666 & ~mask


def write_file(path, text):
    """S-1 (item 33, D-03): write a file whole through a new temp file in its folder, renamed over it: the temp file
    is made new (never a name an agent could plant a link at), and a link at the path itself is replaced, never
    followed. The temp name ends like the installer's own temp files. The file keeps its mode (round 3)."""
    mode = file_mode(path)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".devproc-tmp",
                               dir=os.path.dirname(path))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path, data):
    write_file(path, json.dumps(data, indent=2) + "\n")


def switched_mode(root, task):
    """The task's mode as its switch files give it: unattended, autonomous or step-gated."""
    for name, rel in (("unattended", MANDATE), ("autonomous", AUTONOMOUS)):
        m = read_json(os.path.join(root, rel))
        if m is not None and m.get("task") == task:
            return name
    return "step-gated"


def lost_switch(root, task):
    """item 33 (D-01): (the mode TASK.md's Mode line names, the mode the switch files give) when the line names
    autonomous or unattended and no switch file of the task backs it (a switch file lost, such as one a test run
    deleted); None when they agree or TASK.md cannot be read."""
    try:
        m = MODE_LINE.search(read_task(root, task))  # S-1 (round 3): no link followed
    except (OSError, ValueError):
        return None
    words = m.group(0)[len(m.group(1)):].split() if m else []
    # set_mode_line writes it lowercase and bare; an owner may write `autonomous`, **Autonomous** or autonomous.
    said = words[0].strip("`*_.,;:").lower() if words else ""
    if said not in ("autonomous", "unattended"):
        return None
    now_mode = switched_mode(root, task)
    return None if now_mode == said else (said, now_mode)


LINE_WARN = (" TASK.md's Mode line of task %s could not be written: set it to `- Mode: %s` by hand, or the Stop hook "
             "will report a lost switch.")


def lost_text(task, said, now_mode):
    return ("TASK.md of task %s says %s, but the switch files do not match: devproc runs it %s now. Do not work as if it "
            "were %s. Tell the owner, answer the owner's open questions first, then ask the Mode question once "
            "(\"%s\" first and marked Recommended), saying the switch was lost and why if known; only the owner's "
            "pick switches it back (item 33)." % (task, said, now_mode, said,
                                                  next(k for k, v in LABELS.items() if v == said)))


def set_mode_line(root, task, text):
    """Set TASK.md's `- Mode:` line (added under Profile when missing). Returns False when TASK.md cannot be written."""
    try:
        path = task_file(root, task)  # S-1 (D-03): OSError for a linked folder or TASK.md
        s = read_task(root, task)  # S-1 (round 3): a link swapped in after the check is not followed either
        if MODE_LINE.search(s):
            s = MODE_LINE.sub(lambda m: m.group(1) + text, s, count=1)
        else:  # under Profile, else under Status, else under the title
            for anchor in (r"(?m)^(- Profile:[^\n]*\n)", r"(?m)^(- Status:[^\n]*\n)", r"\A([^\n]*\n)"):
                if re.search(anchor, s):
                    s = re.sub(anchor, lambda m: m.group(1) + "- Mode: " + text + "\n", s, count=1)
                    break
        write_file(path, s)  # S-1 (D-03)
        return True
    except OSError:
        return False


def range_set(root, task):
    try:
        m = RANGE_LINE.search(read_task(root, task))  # S-1 (round 3): no link followed
    except OSError:
        return False
    return bool(m and m.group(1) and m.group(1).strip())


# item 44, review round 1: a Range written in another form (no bullet, a table row, a numbered line, bold)
RANGE_ANY = re.compile(r"(?im)^[ \t>]*(?:[-*+]|\d+[.)]|\|)?[ \t]*\**range\**[ \t]*\**[ \t]*[:|][ \t|*]*[^\s|*]")


def range_elsewhere(root, task):
    """The line of TASK.md's Mandate section (from its `## Mandate` heading to the next `## ` one) that holds a Range
    with a value in a form RANGE_LINE does not read; None when there is none. A fenced example counts too: a switch
    refused by mistake is the safe side (review round 3)."""
    try:
        lines = read_task(root, task).splitlines()  # S-1 (round 3): no link followed
    except OSError:
        return None
    inside = False
    for line in lines:
        if line.startswith("## "):
            inside = bool(re.match(r"##[ \t]+Mandate\b", line))
            continue
        if inside and RANGE_ANY.match(line):
            return line.strip()
    return None


def set_range(root, task, text):
    """Set the mandate's `- Range:` line in TASK.md to the owner's Mandate answer (added under the Mandate heading,
    or as a new Mandate section, when missing). Returns the old value ("" when none); raises OSError."""
    path = task_file(root, task)
    s = read_task(root, task)  # S-1 (round 3): no link followed
    old = RANGE_LINE.search(s)
    if old:
        s = RANGE_SUB.sub(lambda m: m.group(1).rstrip(" \t") + (" " + text if text else ""), s, count=1)
    elif re.search(r"(?m)^##[ \t]+Mandate[^\n]*\n", s):
        s = re.sub(r"(?m)^(##[ \t]+Mandate[^\n]*\n)", lambda m: m.group(1) + "- Range: " + text + "\n", s, count=1)
    else:
        s = s.rstrip("\n") + "\n\n## Mandate (autonomous and unattended runs only)\n- Range: " + text + "\n"
    write_file(path, s)  # S-1 (D-03)
    return (old.group(1) or "").strip() if old else ""


def mandate_text(answer):
    """The owner's Mandate answer as one line for TASK.md: " (Recommended)" dropped, spaces folded, at most 500
    characters; None when it is empty or not text."""
    if not isinstance(answer, str):
        return None
    t = " ".join(re.sub(r"\s*\(Recommended\)\s*$", "", answer.strip()).split())[:500]
    return t or None


# a typed Mandate answer counts only when it names a range: "units 1-4", "unit 3", "all units", "the whole task"
# (item 41, F-25); a question ("?", or a question word first) or a "no"/"not" before the range is no range
NAMES_RANGE = re.compile(r"(?i)\bunits?[ \t]*\d|\ball[ \t]+units\b|\b(?:whole|entire|full)[ \t]+task\b")
# "do", "will" and "may" are left out: "Do units 1-4" is an order (a question with them has its "?")
ASKS = re.compile(r"(?i)^\W*(?:what|why|how|which|who|when|where|can|could|should|would|shall|does|did|is|are|"
                  r"was|must)\b")
# phone keyboards type ’ for the apostrophe
NEGATES_RANGE = re.compile(r"(?i)\b(?:no|not|never|without|cannot|(?:do|does|did|wo|ca|should|would|could|is|are|was|"
                           r"were|must|need)n['’]?t)\b[^·,;]*\b(?:units?|task)\b")


def mandate_is_range(question, answer):
    """The owner's Mandate answer is one of the question's offered labels, or typed text that names a range and
    neither asks nor negates it."""
    text = mandate_text(answer)
    if text is None:
        return False
    offered = {mandate_text(o.get("label")) for o in (question.get("options") or []) if isinstance(o, dict)}
    return text in offered or ("?" not in text and not ASKS.search(text) and not NEGATES_RANGE.search(text)
                               and bool(NAMES_RANGE.search(text)))


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


WRITTEN = []  # the gate lines this process wrote: the hook records a click only once (item 43)


def gate_line(root, task, text):
    """Append a gate line to the task's DECISIONS.md (best effort: the switch files are what counts). The time is
    the clock's, never typed (item 43, rule M-06)."""
    try:
        path = safe_task_path(root, task, "DECISIONS.md")  # S-1 (D-03): no linked folder or file
        # opened without following a link, appended through that one descriptor
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        try:
            st = os.fstat(fd)
            # a file that does not end with a newline: start a line of its own
            ends_open = st.st_size > 0 and os.pread(fd, 1, st.st_size - 1) != b"\n"
            # review round 6: a name git gave that is not UTF-8 (a lone surrogate) is written as an escape, no crash
            os.write(fd, ("%s- %s %s\n" % ("\n" if ends_open else "", now(), " ".join(text.split()))).encode(
                "utf-8", "backslashreplace"))
        finally:
            os.close(fd)
        WRITTEN.append(text)
    except (OSError, ValueError):  # review round 6: a line that cannot be written is left out, never a crash
        pass


def agent_gate(root, text, dry=False):
    """`devproc gate "<text>"`: a gate line the agent writes (an auto-taken gate, a commit, a note), with the
    clock's time; it says it is the agent's. The check below only keeps a slip from looking like the owner's click:
    the agent can edit DECISIONS.md anyway, so it is no tamper guard (item 43)."""
    task = open_task(root)
    t = one_line(text, 500)
    if not t:
        raise Refused("the gate text is empty")
    if re.search(r"(?i)recorded\s*by\s*the\s*hook|the\s*owner['’]s\s*(?:\S+\s+)?answer", t):
        raise Refused("a gate line the agent writes cannot read as the owner's answer recorded by the hook")
    if dry:
        return "devproc: would write to task %s's DECISIONS.md: %s (written by the agent: devproc gate)" % (task, t)
    before = len(WRITTEN)
    gate_line(root, task, "%s (written by the agent: devproc gate)" % t)
    if len(WRITTEN) == before:
        raise Refused("DECISIONS.md of task %s could not be written" % task)
    return "devproc: gate line written to task %s's DECISIONS.md" % task


def one_line(text, limit):
    t = " ".join(str(text).split())
    return t[:limit] + ("..." if len(t) > limit else "")


def click_line(q, answer):
    """The gate line for one answered question (item 43, D-01): its header, the answer quoted (a typed one says so)
    and the question's last line, which is the question itself in devproc's prompt format."""
    labels = {re.sub(r"\s*\(Recommended\)\s*$", "", o.get("label") or "").strip()
              for o in (q.get("options") or []) if isinstance(o, dict)}
    picked = re.sub(r"\s*\(Recommended\)\s*$", "", answer.strip())
    # a multiSelect answer is the picked labels joined with ", "
    parts = [re.sub(r"\s*\(Recommended\)\s*$", "", p.strip()) for p in picked.split(", ")]
    offered = picked in labels or (bool(q.get("multiSelect")) and all(p in labels for p in parts))
    lines = [ln for ln in str(q.get("question") or "").splitlines() if ln.strip()]
    asked = one_line(lines[-1], 160) if lines else ""
    return "%s: %s%s (asked: %s; the owner's answer, recorded by the hook)" % (
        one_line(q.get("header") or "question", 40), "" if offered else "typed: ",
        json.dumps(one_line(answer, 200), ensure_ascii=False), asked)


def record_clicks(root, questions, answers):
    """Write a gate line for each answered question while a task is open (item 43, D-01). Returns how many."""
    try:
        task = open_task(root)
    except Refused:
        return 0
    n = 0
    for q in questions:
        a = answers.get(q.get("question")) if isinstance(q, dict) else None
        if isinstance(a, str) and a.strip():
            gate_line(root, task, click_line(q, a))
            n += 1
    return n


def set_mode(root, mode, cwd, by):
    """Switch the current, open task to mode (step-gated, autonomous, unattended); returns the note for the agent.
    Raises Refused."""
    task = open_task(root)
    if mode != "step-gated":  # S-1 (review round 4): no switch on a TASK.md the hook may not read (a link, a pipe)
        try:
            read_task(root, task)
        except OSError as e:
            raise Refused("TASK.md of task %s cannot be read safely (%s): it must be a regular file in the task's own "
                          "folder, not a link" % (task, e.strerror or e))
    if mode == "autonomous" and not range_set(root, task):
        raise Refused("TASK.md's mandate has no Range yet: ask the Mode question again, alone (the whole task) or "
                      "together with a Mandate question (header Mandate) in the same prompt")
    if mode == "unattended":
        m = switch_on(root, by, cwd)
        remove(root, AUTONOMOUS)
    elif mode == "autonomous":
        write_json(os.path.join(root, AUTONOMOUS), {"task": task, "by": by, "at": now()})  # S-1 (D-03)
        remove(root, MANDATE)
    else:
        remove(root, MANDATE)
        remove(root, AUTONOMOUS)
    remove(root, PAUSED)
    # review round 1 of item 33: a Mode line that could not be written would make the Stop hook report a lost switch
    warn = "" if set_mode_line(root, task, "%s  (set by the owner's Mode answer at %s)" % (mode, now())) else (
        LINE_WARN % (task, mode))
    gate_line(root, task, "mode: \"%s\" (the owner's Mode answer, recorded by the hook)"
              % next(k for k, v in LABELS.items() if v == mode))
    if mode == "unattended":
        return ("devproc: unattended mode is on for task %s, branch %s. Switch to that branch first (git switch -c "
                "%s), then run the whole task without asking for each step: take the Recommended option for questions "
                "and decisions and record them as auto-taken; still stop on the hard stops (security finding, shared "
                "or production DB write, deploy or tracker Done, environment failure). Commit only after a clean "
                "/devproc:verify made after your last change (the guard refuses otherwise). At the end, push and "
                "open the pull request with `devproc ship --title T --body-file F` (with --merge [--release V --notes "
                "N] when the mandate's Range names merge and release): one ask to the owner; everything "
                "else asks as before, and leaks are still denied. Changing git's config or hooks ends the mandate. If "
                "something feels wrong, run `devproc pause \"<reason>\"` and tell the owner. The owner changes the mode "
                "with /devproc:mode." % (m["task"], m["branch"], m["branch"])) + warn
    if mode == "autonomous":
        return ("devproc: autonomous mode is on for task %s, under the mandate in TASK.md: the step gates it covers are "
                "not asked; questions, decisions and the stop list still ask. If something feels wrong, run "
                "`devproc pause \"<reason>\"` and tell the owner. The owner changes the mode with /devproc:mode."
                % task) + warn
    return "devproc: task %s is step-gated: every step, question and decision asks the owner." % task + warn


def pause(root, reason):
    """Switch the current task down to step-gated (never up), recording why and the previous mode."""
    if not reason.strip():
        raise Refused("give the reason: devproc pause \"<reason>\"")
    task = open_task(root)
    previous = switched_mode(root, task)  # a file left from another task is not this task's mode
    previous = None if previous == "step-gated" else previous
    lost = lost_switch(root, task)
    from_lost = previous is None and lost is not None
    if from_lost:  # item 33 (D-01): the switch is gone, TASK.md still names the mode: record that
        # mode as the previous one, so the Mode question offers it first, and set the Mode line to what runs
        previous = lost[0]
        reason = "the %s switch file was lost (TASK.md still said %s); %s" % (previous, previous, reason)
    elif previous is None:
        return "devproc: task %s is already step-gated; nothing to pause" % task
    remove(root, MANDATE)
    remove(root, AUTONOMOUS)
    write_json(os.path.join(root, PAUSED), {"task": task, "previous": previous,  # S-1 (D-03)
                                            "reason": " ".join(reason.split())[:500], "at": now()})
    warn = "" if set_mode_line(root, task, "step-gated  (paused by the agent at %s, was %s)" % (now(), previous)) else (
        LINE_WARN % (task, "step-gated"))
    gate_line(root, task, "paused by the agent (was %s): %s (written by the agent: devproc pause)"
              % (previous, " ".join(reason.split())[:500]))
    return ("devproc: task %s paused: %s mode is off%s, every step now asks the owner. Tell the owner why. Once the "
            "issue is settled, ask the Mode question once (header Mode, the three labels, \"%s\" first and marked "
            "Recommended; \"Step-gated (devproc)\" means stay step-gated); "
            "only the owner's pick switches it back.%s" % (
                task, previous, " (its switch file was already lost: TASK.md's Mode line now says so)"
                if from_lost else "", next(k for k, v in LABELS.items() if v == previous), warn))


def full_ref(cwd, name):
    """refs/heads/<name> or refs/tags/<name> for a ref a push names (or the full name itself); None when it is
    neither, both, or not a plain name. The guard resolves a push's refs the same way."""
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9._/-]*$", name) or ".." in name or name.endswith((".lock", "/")):
        return None
    if name.startswith("refs/"):
        names = [name] if name.startswith(("refs/heads/", "refs/tags/")) else []
    else:
        names = ["refs/heads/" + name, "refs/tags/" + name]
    found = [n for n in names if git(cwd, "rev-parse", "--verify", "-q", n)]
    return found[0] if len(found) == 1 else None


def push_pass(root, cwd, question):
    """Record the owner's Push click as a one-time pass for exactly the push the question's line names; returns
    the note for the agent. Raises Refused."""
    task = open_task(root)
    lines = PUSH_LINE.findall(question)
    nexts = COMMIT_PUSH_LINE.findall(question)
    if len(lines) + len(nexts) != 1:
        raise Refused("the Push question must carry exactly one line `devproc push: <remote> <ref>=<sha> ...` or "
                      "`devproc commit+push: <remote> <branch> tree=<sha> parent=<sha> [tag=<name> "
                      "[notes=<sha256 or run/file>]]`")
    nxt = None
    tag = notes = notes_file = None
    if nexts:  # item 35: the commit not made yet; its tree (the staged files) and its parent (the branch now)
        remote, branch, tree, parent, tag, notes = nexts[0]
        tag, notes = tag or None, notes or None
        full = full_ref(cwd, branch)
        if full != "refs/heads/" + branch or git(cwd, "symbolic-ref", "--quiet", "HEAD") != full:
            raise Refused("%s is not the branch checked out here" % branch)
        parent_now = git(cwd, "rev-parse", "--verify", "-q", full)
        if not same_id(parent, parent_now):
            raise Refused("%s is not at %s now" % (branch, parent[:12]))
        tree_now = git(cwd, "write-tree")
        if not same_id(tree, tree_now):
            raise Refused("the staged files are not the tree %s the question names" % tree[:12])
        nxt = {"ref": full, "tree": tree_now, "parent": parent_now}  # item 51: the full ids, read at the click
        if notes and notes.startswith("run/"):  # item 51 (D-01): the notes file named, hashed now
            notes_file, notes = notes, run_file_sha256(root, task, notes)
        if tag:  # item 49: a new tag, made on the new commit after the click, pushed with the branch
            if tag.endswith(".lock") or ".." in tag or git(cwd, "check-ref-format", "refs/tags/" + tag) is None:
                raise Refused("%s is not a tag name git takes" % tag)
            if not re.fullmatch(r"v[0-9][A-Za-z0-9._-]*", tag):  # review round 1: never HEAD, @ or a branch's name
                raise Refused("%s is not a release tag: give it as v<version>, such as v1.2.3" % tag)
            if (git(cwd, "rev-parse", "--verify", "-q", "refs/tags/" + tag) is not None
                    or git(cwd, "rev-parse", "--verify", "-q", "refs/heads/" + tag) is not None):
                raise Refused("%s exists here already: the tag is made after the click, on the new commit" % tag)
            nxt["tag"] = "refs/tags/" + tag
        lines = [(remote, "")]
    remote, rest = lines[0]
    refs, names = {}, ([nexts[0][1]] + ([tag] if tag else []) if nexts else [])
    for item in rest.split():
        name, sha = item.split("=")
        full = full_ref(cwd, name)
        if full is None:
            raise Refused("%s is not exactly one branch or tag here" % name)
        if full in refs:
            raise Refused("%s is named twice" % name)
        sha_now = git(cwd, "rev-parse", "--verify", "-q", full)
        if not same_id(sha, sha_now):
            raise Refused("%s is not at %s now" % (name, sha[:12]))
        refs[full] = sha_now  # item 51: the full id, read at the click
        names.append(name)
    urls = git(cwd, "remote", "get-url", "--push", "--all", remote)
    if not urls:
        raise Refused("there is no remote %s here" % remote)
    # settings that send a push elsewhere or send more than the line names (review round 1, S3): a pass is not
    # given; the push asks as before
    steer = (r"^(remote\.%s\.(push|pushurl|mirror|receivepack)|url\..*\.pushinsteadof"
             r"|push\.(followtags|recursesubmodules|pushoption)|submodule\.recurse)$" % remote.replace(".", r"\."))
    r = subprocess.run(["git", "-C", cwd, "config", "--name-only", "--get-regexp", steer], capture_output=True,
                       text=True, timeout=20, env=clean_env())
    if r.returncode not in (0, 1):  # 1 = no such setting; anything else: git could not tell, so no pass
        raise Refused("git could not read its settings (exit %d)" % r.returncode)
    found = r.stdout.split("\n") if r.returncode == 0 else []
    if found:
        raise Refused("git settings change where or what this push sends (%s)"
                      % ", ".join(sorted(set(k for k in found if k))))
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        raise Refused("this is not a git repository")
    p = {"task": task, "repo": os.path.realpath(common), "remote": remote, "pushurls": urls.splitlines(),
         "refs": refs, "fingerprint": fingerprint(cwd), "at": now(), "expires": int(time.time()) + PASS_SECONDS,
         "question": hashlib.sha256(question.encode()).hexdigest()}
    if nxt:
        p["next"] = nxt
    if notes:  # item 49 (D-01): the release of that tag, with exactly that notes file, once; written before the push
        # pass, so a failed write here leaves no push pass (review round 1); a failed push pass write removes it
        # again below (review round 3), so no release pass outlives the note that says no pass was recorded
        r = {"task": task, "repo": p["repo"], "remote": remote, "tag": tag, "notes": notes, "tree": nxt["tree"],
             "parent": nxt["parent"], "fingerprint": p["fingerprint"], "at": p["at"], "expires": p["expires"],
             "question": p["question"]}
        write_json(os.path.join(root, RELEASEPASS), r)  # S-1 (D-03)
    path = os.path.join(root, PUSHPASS)
    try:
        write_json(path, p)  # S-1 (D-03)
    except OSError:
        if notes:
            remove(root, RELEASEPASS)  # no release pass without its push pass; if this fails too, the error says so
        raise
    cmd = "git push %s %s" % (remote, " ".join(names))
    # printed without a user:token@ part (review round 3): DECISIONS.md and the note must not carry credentials
    to = ", ".join(re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/@]*@", r"\1", u) for u in urls.splitlines())
    if nxt and tag:
        what = ("%s, whose sha256 is %s" % (task_path(task, notes_file), notes[:12]) if notes_file
                else "the notes file whose sha256 is %s" % notes[:12]) if notes else ""
        rel = (" Then run exactly `gh release create %s --verify-tag --notes-file FILE` (FILE: %s), from the "
               "project's root, as its own command: the guard lets that one release through once, without a second "
               "ask." % (tag, what)) if notes else ""
        gate_line(root, task, "commit+push: \"%s\" for one commit of tree %s on %s, the tag %s on it, then `%s` to %s%s "
                  "(the owner's Push answer, recorded by the hook; one push%s, %d minutes)"
                  % (PUSH_LABEL, nxt["tree"][:12], nxt["parent"][:12], tag, cmd, to,
                     ", then `gh release create %s` with notes sha256 %s" % (tag, notes[:12]) if notes else "",
                     " and one release" if notes else "", PASS_SECONDS // 60))
        return ("devproc: commit + tag + push pass recorded. Commit the staged files now as one commit (git commit, "
                "nothing else staged or amended), make the annotated tag on it (`git tag -a %s -m <message> HEAD`), "
                "then run exactly `%s`, which goes to %s, as its own command within %d minutes: the guard lets that "
                "one push through once if the commit has exactly the staged tree and the branch's commit now as its "
                "only parent, and %s is an annotated tag on that commit (the leak scan still runs).%s Tell the owner "
                "where it went." % (tag, cmd, to, PASS_SECONDS // 60, tag, rel))
    if nxt:
        gate_line(root, task, "commit+push: \"%s\" for one commit of tree %s on %s, then `%s` to %s (the owner's "
                  "Push answer, recorded by the hook; one push, %d minutes)"
                  % (PUSH_LABEL, nxt["tree"][:12], nxt["parent"][:12], cmd, to, PASS_SECONDS // 60))
        return ("devproc: commit + push pass recorded. Commit the staged files now as one commit (git commit, "
                "nothing else staged or amended), then run exactly `%s`, which goes to %s, as its own command within "
                "%d minutes: the guard lets that one push through once if the pushed commit has exactly the staged "
                "tree and the branch's commit now as its only parent (the leak scan still runs). Tell the owner "
                "where it went." % (cmd, to, PASS_SECONDS // 60))
    gate_line(root, task, "push: \"%s\" for `%s` to %s (the owner's Push answer, recorded by the hook; one push, %d "
              "minutes)" % (PUSH_LABEL, cmd, to, PASS_SECONDS // 60))
    return ("devproc: push pass recorded for `%s`, which goes to %s. Run exactly that as its own command within %d "
            "minutes: the guard lets that one push through once, without a second ask (the leak scan still runs). "
            "Any other push, or a commit made in between, asks as before. Tell the owner where it went."
            % (cmd, to, PASS_SECONDS // 60))


def push_note(root, cwd, pushes):
    """The note for the Push questions in one choice prompt. Every Push answer first removes a pass the owner gave
    before (the latest answer is the one that counts); then exactly one "Push (devproc)" pick gets a new pass."""
    picked = [q for q, a in pushes
              if isinstance(a, str) and re.sub(r"\s*\(Recommended\)\s*$", "", a.strip()) == PUSH_LABEL]
    try:
        gone = remove(root, PUSHPASS)
        gone = remove(root, RELEASEPASS) or gone  # item 49: a release pass goes with the push pass it came with
    except OSError as e:
        return ("devproc: the earlier push pass could not be removed (%s): no push pass recorded. Tell the owner."
                % e)
    if len(pushes) != 1 or len(picked) != 1:
        return ("devproc: the Push answer was not \"%s\", so no push pass was recorded%s; a push asks as before."
                % (PUSH_LABEL, " and the earlier one was removed" if gone else ""))
    try:
        return push_pass(root, cwd, picked[0].get("question") or "")
    except Refused as e:
        return "devproc: no push pass recorded: %s. A push asks as before." % e
    except OSError as e:
        return "devproc: no push pass recorded: a file could not be written (%s). A push asks as before." % e
    except Exception as e:  # a git timeout or the like: no pass, and the Mode answer is still handled
        return "devproc: no push pass recorded (%s: %s). A push asks as before." % (type(e).__name__, e)


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def same_id(given, now):
    """item 51 (D-01): a git id the question names (GIT_ID: in full, or its first 12 characters) is the id read
    now."""
    return isinstance(now, str) and now.startswith(given)


def task_path(task, rel):
    """A path in the task's folder, from the project's root."""
    return "/".join((".claude", "devproc", "tasks", task, rel))


def run_file_sha256(root, task, rel):
    """item 51 (D-01): the sha256 of the file a question names as run/<path>: a regular file in the open task's run/
    folder, no link on the way, at most 2 MiB, read at the click. Raises Refused."""
    # rel is RUN_FILE: run/ and a name. The path is built from the project's real root without resolving anything
    # below it, so the realpath compare refuses "..", "." and a link anywhere from .claude/ down, run/ itself
    # included (review round 1)
    path = os.path.join(os.path.realpath(root), ".claude", "devproc", "tasks", task, *rel.split("/"))
    if os.path.realpath(path) != path:
        raise Refused("%s is not a file in the task's run/ folder" % rel)
    # opened without following a link and without blocking on a FIFO; the checks read the open file (review round 1)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Refused("%s is not a file in the task's run/ folder" % rel)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > RUN_FILE_MAX:
            raise Refused("%s is not a regular file of at most 2 MiB" % rel)
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def task_baseline(root, task):
    """The commit of the task's first baseline (line 2 of the oldest run/baseline-*.meta: the bare id, or
    `head: <id>`), or None."""
    rdir = os.path.join(os.path.dirname(task_file(root, task)), "run")
    try:
        metas = sorted((os.path.getmtime(os.path.join(rdir, n)), n) for n in os.listdir(rdir)
                       if n.startswith("baseline-") and n.endswith(".meta"))
    except OSError:
        return None
    for _, n in metas:
        try:  # review round 3: never through a link, never blocked by a FIFO
            fd = os.open(os.path.join(rdir, n), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                lines = os.read(fd, 4096).decode("utf-8", "replace").splitlines()
            finally:
                os.close(fd)
        except OSError:
            continue
        # item 63 (0.2.41, F-61): line 2 is the bare commit id, or `head: <id>` (an agent wrote that form in 0.2.40's own task)
        m = re.fullmatch(r"(?:head:[ \t]*)?([0-9a-f]{40})", lines[1].strip()) if len(lines) > 1 else None
        if m:
            return m.group(1)
    return None


def end_with_prompt(root):
    """item 68 (0.2.45, D-01): False only when config.json sets "endWithPrompt" to the JSON value false (the owner's
    switch, per project); a missing key, true, any other value or an unreadable file keeps the rule on."""
    try:
        with open(os.path.join(root, ".claude", "devproc", "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return True
    return not (isinstance(cfg, dict) and cfg.get("endWithPrompt") is False)


def done_command_set(root):
    """True when config.json's tracker block has a doneCommand list (tracker.py checks its words)."""
    try:
        with open(os.path.join(root, ".claude", "devproc", "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return False
    t = cfg.get("tracker") if isinstance(cfg, dict) else None
    return isinstance(t, dict) and isinstance(t.get("doneCommand"), list) and bool(t["doneCommand"])


def shipped(root, task):
    """item 42 (D-01, D-03): (True, "") when the task's work is in a pushed release, read from origin itself at the
    click (`git ls-remote` on the URL `git push` uses): no tracked file is changed, HEAD is a commit after the task's
    baseline, origin's default branch (the branch origin's HEAD names; main, else master, only when origin names
    none) is at HEAD, and, when origin has `v*` tags, one of them is at HEAD (D-07: exact match, no history walk);
    else (False, what is missing). No network, a slow origin, no origin URL or an origin folder inside the project:
    not shipped, and the reason says so. Every git call shares one 20 s budget (review round 3), so the hook ends
    inside its 30 s and says why. Limit (D-07): an origin the agent points at a repository of its own outside the
    project counts."""
    deadline = time.time() + 20
    env = dict(clean_env(), GIT_TERMINAL_PROMPT="0")

    def g(*args, cap=None):  # one git call within the time left (cap: at most that many seconds)
        left = deadline - time.time()
        if left <= 0.5:
            raise subprocess.TimeoutExpired("git", 0)
        # review round 5: a ref or path that is not UTF-8 is kept as escapes, never a crash with no note
        return subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True,
                              errors="surrogateescape", timeout=min(left, cap or left), env=env)
    try:
        return _shipped(root, task, g)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return False, "git did not answer in time, or could not run (%s)" % e.__class__.__name__


def _shipped(root, task, g):
    head = g("rev-parse", "--verify", "-q", "HEAD^{commit}").stdout.strip()
    if not head:
        return False, "the project has no commit"
    if g("status", "--porcelain", "--untracked-files=no").stdout.strip():  # review round 2: work not committed
        return False, "tracked files have changes that are not committed"
    start = task_baseline(root, task)
    if not start:
        return False, "the task has no baseline .meta with its start commit"
    if start == head:  # D-07: a plain compare; history walks follow replace refs and grafts made in this clone
        return False, "HEAD %s holds no commit of the task (its baseline is %s)" % (head[:12], start[:12])
    url = g("remote", "get-url", "--push", "origin").stdout.strip()
    if not url:
        return False, "there is no origin remote"
    # review round 3: the URL as ls-remote will read it (insteadOf applied), then a local path checked; a URL that
    # starts with - is never passed on as an option (get-url cannot read it, so `real` keeps it and it is refused)
    real = g("ls-remote", "--get-url", url).stdout.strip() or url
    if url.startswith("-") or real.startswith("-"):
        return False, "origin's URL starts with -"
    # review rounds 4-8: git decodes %xx, then drops a host part (file://x/..., file://[..]...) before it reads the
    # path; rather than copy that parsing, only a plain file:///<path> is read, and any other file:// URL is no release
    if real.startswith("file://"):
        local = real[len("file://"):]
        if not local.startswith("/") or "%" in local or "[" in local:
            return False, "origin's file:// URL is not a plain file:///<path> (a host part, %xx or [ ])"
    else:
        local = None if "://" in real or re.match(r"[^/]*:", real) else real
    if local is not None:  # a folder made inside the project is no release
        path = os.path.realpath(os.path.join(root, local))  # a leading // is folded to / (case ds29)
        if path == os.path.realpath(root) or path.startswith(os.path.realpath(root) + os.sep):
            return False, "origin is a folder inside the project"
    try:  # at most 10 s of the budget for the network
        r = g("ls-remote", "--symref", url, "HEAD", "refs/heads/*", "refs/tags/v*", cap=10)
    except subprocess.TimeoutExpired:
        return False, "origin could not be read (no answer in time)"
    if r.returncode != 0:
        return False, "origin could not be read (git ls-remote: exit %d)" % r.returncode
    refs, default = {}, None
    for line in r.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if sha.startswith("ref: ") and ref == "HEAD":
            default = sha[len("ref: "):].strip()
        elif ref:
            refs[ref] = sha
    # review round 2: a HEAD origin names counts alone, even unborn; main or master only when it names none
    base = next((b for b in ((default,) if default else ("refs/heads/main", "refs/heads/master")) if b in refs), None)
    if not base:
        return False, "origin has no default branch (its HEAD, main or master)"

    # D-07: exact match, read from origin alone: its default branch is at HEAD, and when it has v* tags, one of
    # them is at HEAD (an annotated tag's commit is its peeled line, refs/tags/v1^{}; a light tag's its own line)
    if refs[base] != head:
        return False, "origin's %s is at %s, not at HEAD %s (push it first)" % (base[len("refs/heads/"):],
                                                                         refs[base][:12], head[:12])
    # review round 5: ls-remote's pattern matches the end of a name (refs/tags/x/refs/tags/v9), so keep v* alone
    tags = {ref[:-3] if ref.endswith("^{}") else ref for ref in refs if ref.startswith("refs/tags/v")}
    if tags and head not in {refs.get(t + "^{}", refs.get(t)) for t in tags}:
        return False, "no v* release tag on origin is at HEAD %s (tag and push the release first)" % head[:12]
    return True, ""


def close_task(root, task):
    """item 36 (D-01): the owner's close click closes the task: the CLOSED record (task -> time and HEAD), which the
    guard reads to free CURRENT, then TASK.md's Status line. Returns the Status text; raises OSError."""
    head = git(root, "rev-parse", "--verify", "-q", "HEAD^{commit}") or "no-commit"
    path = os.path.join(root, CLOSED)
    record = {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                with os.fdopen(fd, encoding="utf-8") as f:
                    fd = None
                    data = json.load(f)
                record = data if isinstance(data, dict) else {}
        finally:
            if fd is not None:
                os.close(fd)
    except (OSError, ValueError):
        record = {}  # none yet, or unreadable: written new (S-1: never through a link)
    at = now()
    record[task] = {"at": at, "head": head}
    write_json(path, record)
    text = "closed %s at %s" % (at, head[:12])
    tpath = task_file(root, task)
    s = read_task(root, task)
    if STATUS_LINE.search(s):
        s = STATUS_LINE.sub(lambda m: m.group(1) + text, s, count=1)
    else:  # under Ticket, else under the title (a last line with no newline gets one first)
        if s and not s.endswith("\n"):
            s += "\n"
        for anchor in (r"(?m)^(- Ticket:[^\n]*\n)", r"\A([^\n]*\n)"):
            if re.search(anchor, s):
                s = re.sub(anchor, lambda m: m.group(1) + "- Status: " + text + "\n", s, count=1)
                break
        else:  # an empty TASK.md
            s = "- Status: " + text + "\n"
    try:
        write_file(tpath, s)
    except OSError as e:  # review round 1: the record already frees CURRENT; say what was and was not written
        raise OSError("the CLOSED record names the task, but its Status line could not be written (%s)" % e)
    return text


def post_pass(root, question, label=POST_LABEL):
    """Record the owner's Post click as a one-time pass for exactly the tracker posts the question's lines name (one
    line per item, or per list of items that share the file (item 71): the id and the file's sha256, `done` when the
    item is to be set Done); returns the note for the agent. With a close label the click also closes the task (item
    36); with the Done label each `done` item whose task shipped is set Done in its post's write (item 42). Raises
    Refused."""
    task = open_task(root)
    lines = [(item, sha, rel, done) for ids, sha, rel, done in POST_LINE.findall(question) for item in post_ids(ids)]
    if not lines:
        raise Refused("the Post question must carry one line per item, `devproc post: <id> sha256=<the file's sha256>` "
                      "or `devproc post: <id> file=run/<path>`, with ` done` after it for an item to set Done (items "
                      "that share the file may share a line: `devproc post: 3,27-30 file=run/<path>`)")
    if len(POST_START.findall(question)) != len(POST_LINE.findall(question)):
        raise Refused("a `devproc post:` in the Post question is not a line the hook can read (each must start its own "
                      "line, with no empty part in its list and a sha256= or file=): no item is passed")
    if len({ln[0] for ln in lines}) != len(lines):
        raise Refused("the Post question names an item twice")
    if len(lines) > POST_IDS_MAX:
        raise Refused("the Post question names %d items, more than %d" % (len(lines), POST_IDS_MAX))
    wants_done = [ln[0] for ln in lines if ln[3]]
    if wants_done and label != POST_CLOSE_DONE_LABEL:
        raise Refused("a line says `done`, but the answer was not \"%s\"" % POST_CLOSE_DONE_LABEL)
    if label == POST_CLOSE_DONE_LABEL and not wants_done:
        raise Refused("the answer was \"%s\", but no line says `done`" % POST_CLOSE_DONE_LABEL)
    ok, why = shipped(root, task) if wants_done else (False, "")
    if ok and not done_command_set(root):  # review round 2: a --done the tracker cannot run is no Done
        ok, why = False, "the tracker setting doneCommand is not set in config.json"
    posts = []
    for item, sha, rel, done in lines:
        if rel:  # item 51 (D-01): the file named in the task's run/ folder, hashed now
            sha = run_file_sha256(root, task, rel)
        posts.append({"id": item, "sha256": sha, "done": bool(done) and ok, "file": rel})
    closes = label in (POST_CLOSE_LABEL, POST_CLOSE_DONE_LABEL)
    config = os.path.join(root, ".claude", "devproc", "config.json")
    p = {"task": task, "posts": [{k: e[k] for k in ("id", "sha256", "done")} for e in posts],
         "config": file_sha256(config), "at": now(), "expires": int(time.time()) + PASS_SECONDS,
         "question": hashlib.sha256(question.encode()).hexdigest(), "closes": closes}
    write_json(os.path.join(root, POSTPASS), p)  # S-1 (D-03)
    closed = ""
    if closes:
        try:
            closed = close_task(root, task)
        except (OSError, subprocess.TimeoutExpired) as e:
            closed = "NOT closed: %s" % e
    tracker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker.py")
    cmds = ["`python3 -I %s post %s FILE --sha256 %s%s` (FILE: %s)"
            % (shlex.quote(tracker), e["id"], e["sha256"], " --done" if e["done"] else "",
               task_path(task, e["file"]) if e["file"] else "the file whose sha256 that is") for e in posts]
    gate_line(root, task, "post: \"%s\" for %s (the owner's Post answer, recorded by the hook; one post each, %d "
              "minutes%s%s)" % (label, ", ".join("%s sha256 %s%s" % (e["id"], e["sha256"][:12],
                                                                     " and Done" if e["done"] else "") for e in posts),
                                PASS_SECONDS // 60, "; task %s" % closed if closes else "",
                                "; no Done: %s" % why if wants_done and not ok else ""))
    note = ("devproc: post pass recorded for %s. From the project's root, run exactly %s, each as its own command "
            "within %d minutes: the guard lets each post through once, without a second ask; tracker.py still scans "
            "the text and refuses a file that changed." % (", ".join(e["id"] for e in posts), "; then ".join(cmds),
                                                           PASS_SECONDS // 60))
    if wants_done and not ok:
        note += " No item is set Done: %s; say so in the reply, the items stay as they are." % why
    if closes:
        note += (" The owner's click closed the task (%s; the hook wrote the CLOSED record and the Status line): do "
                 "not set the Status line yourself. If a post fails, say so; the task stays closed." % closed
                 if not closed.startswith("NOT") else " The close did not finish (%s): tell the owner." % closed)
    return note


def close_only(root, answer):
    """item 36 (D-01): the "Mark closed (devproc)" click with no post: the hook closes the task."""
    label = re.sub(r"\s*\(Recommended\)\s*$", "", answer.strip()) if isinstance(answer, str) else None
    if label != CLOSE_LABEL:
        return None
    try:
        task = open_task(root)
        text = close_task(root, task)
    except Refused as e:
        return "devproc: the task was not closed: %s." % e
    except (OSError, subprocess.TimeoutExpired) as e:
        return "devproc: the close did not finish (%s): tell the owner." % e
    gate_line(root, task, "close: \"%s\" (the owner's answer, recorded by the hook; task %s)" % (CLOSE_LABEL, text))
    return ("devproc: the owner's click closed task %s (%s; the hook wrote the CLOSED record and the Status line): do "
            "not set the Status line yourself." % (task, text))


def post_note(root, posts):
    """The note for the Post questions in one choice prompt. Every Post answer first removes an earlier pass; then
    exactly one "Post (devproc)" pick gets a new pass."""
    labels = [re.sub(r"\s*\(Recommended\)\s*$", "", a.strip()) if isinstance(a, str) else None for _, a in posts]
    picked = [(q, lab) for (q, _), lab in zip(posts, labels) if lab in POST_LABELS]
    try:
        gone = remove(root, POSTPASS)
    except OSError as e:
        return "devproc: the earlier post pass could not be removed (%s): no post pass recorded. Tell the owner." % e
    if len(posts) != 1 or len(picked) != 1:
        return ("devproc: the Post answer was not one of %s, so no post pass was recorded%s; a post asks as "
                "before, and the task stays open." % (", ".join('"%s"' % k for k in POST_LABELS),
                                                      " and the earlier one was removed" if gone else ""))
    try:
        return post_pass(root, picked[0][0].get("question") or "", picked[0][1])
    except Refused as e:
        return "devproc: no post pass recorded: %s. A post asks as before." % e
    except OSError as e:
        return "devproc: no post pass recorded: a file could not be read or written (%s). A post asks as before." % e
    except subprocess.TimeoutExpired:  # review round 1: a slow git never ends the hook without a note
        return "devproc: no post pass recorded: git did not answer in time. A post asks as before."


NO_ROOT_NOTE = {  # item 70: why a devproc answer was not recorded, said to the agent (never silence)
    "none": "devproc: this answer was not recorded (no gate line, no switch, pass or close): the session's folder (%s) "
            "is in no devproc project, and CLAUDE_PROJECT_DIR is unset, not an absolute path, or in none either. Run "
            "`cd` back into the project in one plain command, then ask the question again.",
    "git": "devproc: this answer was not recorded (no gate line, no switch, pass or close): git could not tell whether "
           "the folder %s is in a devproc project (git is missing or did not answer in time). Fix that, then ask the "
           "question again."}


def hook_root(ev):
    """item 70: (root, folder, why) for a hook event: the devproc root, the folder its git steps run in, and why there
    is none. The event's cwd first (a folder in another devproc project, such as a linked worktree, keeps its own
    root); when that is in none, as when the session's working folder left the project, CLAUDE_PROJECT_DIR (absolute
    only), the session's project folder, which Claude Code sets for its hooks. why: None when found; "git" when git
    could not tell (missing or slow; never a fall back then, so a folder in another project is never taken for this
    one; the folder is the one git failed on); "none" when neither is in a devproc project."""
    cwd = ev.get("cwd") or os.getcwd()
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    for path in [cwd] + ([project] if project and os.path.isabs(project) else []):
        try:
            root = devproc_root(path)
        except (OSError, subprocess.SubprocessError):
            return None, path, "git"  # review round 2: the note names the folder git could not answer for
        if root is not None:
            return root, path, None
    return None, cwd, "none"


def label_mode(answer):
    """The mode a Mode answer picks: one of LABELS, also with " (Recommended)" after it; else None."""
    if not isinstance(answer, str):
        return None
    return LABELS.get(re.sub(r"\s*\(Recommended\)\s*$", "", answer.strip()))


def hook(raw):
    """PostToolUse on the choice prompt: switch the mode when the owner picked one of LABELS for a "Mode" question;
    record a push pass when the owner picked "Push (devproc)" for a "Push" question."""
    try:
        ev = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(ev, dict) or ev.get("hook_event_name") != "PostToolUse" or ev.get("tool_name") != "AskUserQuestion":
        return 0
    questions = (ev.get("tool_input") or {}).get("questions") or []
    answers = (ev.get("tool_response") or {}).get("answers") or {}
    given = [answers.get(q.get("question")) for q in questions if isinstance(q, dict) and q.get("header") == HEADER]
    pushes = [(q, answers.get(q.get("question"))) for q in questions
              if isinstance(q, dict) and q.get("header") == PUSH_HEADER]
    mandate_qs = [q for q in questions if isinstance(q, dict) and q.get("header") == MANDATE_HEADER]
    mandates = [answers.get(q.get("question")) for q in mandate_qs]
    posts = [(q, answers.get(q.get("question"))) for q in questions
             if isinstance(q, dict) and q.get("header") == POST_HEADER]
    # the lines each kind of question writes itself when its switch or pass is recorded
    closes = [answers.get(q.get("question")) for q in questions
              if isinstance(q, dict) and q.get("header") == CLOSE_HEADER]
    special = {HEADER: ("mode:",), MANDATE_HEADER: ("mandate:",), PUSH_HEADER: ("push:", "commit+push:"),
               POST_HEADER: ("post:",), CLOSE_HEADER: ("close:",)}
    root, cwd, why = hook_root(ev)  # this runs on every choice prompt now: git missing or slow never breaks one
    if root is None:
        if given or pushes or mandates or posts or closes:  # item 70: a question devproc reads is never lost silently
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                     "additionalContext": NO_ROOT_NOTE[why] % cwd}}))
        return 0
    # item 43 (D-01): every other answered question gets its gate line, with the clock's time
    record_clicks(root, [q for q in questions if isinstance(q, dict) and q.get("header") not in special], answers)
    if not given and not pushes and not mandates and not posts and not closes:
        return 0
    before = len(WRITTEN)
    picked = [label_mode(a) for a in given if label_mode(a)]
    if not given:
        note = ("devproc: a Mandate answer counts only with the Mode question in the same prompt: nothing was "
                "recorded." if mandates else None)
    elif len(picked) != 1 or len(given) != 1:
        note = ("devproc: the Mode answer was not one of %s, so the mode is unchanged. Ask the Mode question again "
                "if the owner wants another mode." % ", ".join('"%s"' % k for k in LABELS))
    elif mandates and picked[0] != "step-gated" and (len(mandates) != 1 or mandate_text(mandates[0]) is None):
        note = ("devproc: could not switch to %s mode: the prompt needs exactly one answered Mandate question. The "
                "mode is unchanged." % picked[0])
    elif mandates and picked[0] != "step-gated" and not mandate_is_range(mandate_qs[0], mandates[0]):
        # item 41 (F-25): a typed question or remark is not a range; it never becomes the Range line
        note = ("devproc: could not switch to %s mode: the Mandate answer is neither an offered set nor a range of "
                "units or the task (it reads: %s). The mode is unchanged: answer the owner, then ask the pair again."
                % (picked[0], json.dumps(mandate_text(mandates[0])[:120])))
    else:
        old, default = None, False
        try:
            if mandates and picked[0] != "step-gated":  # the mandate first, so the switch below sees the Range
                task = open_task(root)
                text = mandate_text(mandates[0])
                old = set_range(root, task, "%s  (the owner's Mandate answer at %s)" % (text, now()))
            elif picked[0] != "step-gated" and len([q for q in questions if isinstance(q, dict)]) == 1:
                # item 44 (D-01): a Mode question asked alone means the whole task, but only when no Range is set:
                # a Range the owner gave earlier is kept. D-02: it never names merge or release. With any other
                # question in the prompt (a range under another header, a Post) no default is written.
                task = open_task(root)
                if not range_set(root, task):
                    odd = range_elsewhere(root, task)
                    if odd:  # review round 1: a Range the hook cannot read is still the owner's
                        raise Refused("TASK.md's Mandate section names a Range in a form the hook does not read (%s); "
                                      "ask the owner, write their range as `- Range: <range>`, then ask the Mode "
                                      "question again" % json.dumps(odd[:120], ensure_ascii=False))
                    text, default = DEFAULT_RANGE, True
                    old = set_range(root, task, "%s  (the default for the owner's Mode answer with no Mandate "
                                                "question, at %s)" % (text, now()))
            try:
                note = set_mode(root, picked[0], cwd, "the owner's choice prompt")
            except (Refused, OSError):  # review round 1: a switch that failed leaves the Range as it was
                if old is not None:
                    set_range(root, task, old)
                raise
            if default:
                gate_line(root, task, "mandate: \"%s\" (the default: the owner's Mode answer came with no Mandate "
                                      "question, recorded by the hook)" % text)
                note += (" The Range was empty, so it is now the default: %s (merge and release are never in it: "
                         "ask the Mandate question for those)." % text)
            elif old is not None:
                gate_line(root, task, "mandate: \"%s\" (the owner's Mandate answer, recorded by the hook%s)"
                          % (text, "; was: %s" % old if old else ""))
        except Refused as e:
            note = "devproc: could not switch to %s mode: %s. The mode is unchanged." % (picked[0], e)
        except OSError as e:  # a switch file could not be written: say so, the owner's pick is not lost silently
            note = ("devproc: could not switch to %s mode: a file could not be written (%s). Check `devproc status`."
                    % (picked[0], e))
    notes = (([note] if note else []) + ([push_note(root, cwd, pushes)] if pushes else [])
             + ([post_note(root, posts)] if posts else [])
             + ([n for n in (close_only(root, a) for a in closes[:1]) if n] if not posts else
                ["devproc: a Close question came with a Post question, so it was not read and the task was not "
                 "closed by it: ask it alone, after every post ran."] if closes else []))
    # a question whose switch or pass was not recorded still gets its line (review round 1: one per question)
    own = WRITTEN[before:]
    record_clicks(root, [q for q in questions if isinstance(q, dict) and q.get("header") in special
                         and not any(t.startswith(special[q.get("header")]) for t in own)], answers)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "\n".join(notes)}}))
    return 0


# item 40: the Stop hook. While CURRENT names an open task in step-gated or autonomous mode (D-02), a turn that called
# a tool and whose last tool call was not the choice prompt gets one note to the agent (D-01: additionalContext, so
# the turn goes on and the agent asks now; never a block of the owner). Quiet (D-03) when the turn called no tool (a
# plain answer) or background tasks still run (their result wakes the agent); also when the hook already spoke in
# this turn (stop_hook_active) or anything cannot be read: a missing note is better than a wrong one.
ASK_TOOL = "AskUserQuestion"
STOP_READ_LIMIT = 16 * 1024 * 1024  # the transcript is read backwards from its end, at most this many bytes
STOP_NOTE = ("devproc (rule 10-modes.md, Stop hook): this turn in task %s (%s mode) ends without a choice prompt. "
             "If it waits on the owner (a ruling, a go for the next step, an action the owner does outside the "
             "session), ask that now with AskUserQuestion, the Recommended option first (skill /devproc:decision; "
             "for a step you run on the owner's go: \"Approve <step> (Recommended)\" / \"Not yet\"). A command the "
             "owner types here (a slash command such as `/reload-plugins`, or a shell command typed as "
             "`! <command>`) is no choice prompt: name it in plain text, in backticks. An action only the owner can "
             "do outside the session is no choice prompt either, never a \"done?\" wait: end the turn with a line "
             "`YOUR STEPS:` and the steps under it in plain text, numbered. While the same steps still wait (any "
             "later turn, the owner's or one a background task started; never a plain sentence that points back), "
             "do not repeat them: end with one line `STILL WAITING: <what>, "
             "your steps from <time>, unchanged`. "
             "If nothing waits on the owner, end the turn: this note comes once per turn.")
# item 50 (D-01): a turn whose last text names a slash command in backticks tells the owner what to type next (plain
# text, not a choice prompt, which would block the input box): no note, so the agent does not repeat the steps.
# D-02: the devproc skills the agent runs itself are named that way too ("skill `/devproc:decision`"): not the owner's
OWNER_COMMAND_RX = re.compile(r"`/([A-Za-z][A-Za-z0-9_.:-]*)(?: [^`\n]*)?`")
AGENT_SKILLS = frozenset("devproc:" + s for s in ("verify", "decision", "present", "baseline", "mistake", "usage",
                                                  "start"))
# 0.2.40 (D-02 of task 2026-12-17-short-prompts): a shell command the owner types in the session, `! <command>` in
# backticks, is the owner's next step too; a wait prompt would cover the input box
OWNER_SHELL_RX = re.compile(r"`! [^`\s][^`\n]*`")
# item 62 (0.2.41, F-62): an action only the owner can do outside the session gets no "done?" wait prompt, which
# covered the steps on a phone: the turn ends with a line `YOUR STEPS:` and the steps in plain text under it
OWNER_STEPS_RX = re.compile(r"^YOUR STEPS:", re.M)
# item 67 (0.2.44, F-66): a later turn while the same steps still wait (one a background task started) points back
# with one line instead of repeating the block, which the owner saw three times in a row; item 69 (0.2.46): any later
# turn, the owner's too (a plain pointer sentence drew the note and cost a turn)
STILL_WAITING_RX = re.compile(r"^STILL WAITING:", re.M)


def owner_command(text):
    """True when the text names, in backticks, a slash command that is not a devproc skill the agent runs, or a shell
    command the owner types here as `! <command>`; or has a line starting `YOUR STEPS:` (the owner's steps) or
    `STILL WAITING:` (the same steps, still waiting)."""
    return isinstance(text, str) and any(m.group(1) not in AGENT_SKILLS for m in OWNER_COMMAND_RX.finditer(text)) or (
        isinstance(text, str) and OWNER_SHELL_RX.search(text) is not None) or (
        isinstance(text, str) and OWNER_STEPS_RX.search(text) is not None) or (
        isinstance(text, str) and STILL_WAITING_RX.search(text) is not None)


def lines_from_end(f, limit, seen):
    """The file's lines, last first, reading back from its end until `limit` bytes are read; seen["start"] is set
    once the file's first line was given."""
    f.seek(0, os.SEEK_END)
    end = pos = f.tell()
    rest = b""
    while pos > 0 and end - pos < limit:
        step = min(262144, pos, limit)
        pos -= step
        f.seek(pos)
        parts = (f.read(step) + rest).split(b"\n")
        rest = parts[0]
        for part in reversed(parts[1:]):
            yield part
    if pos == 0:
        seen["start"] = True
        yield rest


def turn_tools(path, prompt_id, limit=STOP_READ_LIMIT):
    """The names of the tools the transcript's last turn called, in order; None when it cannot tell. The turn is
    the entries since the last user entry (a prompt, a notification, a tool result) of another prompt: user entries
    carry the turn's promptId, assistant entries carry none, so an assistant entry counts once a user entry of this
    prompt comes before it. A subagent's entries (isSidechain) are skipped."""
    if not isinstance(path, str) or not isinstance(prompt_id, str) or not prompt_id:
        return None
    try:
        f = open(path, "rb")
    except OSError:
        return None
    names, pending, seen = [], [], {}
    with f:
        for line in lines_from_end(f, limit, seen):
            if b'"type":"user"' not in line and b'"type":"assistant"' not in line \
                    and b'"type": "user"' not in line and b'"type": "assistant"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isSidechain") or e.get("type") not in ("user", "assistant"):
                continue
            if e["type"] == "assistant":
                msg = e.get("message")
                c = msg.get("content") if isinstance(msg, dict) else None
                pending.extend(b.get("name") for b in reversed(c if isinstance(c, list) else [])
                               if isinstance(b, dict) and b.get("type") == "tool_use")
            elif e.get("promptId") == prompt_id:
                names.extend(pending)
                pending = []
            else:  # the turn before this one: its assistant entries (pending) are not this turn's
                return list(reversed(names))
    # the file's start: the session's first turn (assistant entries before its first user entry belong to no turn);
    # the read limit: the turn's start was not found
    return list(reversed(names)) if seen.get("start") else None


def stop_hook(raw):
    """Stop hook (item 40): print one note to the agent when the turn should have ended with a choice prompt. Never
    fails: anything unexpected (a file that is not UTF-8, odd input) keeps it quiet with exit 0, because Claude Code
    shows a failed Stop hook's Traceback to the owner (review round 1)."""
    try:
        return stop_check(raw)
    except Exception:  # noqa: BLE001 - a hook that only advises must never fail the turn
        return 0


def stop_check(raw):
    try:
        ev = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(ev, dict) or ev.get("hook_event_name") != "Stop" or ev.get("stop_hook_active") is not False:
        return 0
    try:
        root = hook_root(ev)[0]
        if root is None:
            return 0
        task = open_task(root)
    except (Refused, OSError, ValueError, subprocess.SubprocessError):  # ValueError: a file that is not UTF-8
        return 0
    lost = lost_switch(root, task)
    if lost:  # item 33 (D-01): every turn's end while TASK.md and the switch files disagree, whatever the turn did
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext":
                                                 "devproc (Stop hook): " + lost_text(task, *lost)}}))
        return 0
    if ev.get("background_tasks"):
        return 0
    if not end_with_prompt(root):  # item 68: the owner turned the end-with-a-prompt rule off for this project
        return 0
    if owner_command(ev.get("last_assistant_message")):
        return 0
    u = read_json(os.path.join(root, MANDATE))
    if u is not None and u.get("task") == task:
        return 0
    a = read_json(os.path.join(root, AUTONOMOUS))
    mode = "autonomous" if a is not None and a.get("task") == task else "step-gated"
    names = turn_tools(ev.get("transcript_path"), ev.get("prompt_id"))
    if not names or names[-1] == ASK_TOOL:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": STOP_NOTE % (task, mode)}}))
    return 0


def main(argv):
    if argv[:1] == ["--hook"]:
        return hook(sys.stdin.read())
    if argv[:1] == ["--stop-hook"]:
        return stop_hook(sys.stdin.read())
    dry = "--dry-run" in argv
    argv = [a for a in argv if a != "--dry-run"]
    if (not argv or argv[0] not in ("status", "pause", "push", "pr", "ship", "gate")
            or (argv[0] in ("status", "push") and len(argv) != 1) or (argv[0] in ("pause", "gate") and len(argv) != 2)):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        if argv[:1] in (["on"], ["off"]):
            print("devproc: on and off were removed in 0.2.16: the owner sets the mode with /devproc:mode",
                  file=sys.stderr)
        return 2
    cwd = os.getcwd()
    root = devproc_root(cwd)
    if root is None:
        print("devproc: not in a devproc folder (no .claude/devproc/config.json)", file=sys.stderr)
        return 2
    try:
        if argv[0] == "push":
            return 1 if push(root, cwd, dry) else 0
        elif argv[0] == "pr":
            return 1 if pr(root, cwd, argv[1:], dry) else 0
        elif argv[0] == "ship":
            return 1 if ship(root, cwd, argv[1:], dry) else 0
        elif argv[0] == "pause":
            print(pause(root, argv[1]))
        elif argv[0] == "gate":
            print(agent_gate(root, argv[1], dry))
        else:
            print(mode_status(root))
    except Refused as e:
        print("devproc: refused: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
