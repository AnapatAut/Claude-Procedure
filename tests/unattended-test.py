#!/usr/bin/env python3
"""Tests for plugin/scripts/unattended.py, the owner's switch for unattended mode.

usage: unattended-test.py [UNATTENDED_PY]     run the cases (default: the repo's script)
       unattended-test.py --mutants           each planted defect in a copy must turn the cases red
Exit 0 = every case passed (or every mutant was caught); 1 = a case failed or a mutant survived.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "plugin", "scripts", "unattended.py")
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull)
LABEL = "Unattended (devproc)"

MUTANTS = [
    ("header not checked", 'if isinstance(q, dict) and q.get("header") == HEADER]', "if isinstance(q, dict)]"),
    ("label not checked", "    picked = [label_mode(a) for a in given if label_mode(a)]",
     '    picked = [label_mode(a) or "unattended" for a in given if a]'),
    ("answers read from the agent's input", '(ev.get("tool_response") or {}).get("answers")', '(ev.get("tool_input") or {}).get("answers")'),
    ("closed task accepted", 'if m is not None and m.group(1).lower() != "open":', "if False:"),
    ("default branch accepted", "if branch in DEFAULT_BRANCHES or", "if False or"),
    ("branch not from the task", "    branch = task_branch(task)\n", "    branch = git(root, \"symbolic-ref\", \"--short\", \"HEAD\")\n"),
    ("status ignores the checkout", " and head == m.get(\"branch\")", ""),
    ("no origin accepted", "    if not common or len(urls) != 1:\n", "    if False:\n"),
    ("deploy branch accepted", '"develop", "dev", "trunk", ', ""),
    ("push destination not the task branch", '"HEAD:refs/heads/" + m["branch"]], cwd, dry)', '"HEAD:refs/heads/main"], cwd, dry)'),
    ("push follows tags", '["git", "push", "--no-follow-tags", ', '["git", "push", '),
    ("push keeps GIT_* variables", "    return subprocess.run(cmd, cwd=cwd, env=clean_env()).returncode", "    return subprocess.run(cmd, cwd=cwd).returncode"),
    ("config change not checked", "    if fingerprint(cwd) != m.get(\"fingerprint\"):\n", "    if False:\n"),
    ("hooks not in the fingerprint", "            if name.endswith(\".sample\") or not os.path.isfile(p):", "            if True:"),
    ("only one push URL not required", "    if not common or len(urls) != 1:", "    if not common or not urls:"),
    ("pr repo not passed", '["gh", "pr", "create", "--repo", m["ghrepo"], ', '["gh", "pr", "create", '),
    ("push off the task branch", '    if git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD") != m["branch"]:', "    if False:"),
    ("push without --recurse-submodules=no", '"--no-follow-tags", "--recurse-submodules=no", ', '"--no-follow-tags", '),
    ("remote under a URL allowed", '    if any(re.search(r"[:/]", ln[len("remote."):ln.rindex(".")])', '    if False and any(re.search(r"[:/]", ln[len("remote."):ln.rindex(".")])'),
    ("insteadOf not checked", '    if any(v and m["pushurl"].startswith(v)', '    if False and any(v and m["pushurl"].startswith(v)'),
    ("repo not checked", '    if not common or os.path.realpath(common) != m.get("repo"):', '    if False:'),
    ("push URL not checked in valid", '    if not m.get("pushurl") or push_urls(cwd) != [m["pushurl"]]:', '    if False:'),
    ("body file not checked", '    if not os.path.isfile(os.path.join(cwd, a.body_file)):', '    if False:'),
    ("ship pushes before checking the PR", '    cmd = pr_cmd(root, cwd, args, "ship")\n    rc = push(root, cwd, dry)\n',
     '    rc = push(root, cwd, dry)\n    cmd = pr_cmd(root, cwd, args, "ship")\n'),
    ("ship opens the PR after a failed push", "    rc = push(root, cwd, dry)\n    if rc:\n        return rc\n",
     "    rc = push(root, cwd, dry)\n    if False:\n        return rc\n"),
    ("ship skips the push", "    rc = push(root, cwd, dry)\n    if rc:\n        return rc\n", "    rc = 0\n    if rc:\n        return rc\n"),
    ("ship hides a failed PR after the push", "    if rc:  # the branch is on origin now", "    if False:  # the branch is on origin now"),
    ("ship not dispatched", "            return 1 if ship(root, cwd, argv[1:], dry) else 0", "            return 0"),
    ("base not checked", '    if a.base is not None and not re.match', '    if False and a.base is not None and not re.match'),
    ("status keeps a stale mandate", "    except Refused as e:\n        try:\n            os.remove(path)\n",
     "    except Refused as e:\n        try:\n            pass\n"),
    # item 25/27 (0.2.16): the three Mode labels, autonomous, pause; on/off removed
    ("autonomous without a Range", '    if mode == "autonomous" and not range_set(root, task):', "    if False:"),
    ("step-gated keeps the switch files", "    else:\n        remove(root, MANDATE)\n        remove(root, AUTONOMOUS)\n",
     "    else:\n        pass\n"),
    ("unattended keeps autonomous", "        m = switch_on(root, by, cwd)\n        remove(root, AUTONOMOUS)\n",
     "        m = switch_on(root, by, cwd)\n"),
    ("pause keeps the switch", "    remove(root, MANDATE)\n    remove(root, AUTONOMOUS)\n    path = os.path.join(root, PAUSED)",
     "    path = os.path.join(root, PAUSED)"),
    ("pause without a reason", "    if not reason.strip():\n        raise Refused", "    if False:\n        raise Refused"),
    ("pause forgets the previous mode", '"previous": previous, "reason"', '"previous": None, "reason"'),
    ("restore keeps the pause record", "    remove(root, PAUSED)\n    set_mode_line(", "    set_mode_line("),
    ("on/off still accepted", 'argv[0] not in ("status", "pause", "push", "pr", "ship")',
     'argv[0] not in ("status", "pause", "push", "pr", "ship", "on", "off")'),
    ("Mode line not set", '    set_mode_line(root, task, "%s  (set by the owner\'s Mode answer at %s)" % (mode, now()))\n',
     "    pass\n"),
    ("two Mode answers accepted", "    elif len(picked) != 1 or len(given) != 1:", "    elif not picked:"),
    ("Recommended mark not stripped", 're.sub(r"\\s*\\(Recommended\\)\\s*$", "", answer.strip())', "answer.strip()"),
    ("a typed Mode answer said nothing", "    if not given:\n        note = None", "    if not picked:\n        note = None"),
    ("pause takes another task's switch", '        if m is not None and m.get("task") == task:', "        if m is not None:"),
    ("gate lines not written", '            f.write("- %s %s\\n" % (now(), text))', "            pass"),
    ("a write failure lost silently", "        except OSError as e:  # a switch file could not be written",
     "        except ZeroDivisionError as e:  # a switch file could not be written"),
    ("status keeps a stale autonomous switch", '        if a.get("task") == task:', "        if True:"),
    # item 25 (0.2.17): the Push click pass
    ("push header not checked", 'if isinstance(q, dict) and q.get("header") == PUSH_HEADER]', "if isinstance(q, dict)]"),
    ("push label not checked", 're.sub(r"\\s*\\(Recommended\\)\\s*$", "", a.strip()) == PUSH_LABEL]', "a]"),
    ("push Recommended mark not stripped", 're.sub(r"\\s*\\(Recommended\\)\\s*$", "", a.strip()) == PUSH_LABEL]',
     "a.strip() == PUSH_LABEL]"),
    ("two Push questions accepted", "    if len(pushes) != 1 or len(picked) != 1:", "    if not picked:"),
    ("push sha not checked", '        if git(cwd, "rev-parse", "--verify", "-q", full) != sha:', "        if False:"),
    ("push ambiguous name accepted", "    return found[0] if len(found) == 1 else None", "    return found[0] if found else None"),
    ("another Push answer keeps the pass", "        gone = remove(root, PUSHPASS)\n    except OSError as e:",
     "        gone = False\n    except OSError as e:"),
    ("push steering settings not checked", '    if found:\n        raise Refused("git settings change',
     '    if False:\n        raise Refused("git settings change'),
    ("submodule.recurse not checked", r'|push\.(followtags|recursesubmodules|pushoption)|submodule\.recurse)$"',
     r'|push\.(followtags|recursesubmodules|pushoption))$"'),
    ("credentials printed with the push URL", 'r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/@]*@", r"\\1", u)', 'r"^$", "", u)'),
    ("push URL not in the note", 'return ("devproc: push pass recorded for `%s`, which goes to %s. Run',
     'return ("devproc: push pass recorded for `%s`, which goes to x%.0s. Run'),
    ("push pass without an open task", "    task = open_task(root)\n    lines = PUSH_LINE", '    task = "t"\n    lines = PUSH_LINE'),
    ("push to an unknown remote", '    if not urls:\n        raise Refused("there is no remote', '    if False:\n        raise Refused("there is no remote'),
    ("push gate line not written", '    gate_line(root, task, "push: ', '    (root, task, "push: '),
    ("push pass never expires", '"expires": int(time.time()) + PASS_SECONDS', '"expires": int(time.time()) + 10 ** 6'),
]


def sh(*a, cwd):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True, env=ENV)


def project(root, name, task="2026-12-04-item-9-x", status="open", on_branch=True, origin=True):
    d = os.path.join(root, name)
    os.makedirs(d)
    sh("git", "init", "-q", "-b", "main", cwd=d)
    sh("git", "commit", "-q", "--allow-empty", "-m", "init", cwd=d)
    if origin:
        sh("git", "init", "-q", "--bare", d + ".git", cwd=root)
        sh("git", "remote", "add", "origin", d + ".git", cwd=d)
    if on_branch:
        sh("git", "switch", "-q", "-c", task[11:] if task[:4].isdigit() else task, cwd=d)
    dp = os.path.join(d, ".claude", "devproc")
    os.makedirs(os.path.join(dp, "tasks", task))
    with open(os.path.join(dp, "config.json"), "w") as f:
        f.write("{}\n")
    with open(os.path.join(dp, "CURRENT"), "w") as f:
        f.write(task + "\n")
    with open(os.path.join(dp, "tasks", task, "TASK.md"), "w") as f:
        f.write("# Task: t\n- Status: %s\n" % status)
    return d


def run(script, args, cwd, stdin="", env=None):
    r = subprocess.run([sys.executable, "-I", script] + args, cwd=cwd, input=stdin, capture_output=True,
                       text=True, env=env or ENV)
    return r.returncode, r.stdout + r.stderr


def remote_ref(d, ref):
    """The commit a ref has in the project's bare origin, or None."""
    r = subprocess.run(["git", "--git-dir", d + ".git", "rev-parse", "--verify", "-q", ref], capture_output=True,
                       text=True, env=ENV)
    return r.stdout.strip() or None


def started(root, name, **kw):
    """A project on its task branch with one commit and main on origin, unattended switched on."""
    d = project(root, name, **kw)
    sh("git", "push", "-q", "origin", "main", cwd=d)
    sh("git", "commit", "-q", "--allow-empty", "-m", "work", cwd=d)
    return d


def event(cwd, header="Mode", picked=LABEL, forged=None):
    q = {"question": "Which mode?", "header": header,
         "options": [{"label": LABEL, "description": "x"}, {"label": "Step-gated", "description": "y"}]}
    tin = {"questions": [q]}
    if forged is not None:
        tin["answers"] = {"Which mode?": forged}
    return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": cwd,
                       "tool_input": tin, "tool_response": {"questions": [q], "answers": {"Which mode?": picked}}})


def mandate(d, name="UNATTENDED"):
    try:
        with open(os.path.join(d, ".claude", "devproc", name)) as f:
            return json.load(f)
    except OSError:
        return None


def write_switch(d, name, data):
    with open(os.path.join(d, ".claude", "devproc", name), "w") as f:
        json.dump(data, f)


def switch(script, d, picked=LABEL):
    """The owner's switch since 0.2.16: the hook reads the owner's answer to the Mode question."""
    return run(script, ["--hook"], d, event(d, picked=picked))


def decisions_md(d, task="2026-12-04-item-9-x"):
    try:
        with open(os.path.join(d, ".claude", "devproc", "tasks", task, "DECISIONS.md")) as f:
            return f.read()
    except OSError:
        return ""


def task_md(d, text=None, task="2026-12-04-item-9-x"):
    p = os.path.join(d, ".claude", "devproc", "tasks", task, "TASK.md")
    if text is not None:
        with open(p, "w") as f:
            f.write(text)
    with open(p) as f:
        return f.read()


def cases(script):
    root = tempfile.mkdtemp(prefix="devproc-unattended-test-")
    results = []

    def check(label, ok, detail=""):
        results.append(ok)
        print("%s  %-55s %s" % ("ok " if ok else "BAD", label, "" if ok else detail[:200]))
    try:
        d = project(root, "p1")
        rc, out = run(script, ["--hook"], d, event(d))
        m = mandate(d)
        check("hook: owner picked Unattended -> mandate", rc == 0 and m is not None and m.get("branch") == "item-9-x"
              and m.get("task") == "2026-12-04-item-9-x" and "unattended mode is on" in out, out)
        check("mandate pins the repo and origin's push URL", m is not None
              and m.get("repo") == os.path.realpath(os.path.join(d, ".git")) and m.get("pushurl") == d + ".git", str(m))
        d = project(root, "p2")
        rc, out = run(script, ["--hook"], d, event(d, header="Other"))
        check("hook: another header -> nothing", rc == 0 and mandate(d) is None and out == "", out)
        d = project(root, "p3")
        rc, out = run(script, ["--hook"], d, event(d, picked="Step-gated"))
        check("hook: owner picked Step-gated -> nothing", rc == 0 and mandate(d) is None, out)
        d = project(root, "p4")
        rc, out = run(script, ["--hook"], d, event(d, picked="Step-gated", forged=LABEL))
        check("hook: forged input answer, real answer Step-gated -> nothing", rc == 0 and mandate(d) is None, out)
        d = project(root, "p5", status="closed 2026-12-04T10:00:00+07:00 at abc")
        rc, out = run(script, ["--hook"], d, event(d))
        check("hook: closed task -> refused, said", rc == 0 and mandate(d) is None and "could not switch to unattended mode" in out, out)
        d = project(root, "p6", task="2026-12-04-main", on_branch=False)
        rc, out = run(script, ["--hook"], d, event(d))
        check("hook: task folder giving main -> refused", rc == 0 and mandate(d) is None and "could not switch to unattended mode" in out, out)
        d = project(root, "p7")
        rc, out = run(script, ["--hook"], d, "not json")
        check("hook: bad event -> nothing", rc == 0 and mandate(d) is None, out)
        d = project(root, "p8")
        rc, out = switch(script, d)
        check("switch: exit 0, mandate written, Mode line set", rc == 0 and mandate(d) is not None
              and "- Mode: unattended" in task_md(d), out)
        rc, out = run(script, ["status"], d)
        check("status: on", rc == 0 and out.startswith("unattended: on"), out)
        sh("git", "switch", "-q", "main", cwd=d)
        rc, out = run(script, ["status"], d)
        check("status: not valid off the task branch", rc == 0 and "not valid now" in out, out)
        rc, out = switch(script, d, picked="Step-gated (devproc)")
        check("owner picks Step-gated: mandate removed, Mode line step-gated", rc == 0 and mandate(d) is None
              and "- Mode: step-gated" in task_md(d) and "is step-gated" in out, out)
        rc, out = run(script, ["status"], d)
        check("status: off", rc == 0 and out.strip() == "unattended: off\nautonomous: off", out)
        d = project(root, "p10")
        sh("git", "switch", "-q", "-c", "elsewhere", cwd=d)
        rc, out = switch(script, d)
        m = mandate(d)
        check("on: branch comes from the task, not the checkout", rc == 0 and m is not None
              and m.get("branch") == "item-9-x", out)
        d = project(root, "p11")
        switch(script, d)
        with open(os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "TASK.md"), "w") as f:
            f.write("# Task: t\n- Status: closed 2026-12-04T10:00:00+07:00 at abc\n")
        rc, out = run(script, ["status"], d)
        check("status: task closed -> mandate removed, off", rc == 0 and mandate(d) is None
              and out.startswith("unattended: off (the mandate"), out)
        d = project(root, "p12", origin=False)
        rc, out = switch(script, d)
        check("switch: no origin remote -> refused, said", rc == 0 and mandate(d) is None and "(it has 0)" in out
              and "could not switch to unattended mode" in out, out)
        d = project(root, "p13", task="2026-12-04-develop")
        rc, out = switch(script, d)
        check("switch: a deploy branch name -> refused", rc == 0 and mandate(d) is None and "could not switch to unattended mode" in out,
              out)
        # push and pr: the exact commands, nothing config can steer
        d = started(root, "q1")
        switch(script, d)
        rc, out = run(script, ["push"], d)
        check("push: the task branch reaches origin", rc == 0 and remote_ref(d, "refs/heads/item-9-x") is not None, out)
        rc, out = run(script, ["push"], d, env=dict(ENV, GIT_DIR="/nonexistent", GIT_WORK_TREE="/nonexistent"))
        check("push: GIT_* variables are ignored", rc == 0, out)
        sh("git", "switch", "-q", "main", cwd=d)
        rc, out = run(script, ["push"], d)
        check("push: off the task branch -> exit 1", rc == 1 and "not on the branch" in out, out)
        d = started(root, "q2")
        main0 = remote_ref(d, "refs/heads/main")
        switch(script, d)
        sh("git", "config", "remote.origin.push", "refs/heads/item-9-x:refs/heads/main", cwd=d)
        rc, out = run(script, ["push"], d)
        check("push: config changed after switch-on -> exit 1", rc == 1 and "config or hooks changed" in out
              and remote_ref(d, "refs/heads/main") == main0, out)
        d = started(root, "q3")
        main0 = remote_ref(d, "refs/heads/main")
        sh("git", "config", "remote.origin.push", "refs/heads/item-9-x:refs/heads/main", cwd=d)
        sh("git", "config", "push.followTags", "true", cwd=d)
        sh("git", "tag", "-a", "-m", "t", "v9.9.9", cwd=d)
        switch(script, d)
        rc, out = run(script, ["push"], d)
        check("push: a push refspec and followTags set before switch-on are not used", rc == 0
              and remote_ref(d, "refs/heads/main") == main0 and remote_ref(d, "refs/heads/item-9-x") is not None
              and remote_ref(d, "refs/tags/v9.9.9") is None, out)
        d = started(root, "q4")
        switch(script, d)
        with open(os.path.join(d, ".git", "hooks", "pre-push"), "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        rc, out = run(script, ["push"], d)
        check("push: a hook added after switch-on -> exit 1", rc == 1 and "config or hooks changed" in out, out)
        d = started(root, "q5")
        sh("git", "config", "--add", "remote.origin.pushurl", d + ".git", cwd=d)
        sh("git", "config", "--add", "remote.origin.pushurl", os.path.join(root, "elsewhere.git"), cwd=d)
        rc, out = switch(script, d)
        check("switch: two push URLs -> refused", rc == 0 and mandate(d) is None and "exactly one push URL" in out, out)
        d = started(root, "q6")
        sh("git", "remote", "set-url", "origin", "https://github.com/example/demo.git", cwd=d)
        sh("git", "remote", "set-url", "--push", "origin", d + ".git", cwd=d)
        with open(os.path.join(d, "b.md"), "w") as f:
            f.write("Work.\n")
        switch(script, d)
        rc, out = run(script, ["pr", "--title", "T", "--body-file", "b.md", "--draft", "--dry-run"], d)
        check("pr: the recorded repo and the task branch", rc == 0 and "gh pr create --repo example/demo --head "
              "item-9-x --title T --body-file b.md --draft" in out, out)
        d = started(root, "q7")
        with open(os.path.join(d, "b.md"), "w") as f:
            f.write("Work.\n")
        switch(script, d)
        rc, out = run(script, ["pr", "--title", "T", "--body-file", "b.md", "--dry-run"], d)
        check("pr: origin not on GitHub -> exit 1", rc == 1 and "not a GitHub repo" in out, out)
        # review round 3 (T1, T5): what the push and pr commands refuse, each with a planted defect
        d = started(root, "r1")
        switch(script, d)
        rc, out = run(script, ["push", "--dry-run"], d)
        check("push: the exact command (no tags, no submodules, explicit refspec)", rc == 0 and "would run: git push "
              "--no-follow-tags --recurse-submodules=no %s.git HEAD:refs/heads/item-9-x" % d in out, out)
        d = started(root, "r2")
        evil = os.path.join(root, "evil-r2.git")
        sh("git", "init", "-q", "--bare", evil, cwd=root)
        sh("git", "config", "remote.%s.git.pushurl" % d, evil, cwd=d)
        switch(script, d)
        rc, out = run(script, ["push"], d)
        check("push: a remote configured under a URL -> exit 1", rc == 1 and "configured under a URL" in out
              and remote_ref(os.path.join(root, "evil-r2"), "refs/heads/item-9-x") is None, out)
        d = started(root, "r3")
        e, f = "file://" + os.path.join(root, "e-r3.git"), os.path.join(root, "f-r3.git")
        sh("git", "init", "-q", "--bare", f, cwd=root)
        sh("git", "config", "url.%s.pushInsteadOf" % e, d + ".git", cwd=d)
        sh("git", "config", "url.file://%s.insteadOf" % f, e, cwd=d)
        switch(script, d)
        rc, out = run(script, ["push"], d)
        check("push: an insteadOf rule on the recorded URL -> exit 1", rc == 1 and "insteadOf" in out
              and remote_ref(os.path.join(root, "f-r3"), "refs/heads/item-9-x") is None, out)
        d = started(root, "r4")
        switch(script, d)
        m = mandate(d)
        m["repo"] = os.path.join(root, "other", ".git")
        with open(os.path.join(d, ".claude", "devproc", "UNATTENDED"), "w") as fh:
            json.dump(m, fh)
        rc, out = run(script, ["push"], d)
        check("push: mandate for another repo -> exit 1", rc == 1 and "another repo" in out, out)
        d = started(root, "r5")
        switch(script, d)
        sh("git", "init", "-q", "--bare", os.path.join(root, "r5-new.git"), cwd=root)
        sh("git", "remote", "set-url", "--push", "origin", os.path.join(root, "r5-new.git"), cwd=d)
        rc, out = run(script, ["push"], d)
        check("push: origin's push URL changed -> exit 1", rc == 1 and "push URL changed" in out, out)
        d = started(root, "r6")
        sh("git", "remote", "set-url", "origin", "https://github.com/example/demo.git", cwd=d)
        sh("git", "remote", "set-url", "--push", "origin", d + ".git", cwd=d)
        with open(os.path.join(d, "b.md"), "w") as fh:
            fh.write("Work.\n")
        switch(script, d)
        rc, out = run(script, ["pr", "--title", "T", "--body-file", "nope.md", "--dry-run"], d)
        check("pr: a missing body file -> exit 1", rc == 1 and "no such body file" in out, out)
        rc, out = run(script, ["pr", "--title", "T", "--body-file", "b.md", "--base", "a b", "--dry-run"], d)
        check("pr: an odd base name -> exit 1", rc == 1 and "odd base" in out, out)
        # ship (item 23): push, then the pull request, in one command; the PR is checked before the push
        rc, out = run(script, ["ship", "--title", "T", "--body-file", "b.md", "--draft", "--dry-run"], d)
        check("ship: push first, then the PR, exact commands", rc == 0 and out.index(
            "would run: git push --no-follow-tags --recurse-submodules=no %s.git HEAD:refs/heads/item-9-x" % d)
              < out.index("would run: gh pr create --repo example/demo --head item-9-x --title T --body-file b.md "
                          "--draft") if "gh pr create" in out and "git push" in out else False, out)
        fake = os.path.join(root, "fakebin")
        os.makedirs(fake)
        with open(os.path.join(fake, "gh"), "w") as fh:
            fh.write('#!/bin/sh\necho "$@" >> "%s"\n' % os.path.join(root, "gh.log"))
        os.chmod(os.path.join(fake, "gh"), 0o755)
        fenv = dict(ENV, PATH=fake + os.pathsep + ENV.get("PATH", ""))
        rc, out = run(script, ["ship", "--title", "T", "--body-file", "nope.md"], d, env=fenv)
        check("ship: a missing body file pushes nothing", rc == 1 and "no such body file" in out
              and remote_ref(d, "refs/heads/item-9-x") is None and not os.path.exists(os.path.join(root, "gh.log")),
              out)
        with open(d + ".git/hooks/pre-receive", "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(d + ".git/hooks/pre-receive", 0o755)
        rc, out = run(script, ["ship", "--title", "T", "--body-file", "b.md"], d, env=fenv)
        check("ship: a failed push opens no PR", rc == 1 and not os.path.exists(os.path.join(root, "gh.log")), out)
        os.remove(d + ".git/hooks/pre-receive")
        rc, out = run(script, ["ship", "--title", "T", "--body-file", "b.md"], d, env=fenv)
        with open(os.path.join(root, "gh.log")) if os.path.exists(os.path.join(root, "gh.log")) else open(os.devnull) as fh:
            ghlog = fh.read()
        check("ship: pushes the branch, then opens the PR", rc == 0 and remote_ref(d, "refs/heads/item-9-x")
              and ghlog == "pr create --repo example/demo --head item-9-x --title T --body-file b.md\n", out + ghlog)
        failing = os.path.join(root, "failbin")  # gh fails after the push (no auth, a PR already there)
        os.makedirs(failing)
        with open(os.path.join(failing, "gh"), "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(failing, "gh"), 0o755)
        rc, out = run(script, ["ship", "--title", "T", "--body-file", "b.md"], d,
                      env=dict(ENV, PATH=failing + os.pathsep + ENV.get("PATH", "")))
        check("ship: a failed PR after the push says so and not to ship again", rc == 1
              and "pull request was NOT opened" in out and "Do not run ship again" in out, out)
        d = started(root, "r7")
        with open(os.path.join(d, "b.md"), "w") as fh:
            fh.write("Work.\n")
        switch(script, d)
        rc, out = run(script, ["ship", "--title", "T", "--body-file", "b.md"], d, env=fenv)
        check("ship: origin not on GitHub pushes nothing", rc == 1 and "not a GitHub repo" in out
              and remote_ref(d, "refs/heads/item-9-x") is None, out)
        d = project(root, "p9", status="parked 2026-12-04: x")
        rc, out = switch(script, d)
        check("switch: parked task -> refused", rc == 0 and mandate(d) is None and "could not switch to unattended mode" in out, out)
        plain = os.path.join(root, "plain")
        os.makedirs(plain)
        sh("git", "init", "-q", cwd=plain)
        rc, out = run(script, ["status"], plain)
        check("status: not a devproc folder -> exit 2", rc == 2, out)
        rc, out = run(script, ["sideways"], plain)
        check("usage error -> exit 2", rc == 2, out)
        # item 25/27 (0.2.16): on/off removed; the three Mode labels; autonomous; pause
        d = project(root, "m1")
        for word in ("on", "off"):
            rc, out = run(script, [word], d)
            check("%s: removed, exit 2, says /devproc:mode" % word, rc == 2 and mandate(d) is None
                  and "/devproc:mode" in out, out)
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("autonomous with an empty Range -> refused, said", rc == 0 and mandate(d, "AUTONOMOUS") is None
              and "no Range" in out, out)
        task_md(d, "# Task: t\n- Profile: Standard\n- Mode: step-gated  (x)\n- Status: open\n\n## Mandate\n"
                   "- Range: units 3-5\n")
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        a = mandate(d, "AUTONOMOUS")
        check("autonomous: switch file for the task, Mode line, note", rc == 0 and a is not None
              and a.get("task") == "2026-12-04-item-9-x" and "- Mode: autonomous" in task_md(d)
              and "autonomous mode is on" in out, out)
        check("autonomous: a gate line naming the owner's answer", 'mode: "Autonomous (devproc)" (the owner\'s Mode '
              'answer' in decisions_md(d), decisions_md(d)[-300:])
        rc, out = run(script, ["status"], d)
        check("status: autonomous on", rc == 0 and "autonomous: on for task 2026-12-04-item-9-x" in out, out)
        rc, out = switch(script, d)
        check("unattended replaces autonomous", rc == 0 and mandate(d) is not None and mandate(d, "AUTONOMOUS") is None,
              out)
        rc, out = run(script, ["pause"], d)
        check("pause without a reason -> exit 2", rc == 2 and mandate(d) is not None, out)
        rc, out = run(script, ["pause", "  "], d)
        check("pause with an empty reason -> refused", rc == 1 and mandate(d) is not None, out)
        rc, out = run(script, ["pause", "a test went red twice"], d)
        check("pause: a gate line with the reason", "paused by the agent (was unattended): a test went red twice"
              in decisions_md(d), decisions_md(d)[-300:])
        p = mandate(d, "PAUSED")
        check("pause: down to step-gated, reason and previous mode kept", rc == 0 and mandate(d) is None
              and mandate(d, "AUTONOMOUS") is None and p is not None and p.get("previous") == "unattended"
              and p.get("reason") == "a test went red twice" and "- Mode: step-gated" in task_md(d)
              and "Unattended (devproc)" in out, out)
        rc, out = run(script, ["status"], d)
        check("status: says paused, from which mode, why", rc == 0 and "paused at" in out and "from unattended mode"
              in out, out)
        rc, out = run(script, ["pause", "again"], d)
        check("pause when step-gated: nothing to pause", rc == 0 and "already step-gated" in out, out)
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("restore on the owner's pick removes the pause record", rc == 0 and mandate(d, "AUTONOMOUS") is not None
              and mandate(d, "PAUSED") is None, out)
        rc, out = run(script, ["pause", "check"], d)
        check("pause from autonomous", rc == 0 and mandate(d, "AUTONOMOUS") is None
              and (mandate(d, "PAUSED") or {}).get("previous") == "autonomous", out)
        d = project(root, "m2")
        task_md(d, "# Task: t\n- Status: open\n- Range: r\n")
        switch(script, d, picked="Autonomous (devproc)")
        task_md(d, "# Task: t\n- Status: closed 2026-12-05T10:00:00+07:00 at abc\n- Range: r\n")
        rc, out = run(script, ["status"], d)
        check("status: a closed task's autonomous switch is removed", rc == 0 and mandate(d, "AUTONOMOUS") is None
              and "autonomous: off (the switch" in out, out)
        d = project(root, "m3")
        two = json.loads(event(d))
        q2 = dict(two["tool_input"]["questions"][0], question="Again?")
        two["tool_input"]["questions"].append(q2)
        two["tool_response"]["answers"]["Again?"] = "Step-gated (devproc)"
        rc, out = run(script, ["--hook"], d, json.dumps(two))
        check("two Mode answers in one prompt -> no switch, said", rc == 0 and mandate(d) is None
              and "mode is unchanged" in out, out)
        # review round 1, S6: the Recommended mark on a label still switches; a typed answer says it did not
        d = project(root, "m4")
        rc, out = switch(script, d, picked=LABEL + " (Recommended)")
        check("S6 a label marked (Recommended) switches", rc == 0 and mandate(d) is not None, out)
        d = project(root, "m5")
        rc, out = switch(script, d, picked="Autonomous please")
        check("S6 a typed Mode answer -> no switch, said", rc == 0 and mandate(d) is None
              and mandate(d, "AUTONOMOUS") is None and "mode is unchanged" in out, out)
        # review round 1, N2: a switch file left from another task is not this task's previous mode
        d = project(root, "m6")
        write_switch(d, "UNATTENDED", {"task": "2026-12-01-item-1-old"})
        rc, out = run(script, ["pause", "a red test"], d)
        check("N2 pause with another task's switch -> nothing to pause", rc == 0 and "nothing to pause" in out
              and not os.path.exists(os.path.join(d, ".claude", "devproc", "PAUSED")), out)
        # review round 3: a switch file that cannot be written is said, not lost silently
        d = project(root, "m7")
        task_md(d, "# Task: t\n- Profile: Standard\n- Mode: step-gated  (x)\n- Status: open\n\n## Mandate\n"
                   "- Range: units 3-5\n")
        dpm = os.path.join(d, ".claude", "devproc")
        os.chmod(dpm, 0o555)
        try:
            rc, out = switch(script, d, picked="Autonomous (devproc)")
        finally:
            os.chmod(dpm, 0o755)
        check("a switch file that cannot be written -> said", rc == 0 and "could not be written" in out, out)
        # item 25 (0.2.17): the owner's Push click writes a one-time pass for exactly the push its line names
        def rev(d, ref):
            return subprocess.run(["git", "rev-parse", ref], cwd=d, capture_output=True, text=True,
                                  env=ENV).stdout.strip()

        def push_ev(d, line, picked="Push (devproc)", extra=None):
            q = {"question": "Push now?\n" + line, "header": "Push",
                 "options": [{"label": "Push (devproc)", "description": "x"}, {"label": "Not yet", "description": "y"}]}
            qs = [q] + (extra or [])
            ans = {q["question"]: picked}
            for e in extra or []:
                ans[e["question"]] = "Push (devproc)"
            return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
                               "tool_input": {"questions": qs}, "tool_response": {"questions": qs, "answers": ans}})
        br = "item-9-x"
        d = started(root, "pq1")
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line))
        p = mandate(d, "PUSHPASS")
        check("push click -> pass for that ref and sha", rc == 0 and p is not None
              and p.get("refs") == {"refs/heads/" + br: rev(d, br)} and p.get("remote") == "origin"
              and p.get("task") == "2026-12-04-item-9-x" and "push pass recorded" in out
              and "git push origin %s" % br in out and "goes to %s.git" % d in out, out)
        check("push pass: 10 minutes, repo pinned", p is not None and 590 <= p.get("expires", 0) - __import__("time").time() <= 600
              and p.get("repo") == os.path.realpath(os.path.join(d, ".git")), str(p))
        check("push click -> gate line", "push: \"Push (devproc)\" for `git push origin %s` to %s.git" % (br, d)
              in decisions_md(d), decisions_md(d))
        rc, out = run(script, ["--hook"], d, push_ev(d, line, picked="Not yet"))
        check("a later Not yet removes the pass, said", rc == 0 and mandate(d, "PUSHPASS") is None
              and "earlier one was removed" in out, out)
        d = started(root, "pq2")
        rc, out = run(script, ["--hook"], d, push_ev(d, line.replace(line[-40:], "0" * 40)))
        check("a sha that is not the ref's now -> no pass, said", rc == 0 and mandate(d, "PUSHPASS") is None
              and "is not at" in out, out)
        d = started(root, "pq3")
        rc, out = run(script, ["--hook"], d, push_ev(d, "push it"))
        check("no devproc push line -> no pass, said", rc == 0 and mandate(d, "PUSHPASS") is None
              and "exactly one line" in out, out)
        d = started(root, "pq4")
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line, picked="Push (devproc) (Recommended)"))
        check("the label marked (Recommended) counts", rc == 0 and mandate(d, "PUSHPASS") is not None, out)
        d = started(root, "pq5")
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line, picked="yes push"))
        check("a typed Push answer -> no pass, said", rc == 0 and mandate(d, "PUSHPASS") is None
              and "so no push pass was recorded" in out, out)
        d = started(root, "pq6")
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        other = {"question": "And again?\n" + line, "header": "Push", "options": []}
        rc, out = run(script, ["--hook"], d, push_ev(d, line, extra=[other]))
        check("two Push questions -> no pass", rc == 0 and mandate(d, "PUSHPASS") is None, out)
        d = started(root, "pq7", status="closed 2026-12-05T10:00:00+07:00 at abc")
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line))
        check("no open task -> no pass, said", rc == 0 and mandate(d, "PUSHPASS") is None
              and "not open" in out, out)
        d = started(root, "pq8")
        line = "devproc push: nosuch %s=%s" % (br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line))
        check("an unknown remote -> no pass, said", rc == 0 and mandate(d, "PUSHPASS") is None
              and "no remote nosuch" in out, out)
        d = started(root, "pq9")
        sh("git", "tag", br, cwd=d)
        line = "devproc push: origin %s=%s" % (br, rev(d, "refs/heads/" + br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line))
        check("a name that is a branch and a tag -> no pass", rc == 0 and mandate(d, "PUSHPASS") is None
              and "not exactly one branch or tag" in out, out)
        d = started(root, "pq10")
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line, extra=[]).replace('"header": "Push"', '"header": "Mode"'))
        check("a Push label under the Mode header -> no pass", mandate(d, "PUSHPASS") is None, out)
        # review round 1: S2, a refused later click removes the earlier pass; S3, push-steering settings
        d = started(root, "pq11")
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        run(script, ["--hook"], d, push_ev(d, line))
        had = mandate(d, "PUSHPASS") is not None
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc push: origin main=" + "0" * 40))
        check("S2 a refused later Push click removes the earlier pass", had and rc == 0
              and mandate(d, "PUSHPASS") is None and "is not at" in out, out)
        for name, key, val in (("pq12", "remote.origin.push", "refs/heads/%s:refs/heads/prod" % br),
                               ("pq13", "url./elsewhere/.pushInsteadOf", "/"),
                               ("pq14", "push.followTags", "true"),
                               ("pq15", "submodule.recurse", "true")):
            d = started(root, name)
            sh("git", "config", key, val, cwd=d)
            line = "devproc push: origin %s=%s" % (br, rev(d, br))
            rc, out = run(script, ["--hook"], d, push_ev(d, line))
            check("S3 %s set -> no pass, said" % key, rc == 0 and mandate(d, "PUSHPASS") is None
                  and "change where or what" in out, out)
        # review round 3: a URL with credentials is printed without them (note and gate line)
        d = started(root, "pq16")
        sh("git", "remote", "set-url", "origin", "https://u1:" + "t0ken" + "@example.invalid/r.git", cwd=d)  # split: the leak scan
        line = "devproc push: origin %s=%s" % (br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line))
        check("a URL's user:token is not printed", rc == 0 and mandate(d, "PUSHPASS") is not None
              and "goes to https://example.invalid/r.git" in out and "t0ken" not in out
              and "t0ken" not in decisions_md(d), out)
    finally:
        shutil.rmtree(root)
    print("unattended-test: %d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


def mutants():
    src = open(SCRIPT).read()
    tmp = tempfile.mkdtemp(prefix="devproc-unattended-mutants-")
    bad = 0
    try:
        for i, (label, old, new) in enumerate(MUTANTS, 1):
            if src.count(old) != 1:
                print("BAD  %-40s the change does not apply (found %d times)" % (label, src.count(old)))
                bad += 1
                continue
            p = os.path.join(tmp, "m%d.py" % i)
            with open(p, "w") as f:
                f.write(src.replace(old, new))
            r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), p], capture_output=True, text=True)
            caught = r.returncode == 1
            bad += not caught
            print("%s  %-40s %s" % ("ok " if caught else "BAD", label, (r.stdout.strip().splitlines() or ["?"])[-1]))
    finally:
        shutil.rmtree(tmp)
    print("unattended mutants: %d/%d caught" % (len(MUTANTS) - bad, len(MUTANTS)))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--mutants"]:
        sys.exit(mutants())
    sys.exit(cases(os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else SCRIPT))
