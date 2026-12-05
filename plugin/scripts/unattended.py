#!/usr/bin/env python3
"""devproc unattended mode: the owner's switch, and the commands that push the task branch and open its PR.

    devproc-unattended on | off | status     (the owner types on/off with !, in the project folder)
    devproc-unattended push [--dry-run]      (push the task branch to origin's recorded push URL)
    devproc-unattended pr --title T --body-file F [--base B] [--draft] [--dry-run]
                                             (open the task branch's pull request on origin's recorded repo)
    devproc-unattended ship --title T --body-file F [--base B] [--draft] [--dry-run]
                                             (push, then open the pull request: one command, one ask)
    unattended.py --hook                     (PostToolUse hook on the choice prompt; event on stdin)

In unattended mode the agent runs the whole task without asks, commits included, on the task's one branch.
The push and the pull request still need the owner's go: `ship` does both, and the guard asks once and says
what goes where (`push` and `pr` alone ask too). They build the exact commands themselves (an explicit push URL and refspec,
no tags, no submodules, git and gh run without GIT_* or GH_REPO/GH_HOST variables) and refuse when git's
config or hooks changed since switch-on, or when a remote is configured under a URL. A local check cannot
stop an agent that runs as the same user from steering git another way: the owner's go is the limit.
Only the owner sets the mandate (.claude/devproc/UNATTENDED, git-excluded): with a command typed with !
(hooks do not run on those, and the guard refuses the agent's own on/off and writes that touch the
mandate), or by picking "Unattended (devproc)" in a choice prompt whose header is "Mode" (this hook reads
the answer Claude Code recorded, which the agent cannot set). The branch comes from the task folder's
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
import subprocess
import sys

LABEL = "Unattended (devproc)"
HEADER = "Mode"
MANDATE = os.path.join(".claude", "devproc", "UNATTENDED")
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
    r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=20, env=clean_env())
    return r.stdout.strip() if r.returncode == 0 else None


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
    path = os.path.join(root, MANDATE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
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
                      "it on again (! devproc-unattended on)")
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
    rewrites = git(cwd, "config", "--get-regexp", r"^url\..*\.(insteadof|pushinsteadof)$") or ""
    if any(v and m["pushurl"].startswith(v) for v in (ln.split(" ", 1)[-1] for ln in rewrites.splitlines())):
        raise Refused("a url.*.insteadOf rule would rewrite the push URL")
    # git reads remote.<URL>.* (pushurl, receivepack, vcs) even for a push to an explicit URL
    named = git(cwd, "config", "--name-only", "--get-regexp", r"^remote\.") or ""
    if any(re.search(r"[:/]", ln[len("remote."):ln.rindex(".")]) for ln in named.splitlines() if ln.count(".") >= 2):
        raise Refused("a remote is configured under a URL (remote.<URL>.*): it could send the push elsewhere")
    rc = run(["git", "push", "--no-follow-tags", "--recurse-submodules=no", m["pushurl"],
              "HEAD:refs/heads/" + m["branch"]], cwd, dry)
    if rc == 0 and not dry:  # keeps the guard's leak scan to what is new next time
        git(cwd, "update-ref", "refs/remotes/origin/" + m["branch"], "HEAD")
    return rc


def pr_cmd(root, cwd, args, prog):
    """The exact gh command for the task branch's pull request; every argument is checked here."""
    p = argparse.ArgumentParser(prog="devproc-unattended " + prog)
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


def ship(root, cwd, args, dry):
    """Push the task branch, then open its pull request. The PR is checked first, so a bad argument pushes nothing."""
    cmd = pr_cmd(root, cwd, args, "ship")
    rc = push(root, cwd, dry)
    if rc:
        return rc
    rc = run(cmd, cwd, dry)
    if rc:  # the branch is on origin now: a second ship would push again for nothing
        print("devproc-unattended: the branch was pushed, but the pull request was NOT opened (gh exit %d). "
              "Do not run ship again: fix the cause, then open it with `devproc-unattended pr`." % rc,
              file=sys.stderr)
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


def hook(raw):
    """PostToolUse on the choice prompt: set the mandate when the owner picked LABEL for a "Mode" question."""
    try:
        ev = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(ev, dict) or ev.get("hook_event_name") != "PostToolUse" or ev.get("tool_name") != "AskUserQuestion":
        return 0
    questions = (ev.get("tool_input") or {}).get("questions") or []
    answers = (ev.get("tool_response") or {}).get("answers") or {}
    if not any(isinstance(q, dict) and q.get("header") == HEADER and answers.get(q.get("question")) == LABEL
               for q in questions):
        return 0
    cwd = ev.get("cwd") or os.getcwd()
    root = devproc_root(cwd)
    if root is None:
        return 0
    try:
        m = switch_on(root, "the owner's choice prompt", cwd)
        note = ("devproc: unattended mode is on for task %s, branch %s. Switch to that branch first (git switch -c "
                "%s), then run the whole task without asking for each step: take the Recommended option for questions "
                "and decisions and record them as auto-taken; still stop on the hard stops (security finding, shared "
                "or production DB write, deploy or tracker Done, environment failure). Commit only after a clean "
                "/devproc:verify made after your last change (the guard refuses otherwise). At the end, push and open "
                "the pull request with `devproc-unattended ship --title T --body-file F`: one ask to the owner; "
                "everything else asks as before, and leaks are still denied. Changing git's config or hooks ends the mandate. The owner switches it off with: "
                "! devproc-unattended off" % (m["task"], m["branch"], m["branch"]))
    except Refused as e:
        note = "devproc: unattended mode was NOT switched on: %s." % e
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": note}}))
    return 0


def main(argv):
    if argv[:1] == ["--hook"]:
        return hook(sys.stdin.read())
    dry = "--dry-run" in argv
    argv = [a for a in argv if a != "--dry-run"]
    if (not argv or argv[0] not in ("on", "off", "status", "push", "pr", "ship")
            or (argv[0] not in ("pr", "ship") and len(argv) != 1)):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    cwd = os.getcwd()
    root = devproc_root(cwd)
    if root is None:
        print("devproc-unattended: not in a devproc folder (no .claude/devproc/config.json)", file=sys.stderr)
        return 2
    try:
        if argv[0] == "on":
            m = switch_on(root, "the owner's command", cwd)
            print("unattended: on for task %s, branch %s. Switch off: ! devproc-unattended off" % (m["task"], m["branch"]))
        elif argv[0] == "off":
            try:
                os.remove(os.path.join(root, MANDATE))
                print("unattended: off")
            except FileNotFoundError:
                print("unattended: was already off")
        elif argv[0] == "push":
            return 1 if push(root, cwd, dry) else 0
        elif argv[0] == "pr":
            return 1 if pr(root, cwd, argv[1:], dry) else 0
        elif argv[0] == "ship":
            return 1 if ship(root, cwd, argv[1:], dry) else 0
        else:
            print(status(root))
    except Refused as e:
        print("devproc-unattended: refused: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
