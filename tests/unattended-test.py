#!/usr/bin/env python3
"""Tests for plugin/scripts/unattended.py, the owner's switch for unattended mode.

usage: unattended-test.py [UNATTENDED_PY]     run the cases (default: the repo's script)
       unattended-test.py --mutants [-j N]    each planted defect in a copy must turn the cases red
                                              (after a control run; N at a time, default the CPUs up to 8)
Exit 0 = every case passed (or every mutant was caught); 1 = a case failed or a mutant survived;
2 = usage. A mutant is caught only with exit 1 and a first red case that is no crash.
"""
import concurrent.futures
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "plugin", "scripts", "unattended.py")
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull)
ENV.pop("CLAUDE_PROJECT_DIR", None)  # item 70: the hooks read it; a test never reaches the real project (M-10)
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
    # item 45: planted so the copy runs on (with no origin it pushes nowhere) instead of crashing on urls[0]
    ("no origin accepted", '    if not common or len(urls) != 1:\n', '    urls = urls or [""]\n    if not common or len(urls) != 1:\n'),
    ("deploy branch accepted", '"develop", "dev", "trunk", ', ""),
    ("push destination not the task branch", '"HEAD:refs/heads/" + m["branch"]], cwd, dry)', '"HEAD:refs/heads/main"], cwd, dry)'),
    ("push follows tags", '["git", "push", "--no-follow-tags", "--recurse-submodules=no", m["pushurl"],\n              "HEAD:',
     '["git", "push", "--recurse-submodules=no", m["pushurl"],\n              "HEAD:'),
    ("push keeps GIT_* variables", "    return subprocess.run(cmd, cwd=cwd, env=clean_env()).returncode", "    return subprocess.run(cmd, cwd=cwd).returncode"),
    ("config change not checked", "    if fingerprint(cwd) != m.get(\"fingerprint\"):\n", "    if False:\n"),
    ("hooks not in the fingerprint", "            if name.endswith(\".sample\") or not os.path.isfile(p):", "            if True:"),
    ("only one push URL not required", "    if not common or len(urls) != 1:", "    if not common or not urls:"),
    ("pr repo not passed", '["gh", "pr", "create", "--repo", m["ghrepo"], ', '["gh", "pr", "create", '),
    ("push off the task branch", '    if git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD") != m["branch"]:', "    if False:"),
    ("push without --recurse-submodules=no", '"--no-follow-tags", "--recurse-submodules=no", m["pushurl"],\n              "HEAD:',
     '"--no-follow-tags", m["pushurl"],\n              "HEAD:'),
    ("remote under a URL allowed", '    if any(re.search(r"[:/]", ln[len("remote."):ln.rindex(".")])', '    if False and any(re.search(r"[:/]", ln[len("remote."):ln.rindex(".")])'),
    ("insteadOf not checked", '    if any(v and m["pushurl"].startswith(v)', '    if False and any(v and m["pushurl"].startswith(v)'),
    ("repo not checked", '    if not common or os.path.realpath(common) != m.get("repo"):', '    if False:'),
    ("push URL not checked in valid", '    if not m.get("pushurl") or push_urls(cwd) != [m["pushurl"]]:', '    if False:'),
    ("body file not checked", '    if not os.path.isfile(os.path.join(cwd, a.body_file)):', '    if False:'),
    ("ship pushes before checking the PR", '    args, o = ship_opts(args)\n    cmd = pr_cmd(root, cwd, args, "ship")\n',
     '    args, o = ship_opts(args)\n    push(root, cwd, dry)\n    cmd = pr_cmd(root, cwd, args, "ship")\n'),
    ("ship opens the PR after a failed push", "    rc = push(root, cwd, dry)\n    if rc:\n        return rc\n",
     "    rc = push(root, cwd, dry)\n    if False:\n        return rc\n"),
    ("ship skips the push", "    rc = push(root, cwd, dry)\n    if rc:\n        return rc\n", "    rc = 0\n    if rc:\n        return rc\n"),
    ("ship hides a failed PR after the push", "    if rc:  # the branch is on origin now", "    if False:  # the branch is on origin now"),
    ("ship not dispatched", "            return 1 if ship(root, cwd, argv[1:], dry) else 0", "            return 0"),
    ("base not checked", '    if a.base is not None and not re.match', '    if False and a.base is not None and not re.match'),
    ("status keeps a stale mandate", "    except Refused as e:\n        try:\n            os.remove(path)\n",
     "    except Refused as e:\n        try:\n            pass\n"),
    # item 25/27 (0.2.16): the three Mode labels, autonomous, pause; on/off removed
    # item 44: a Mode question with another question in the prompt gets no default, so this check still guards it
    ("autonomous without a Range", '    if mode == "autonomous" and not range_set(root, task):', "    if False:"),
    ("step-gated keeps the switch files", "    else:\n        remove(root, MANDATE)\n        remove(root, AUTONOMOUS)\n",
     "    else:\n        pass\n"),
    ("unattended keeps autonomous", "        m = switch_on(root, by, cwd)\n        remove(root, AUTONOMOUS)\n",
     "        m = switch_on(root, by, cwd)\n"),
    ("pause keeps the switch", "    remove(root, MANDATE)\n    remove(root, AUTONOMOUS)\n    write_json(os.path.join(root, PAUSED)",
     "    write_json(os.path.join(root, PAUSED)"),
    ("pause without a reason", "    if not reason.strip():\n        raise Refused", "    if False:\n        raise Refused"),
    ("pause forgets the previous mode", '"previous": previous,  # S-1 (D-03)', '"previous": None,  # S-1 (D-03)'),
    ("restore keeps the pause record", "    remove(root, PAUSED)\n    # review round 1 of item 33: a Mode line",
     "    # review round 1 of item 33: a Mode line"),
    ("on/off still accepted", 'argv[0] not in ("status", "pause", "push", "pr", "ship", "gate")',
     'argv[0] not in ("status", "pause", "push", "pr", "ship", "gate", "on", "off")'),
    ("Mode line not set",
     '    warn = "" if set_mode_line(root, task, "%s  (set by the owner\'s Mode answer at %s)" % (mode, now())) else (',
     '    warn = "" if True else ('),
    ("two Mode answers accepted", "    elif len(picked) != 1 or len(given) != 1:", "    elif not picked:"),
    ("Recommended mark not stripped", 'return LABELS.get(re.sub(r"\\s*\\(Recommended\\)\\s*$", "", answer.strip()))',
     "return LABELS.get(answer.strip())"),
    ("a typed Mode answer said nothing", "    if not given:\n        note = (", "    if not picked:\n        note = ("),
    ("pause takes another task's switch", '        if m is not None and m.get("task") == task:', "        if m is not None:"),
    ("gate lines not written", '            os.write(fd, ("%s- %s %s\\n"', '            (fd, ("%s- %s %s\\n"'),
    # item 45: re-planted: the error is swallowed, the note dropped (ZeroDivisionError let it crash instead)
    ("a write failure lost silently", "    notes = (([note] if note else [])",
     "    notes = (([note] if note and 'could not be written' not in note else [])"),
    ("status keeps a stale autonomous switch", '        if a.get("task") == task:', "        if True:"),
    # item 25 (0.2.17): the Push click pass
    ("push header not checked", 'if isinstance(q, dict) and q.get("header") == PUSH_HEADER]', "if isinstance(q, dict)]"),
    ("push label not checked", 're.sub(r"\\s*\\(Recommended\\)\\s*$", "", a.strip()) == PUSH_LABEL]', "a]"),
    ("push Recommended mark not stripped", 're.sub(r"\\s*\\(Recommended\\)\\s*$", "", a.strip()) == PUSH_LABEL]',
     "a.strip() == PUSH_LABEL]"),
    ("two Push questions accepted", "    if len(pushes) != 1 or len(picked) != 1:", "    if not picked:"),
    ("push sha not checked", "        if not same_id(sha, sha_now):", "        if False:"),
    ("push ambiguous name accepted", "    return found[0] if len(found) == 1 else None", "    return found[0] if found else None"),
    ("another Push answer keeps the pass", "        gone = remove(root, PUSHPASS)\n        gone = remove(root, RELEASEPASS)",
     "        gone = False\n        gone = remove(root, RELEASEPASS)"),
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
    ("push pass never expires", '"fingerprint": fingerprint(cwd), "at": now(), "expires": int(time.time()) + PASS_SECONDS,\n',
     '"fingerprint": fingerprint(cwd), "at": now(), "expires": int(time.time()) + 10 ** 6,\n'),
    # item 35 (D-02): Mode + Mandate in one prompt
    ("mandate header not checked", 'if isinstance(q, dict) and q.get("header") == MANDATE_HEADER]',
     'if isinstance(q, dict) and q.get("header") in (MANDATE_HEADER, HEADER)]'),
    ("mandate not written before the switch", '            if mandates and picked[0] != "step-gated":  # the mandate first',
     '            if False:  # the mandate first'),
    ("mandate written for step-gated", '            if mandates and picked[0] != "step-gated":  # the mandate first',
     '            if mandates:  # the mandate first'),
    ("mandate lines not folded", '    t = " ".join(re.sub(r"\\s*\\(Recommended\\)\\s*$", "", answer.strip()).split())[:500]',
     '    t = re.sub(r"\\s*\\(Recommended\\)\\s*$", "", answer.strip())[:500]'),
    ("mandate keeps the Recommended mark", '    t = " ".join(re.sub(r"\\s*\\(Recommended\\)\\s*$", "", answer.strip()).split())[:500]',
     '    t = " ".join(answer.strip().split())[:500]'),
    # item 45: planted where an empty answer becomes text, so no later check crashes on None
    ("empty mandate counted as an answer", "    return t or None\n", "    return t\n"),
    ("two Mandate answers accepted", "(len(mandates) != 1 or mandate_text", "(False or mandate_text"),
    ("a Mandate answer alone said nothing", 'recorded." if mandates else None)', 'recorded." if False else None)'),
    # item 43: gate lines with the clock's time
    ("43 clicks not recorded", "            gate_line(root, task, click_line(q, a))", "            pass"),
    ("43 lines for special questions all or nothing", '                         and not any(t.startswith(special[q.get("header")]) for t in own)], answers)',
     "                         and not own], answers)"),
    ("43 a switch's click recorded twice", '                         and not any(t.startswith(special[q.get("header")]) for t in own)], answers)',
     "                         ], answers)"),
    ("43 a multiSelect answer read as typed", 'offered = picked in labels or (bool(q.get("multiSelect")) and all(p in labels for p in parts))',
     "offered = picked in labels"),
    ("43 a line glued to an unfinished one", '            ends_open = st.st_size > 0 and os.pread(fd, 1, st.st_size - 1) != b"\\n"',
     "            ends_open = False"),
    ("43 gate --dry-run writes", '    if dry:\n        return "devproc: would write', '    if False:\n        return "devproc: would write'),
    ("43 the typographic apostrophe passes", "the\\s*owner['’]s", "the\\s*owner's"),
    ("43 gate says written when it was not", '    if len(WRITTEN) == before:\n        raise Refused("DECISIONS.md',
     '    if False:\n        raise Refused("DECISIONS.md'),
    ("43 a refused switch's clicks not recorded",
     '    record_clicks(root, [q for q in questions if isinstance(q, dict) and q.get("header") in special\n',
     '    (lambda *a: 0)(root, [q for q in questions if isinstance(q, dict) and q.get("header") in special\n'),
    ("43 a typed answer not marked", '"" if offered else "typed: "', '""'),
    ("43 the answer not folded", "json.dumps(one_line(answer, 200), ensure_ascii=False)",
     "json.dumps(answer, ensure_ascii=False)"),
    ("43 clicks recorded without an open task", "        task = open_task(root)\n    except Refused:\n        return 0\n    n = 0",
     '        task = open(os.path.join(root, ".claude", "devproc", "CURRENT")).read().strip()\n'
     "    except OSError:\n        return 0\n    n = 0"),
    ("43 a typed time", '"\\n" if ends_open else "", now(), ', '"\\n" if ends_open else "", "2026-12-06T18:07:xx", '),
    ("43 gate may forge the hook",
     "    if re.search(r\"(?i)recorded\\s*by\\s*the\\s*hook|the\\s*owner['’]s\\s*(?:\\S+\\s+)?answer\", t):",
     "    if False:"),
    ("43 gate not marked the agent's", '"%s (written by the agent: devproc gate)" % t', "t"),
    ("43 an empty gate line", '    if not t:\n        raise Refused("the gate text is empty")',
     '    if False:\n        raise Refused("the gate text is empty")'),
    ("43 the pause line not marked", ' (written by the agent: devproc pause)"', '"'),
    # item 44 (D-01, D-02): a Mode answer alone with an empty Range means the whole task
    ("44 no default Range", "                if not range_set(root, task):\n                    odd = range_elsewhere",
     "                if False:\n                    odd = range_elsewhere"),
    ("44 the default overwrites a Range",
     "                if not range_set(root, task):\n                    odd = range_elsewhere",
     "                if True:\n                    odd = range_elsewhere"),
    ("44 the default names merge", 'DEFAULT_RANGE = "Whole task to close ask · retries 2 · no extra stops"',
     'DEFAULT_RANGE = "Whole task to close ask · retries 2 · no extra stops · merge · release"'),
    ("44 the default's gate line not written", "            if default:\n                gate_line(",
     "            if False:\n                gate_line("),
    ("44 a default for step-gated",
     '            elif picked[0] != "step-gated" and len([q for q in questions if isinstance(q, dict)]) == 1:',
     '            elif len([q for q in questions if isinstance(q, dict)]) == 1:'),
    # review round 1 of item 44
    ("44 a default with other questions",
     '            elif picked[0] != "step-gated" and len([q for q in questions if isinstance(q, dict)]) == 1:',
     '            elif picked[0] != "step-gated":'),
    ("44 a Range in another form overwritten", "                    odd = range_elsewhere(root, task)",
     "                    odd = None"),
    ("44 a Range outside the Mandate section read", '            inside = bool(re.match(r"##[ \\t]+Mandate\\b", line))',
     "            inside = True"),
    ("44 a failed file write keeps the default", "            except (Refused, OSError):  # review round 1",
     "            except Refused:  # review round 1"),
    ("44 a refused default kept", "                if old is not None:\n                    set_range(root, task, old)",
     "                if old is not None and not default:\n                    set_range(root, task, old)"),
    # item 41 (F-25)
    ("41 any Mandate text taken", 'and not mandate_is_range(mandate_qs[0], mandates[0]):', "and False:"),
    ("41 a typed question taken", '("?" not in text and not ASKS', '(True and not ASKS'),
    ("41 a question word first taken", "and not ASKS.search(text) and", "and"),
    ("41 a phone apostrophe not read", "need)n['’]?t)", "need)n'?t)"),
    ("41 'do' read as a question", "shall|does|did|is|are|", "shall|do|does|did|is|are|"),
    ("41 a negated range taken", "and not NEGATES_RANGE.search(text)\n", "\n"),
    ("41 'unit N' not a range", r'r"(?i)\bunits?[ \t]*\d|\ball', r'r"(?i)\bxunits?[ \t]*\d|\ball'),
    ("41 'all units' not a range", r'|\ball[ \t]+units\b|', r'|\bxall[ \t]+units\b|'),
    ("41 'whole task' not a range", r'|\b(?:whole|entire|full)[ \t]+task\b")', r'|\bx(?:whole|entire|full)[ \t]+task\b")'),
    ("41 an offered label not taken", "return text in offered or (", "return False or ("),
    ("41 no range needed in typed text", 'and bool(NAMES_RANGE.search(text)))', 'and True)'),
    ("old Range not in the gate line", '"; was: %s" % old if old else ""', '""'),
    ("Range line not replaced in place", "    if old:\n        s = RANGE_SUB.sub", "    if False:\n        s = RANGE_SUB.sub"),
    ("mandate gate line not written", '                gate_line(root, task, "mandate: \\"%s\\" (the owner\'s Mandate',
     '                (root, task, "mandate: \\"%s\\" (the owner\'s Mandate'),
    ("a refused switch keeps the new Range", "                if old is not None:\n                    set_range(root, task, old)",
     "                if False:\n                    set_range(root, task, old)"),
    # item 45: the gate line written before the switch, so a refused switch still records it (no crash)
    ("mandate gate line before the switch",
     "            try:\n                note = set_mode(root, picked[0], cwd, \"the owner's choice prompt\")",
     "            if old is not None and not default:\n                gate_line(root, task, \"mandate: \\\"%s\\\" "
     "(the owner's Mandate answer, recorded by the hook)\" % text)\n"
     "            try:\n                note = set_mode(root, picked[0], cwd, \"the owner's choice prompt\")"),
    # item 35: the Post click pass
    ("post header not checked", 'if isinstance(q, dict) and q.get("header") == POST_HEADER]', "if isinstance(q, dict)]"),
    ("post label not checked", "zip(posts, labels) if lab in POST_LABELS]", "zip(posts, labels) if lab]"),
    ("two Post questions accepted", "    if len(posts) != 1 or len(picked) != 1:", "    if not picked:"),
    ("another Post answer keeps the pass", "        gone = remove(root, POSTPASS)", "        gone = False"),
    ("post pass without an open task", "    task = open_task(root)\n    lines = [(item", '    task = "t"\n    lines = [(item'),
    ("post config not pinned", '"config": file_sha256(config)', '"config": None'),
    ("post pass never expires", '"expires": int(time.time()) + PASS_SECONDS,\n         "question": hashlib.sha256(question.encode()).hexdigest(), "closes": closes}',
     '"expires": int(time.time()) + 10 ** 6,\n         "question": hashlib.sha256(question.encode()).hexdigest(), "closes": closes}'),
    ("post gate line not written", '    gate_line(root, task, "post: ', '    (root, task, "post: '),
    ("post note not given", "             + ([post_note(root, posts)] if posts else [])\n", "             + []\n"),
    # item 35: commit + push in one click
    ("commit+push line not read", "    nexts = COMMIT_PUSH_LINE.findall(question)", "    nexts = []"),
    ("commit+push: two lines accepted", "    if len(lines) + len(nexts) != 1:", "    if not lines and not nexts:"),
    ("commit+push: parent not checked", "        if not same_id(parent, parent_now):", "        if False:"),
    ("commit+push: staged tree not checked", "        if not same_id(tree, tree_now):", "        if False:"),
    ("33: a Mode line of autonomous or unattended not read", '    if said not in ("autonomous", "unattended"):\n'
     "        return None", "    if True:\n        return None"),
    ("33: the Mode line read in capitals only", 'words[0].strip("`*_.,;:").lower() if words', 'words[0].strip("`*_.,;:") if words'),
    ("33: a quoted Mode word not read (round 1)", 'words[0].strip("`*_.,;:").lower() if words', 'words[0].lower() if words'),
    ("33: the lost note after the quiet rules (round 1)",
     "    lost = lost_switch(root, task)\n    if lost:  # item 33 (D-01): every turn's end",
     "    if ev.get(\"background_tasks\") or owner_command(ev.get(\"last_assistant_message\")):\n        return 0\n"
     "    lost = lost_switch(root, task)\n    if lost:  # item 33 (D-01): every turn's end"),
    ("33: pause records another mode than the lost one (round 1)", "        previous = lost[0]", '        previous = "unattended"'),
    ("33: pause gives no reason for a lost switch (round 1)",
     '        reason = "the %s switch file was lost (TASK.md still said %s); %s" % (previous, previous, reason)',
     "        reason = reason"),
    ("33: a failed Mode line write not said (round 1)", "        LINE_WARN % (task, mode))", '        "")'),
    # S-1 (review round 2 of item 33, D-03)
    ("33 S-1: the temp file at a fixed name, a link there followed",
     '    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".devproc-tmp",\n'
     "                               dir=os.path.dirname(path))",
     '    tmp = path + ".tmp"\n    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)'),
    ("33 S-1: a linked task folder written",
     '    if os.path.realpath(tdir) != os.path.join(os.path.realpath(dp), "tasks", task):\n        raise OSError(',
     "    if False:\n        raise OSError("),
    ("33 S-1: a TASK.md link swapped in after the check is read (round 3)",
     "    fd = os.open(task_file(root, task), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)",
     "    fd = os.open(task_file(root, task), os.O_RDONLY | os.O_NONBLOCK)"),
    ("33 S-1: a switch on a TASK.md that cannot be read safely (round 4)",
     '    if mode != "step-gated":  # S-1 (review round 4)', '    if False:  # S-1 (review round 4)'),
    ("33 S-1: a pipe at TASK.md read (round 3)", "        if not stat.S_ISREG(os.fstat(fd).st_mode):\n            raise OSError(\"TASK.md",
     "        if False:\n            raise OSError(\"TASK.md"),
    ("33: a rewritten file made 0600 (round 3)", "        os.fchmod(fd, mode)\n", "        pass\n"),
    ("33: a rewritten file loses its old mode (round 3)", "            return stat.S_IMODE(st.st_mode)\n", "            pass\n"),
    ("33: a new file made 0600 (round 3)", "    return 0o666 & ~mask\n", "    return 0o600\n"),
    ("33 S-1: the append follows a link","os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW",
     "os.O_RDWR | os.O_APPEND | os.O_CREAT"),
    ("33: pause's failed Mode line write not said (round 2)", '        LINE_WARN % (task, "step-gated"))', '        "")'),
    ("33: the 'already lost' word for a switch that was there (round 1)",
     "    from_lost = previous is None and lost is not None", "    from_lost = lost is not None"),
    ("33: another task's switch backs the Mode line", "        if m is not None and m.get(\"task\") == task:\n"
     "            return name", "        if m is not None:\n            return name"),
    ("33: the Stop hook says nothing of a lost switch", "    if lost:  # item 33 (D-01): every turn's end",
     "    if False:  # item 33 (D-01): every turn's end"),
    ("33: the lost-switch note only on a turn without a prompt",
     "    lost = lost_switch(root, task)\n    if lost:  # item 33 (D-01): every turn's end",
     "    names = turn_tools(ev.get(\"transcript_path\"), ev.get(\"prompt_id\"))\n"
     "    lost = lost_switch(root, task) if names and names[-1] != ASK_TOOL else None\n"
     "    if lost:  # item 33 (D-01): every turn's end"),
    ("33: status says nothing of a lost switch", "    if lost:  # item 33 (D-01)\n        lines.append",
     "    if False:  # item 33 (D-01)\n        lines.append"),
    ("33: pause with a lost switch: nothing to pause", "    if from_lost:  # item 33", "    if False:  # item 33"),
    ("51: any id accepted", "    return isinstance(now, str) and now.startswith(given)", "    return isinstance(now, str)"),
    ("51: a 12-character id not read", 'GIT_ID = r"[0-9a-f]{12}(?:[0-9a-f]{28})?"', 'GIT_ID = r"[0-9a-f]{40}"'),
    ("51: the short tree recorded, not the full one",
     '        nxt = {"ref": full, "tree": tree_now, "parent": parent_now}',
     '        nxt = {"ref": full, "tree": tree, "parent": parent}'),
    ("51: the short ref id recorded, not the full one", "        refs[full] = sha_now", "        refs[full] = sha"),
    ("51: notes=run/<file> not read", 'notes=([0-9a-f]{64}|" + RUN_FILE', 'notes=([0-9a-f]{64}|x" + RUN_FILE'),
    ("51: the notes file not hashed", "            notes_file, notes = notes, run_file_sha256(root, task, notes)",
     "            notes_file = notes"),
    ("51: the notes path not in the note", "task_path(task, notes_file)", "notes_file"),
    ("51: a link or .. in a run/ path read", "    if os.path.realpath(path) != path:", "    if False:"),
    ("51: run/ itself resolved before the compare (round 1)",
     '    path = os.path.join(os.path.realpath(root), ".claude", "devproc", "tasks", task, *rel.split("/"))',
     '    path = os.path.join(os.path.realpath(os.path.join(root, ".claude", "devproc", "tasks", task, "run")), '
     '*rel.split("/")[1:])'),
    ("51: the open follows a link (round 1)", "fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n"
     "    except OSError:\n        raise Refused(", "fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)\n"
     "    except OSError:\n        raise Refused("),
    ("51: the open blocks on a FIFO (round 1)", "fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n"
     "    except OSError:\n        raise Refused(", "fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)\n"
     "    except OSError:\n        raise Refused("),
    ("51: a run/ entry that is not a regular file read", "not stat.S_ISREG(st.st_mode) or ", ""),
    ("51: a run/ file over 2 MiB read", " or st.st_size > RUN_FILE_MAX", ""),
    ("51: post file=run/<path> not read", '|file=(" + RUN_FILE', '|nofile=(" + RUN_FILE'),
    ("51: the post file not hashed", "        sha = run_file_sha256(root, task, rel)", "        sha = rel"),
    ("51: the post file's path not in the note", 'task_path(task, e["file"]) if e["file"] else',
     'e["file"] if e["file"] else'),
    ("commit+push: checkout not checked", ' or git(cwd, "symbolic-ref", "--quiet", "HEAD") != full:', ":"),
    ("commit+push: next not recorded", '    if nxt:\n        p["next"] = nxt', '    if False:\n        p["next"] = nxt'),
    # items 39 + 41: ship --merge --release
    ("end: merge not in the Range accepted", '    if o["merge"] and not range_names(rng, "merge"):', "    if False:"),
    ("end: release not in the Range accepted", '        if not range_names(rng, "release"):', "        if False:"),
    ("end: plugin version not checked", '                if v != o["release"]:', "                if False:"),
    # item 65 (0.2.42): "Merge, no release" is two parts; the comma split read it as one negated part
    ("65: the Range split only at ·", 'for part in re.split(r"[·,;]", rng))', 'for part in re.split(r"[·]", rng))'),
    ("end: any tagger address", '        if not mail or not TAGGER_OK.match(mail.group(1).lower()):', "        if False:"),
    # review of items 39 + 41
    ("end: a negated Range part names it", " and not NEGATION.search(part) for part", " for part"),
    ("end: tagger by substring", "not TAGGER_OK.match(mail.group(1).lower())", '"noreply" not in mail.group(1).lower()'),
    ("end: tag on origin not checked", '    if tag and "refs/tags/" + tag in refs:', "    if False:"),
    ("end: base missing on origin taken", '    if "refs/heads/" + base not in refs:', "    if False:"),
    ("end: origin unread read as empty", '*(["refs/tags/" + tag] if tag else []))\n',
     '*(["refs/tags/" + tag] if tag else [])) or ""\n'),
    ("end: draft with merge taken", '    if end and "--draft" in cmd:', "    if False:"),
    ("end: PR base not the merged base", '    if end and "--base" not in cmd:', "    if False:"),
    ("end: Range split at /", 're.split(r"[·,;]", rng)', 're.split(r"[·,;/]", rng)'),
    ("end: option abbreviations taken", "allow_abbrev=False", "allow_abbrev=True"),
    ("end: --option=value taken", "    if odd:\n        raise", "    if False:\n        raise"),
    ("end: checked-out main moved", "if (old and not checked_out and", "if (old and"),
    ("end: local main with own commit moved", '"refs/heads/" + base) == old', '"refs/heads/" + base) is not None'),
    ("end: local main moved without fast-forward",
     '\n                and git(cwd, "merge-base", "--is-ancestor", old, end["sha"]) is not None)', ")"),
    ("end: title from the folder name", 'name = (ghrepo or "").rsplit("/", 1)[-1] or "release"',
     'name = os.path.basename(git(cwd, "rev-parse", "--show-toplevel") or "release")'),
    ("end: release failure without the warning", ' Finish the release by hand. "\n                  "Do not run ship again."',
     ' Finish the release by hand."\n                  ""'),
    ("end: main pushed with other tags", 'run(["git", "push", "--no-follow-tags", "--recurse-submodules=no", m["pushurl"],\n'
     '              "%s:refs/heads/%s"', 'run(["git", "push", "--recurse-submodules=no", m["pushurl"],\n'
     '              "%s:refs/heads/%s"'),
    ("end: release without merge accepted", '        if not (o["release"] and o["notes"] and o["merge"]):',
     '        if not (o["release"] and o["notes"]):'),
    ("end: main pushed with force", '"%s:refs/heads/%s" % (end["sha"], base)', '"+%s:refs/heads/%s" % (end["sha"], base)'),
    ("end: merge skipped", "            rc = merge_main(cwd, m, end, dry)\n", "            rc = 0\n"),
    ("end: release skipped", "            rc = release(cwd, m, end, o, dry)\n", "            rc = 0\n"),
    ("end: checks after the push", "    try:\n        end = check_end(", "    rc = push(root, cwd, dry)\n    try:\n        end = check_end("),
    # item 50: an owner-typed command in the turn's last text
    ("50: a slash command in the last text not read", '    if owner_command(ev.get("last_assistant_message")):\n        return 0\n', ""),
    ("50: a file path read as a command", 'OWNER_COMMAND_RX = re.compile(r"`/([A-Za-z][A-Za-z0-9_.:-]*)(?: [^`\\n]*)?`")',
     'OWNER_COMMAND_RX = re.compile(r"`/([^`]*)`")'),
    ("50: a slash command without backticks read", 'OWNER_COMMAND_RX = re.compile(r"`/([A-Za-z][A-Za-z0-9_.:-]*)(?: [^`\\n]*)?`")',
     'OWNER_COMMAND_RX = re.compile(r"/([A-Za-z][A-Za-z0-9_.:-]*)")'),
    ("50: arguments after the command not read", 'OWNER_COMMAND_RX = re.compile(r"`/([A-Za-z][A-Za-z0-9_.:-]*)(?: [^`\\n]*)?`")',
     'OWNER_COMMAND_RX = re.compile(r"`/([A-Za-z][A-Za-z0-9_.:-]*)`")'),
    ("50: a last message that is not text read", "    return isinstance(text, str) and any(",
     "    text = str(text)\n    return any("),
    ("50: agent skills read as owner commands (D-02)", "any(m.group(1) not in AGENT_SKILLS for m in",
     "any(m.group(1) for m in"),
    ("50: verify missing from the agent skills", '("verify", "decision", "present",', '("decision", "present",'),
    ("50: start missing from the agent skills", '"usage",\n                                                  "start"))',
     '"usage"))'),
    ("50: an agent skill in the text hides an owner command", "any(m.group(1) not in AGENT_SKILLS for m in",
     "OWNER_COMMAND_RX.search(text) is not None and all(m.group(1) not in AGENT_SKILLS for m in"),
    ("50: the note does not name the plain-text rule", "is no choice prompt: name it in plain text, in backticks. An action",
     "is no choice prompt. An action"),
    # 0.2.40 (D-02 of task 2026-12-17-short-prompts): a shell command the owner types here
    ("0.2.40: a `! <command>` not read", "        isinstance(text, str) and OWNER_SHELL_RX.search(text) is not None)",
     "        False)"),
    ("0.2.40: a ! outside backticks read", 'OWNER_SHELL_RX = re.compile(r"`! [^`\\s][^`\\n]*`")',
     'OWNER_SHELL_RX = re.compile(r"! [^`\\s][^`\\n]*")'),
    ("0.2.40: a ! with no command read", 'OWNER_SHELL_RX = re.compile(r"`! [^`\\s][^`\\n]*`")',
     'OWNER_SHELL_RX = re.compile(r"`![^`\\n]*`")'),
    ("0.2.40: a last message that is not text read for !", "        isinstance(text, str) and OWNER_SHELL_RX.search(text) is not None)",
     "        OWNER_SHELL_RX.search(str(text)) is not None)"),
    ("0.2.40: the note does not name the ! command", '"`! <command>`) is no choice prompt', '") is no choice prompt'),
    # item 62 (0.2.41, F-62): the owner's steps under a `YOUR STEPS:` line, no "done?" wait prompt
    ("62: a YOUR STEPS line not read", "        isinstance(text, str) and OWNER_STEPS_RX.search(text) is not None)",
     "        False)"),
    ("62: YOUR STEPS read in the middle of a line", 'OWNER_STEPS_RX = re.compile(r"^YOUR STEPS:", re.M)',
     'OWNER_STEPS_RX = re.compile(r"YOUR STEPS:")'),
    ("62: only the first line read for YOUR STEPS", 'OWNER_STEPS_RX = re.compile(r"^YOUR STEPS:", re.M)',
     'OWNER_STEPS_RX = re.compile(r"^YOUR STEPS:")'),
    ("62: YOUR STEPS read in any case", 'OWNER_STEPS_RX = re.compile(r"^YOUR STEPS:", re.M)',
     'OWNER_STEPS_RX = re.compile(r"^YOUR STEPS:", re.M | re.I)'),
    ("62: the note asks the wait prompt again", 'An action only the owner can "\n'
     '             "do outside the session is no choice prompt either, never a \\"done?\\" wait: end the turn with a line "\n'
     '             "`YOUR STEPS:` and the steps under it in plain text, numbered. ',
     'For an action only the owner can do: \\"Done, go on (Recommended)\\" / \\"Not yet\\". '),
    # item 67 (0.2.44, F-66): a later turn while the same steps wait points back with one STILL WAITING line
    ("67: a STILL WAITING line not read", "        isinstance(text, str) and STILL_WAITING_RX.search(text) is not None)",
     "        False)"),
    ("67: STILL WAITING read in the middle of a line", 'STILL_WAITING_RX = re.compile(r"^STILL WAITING:", re.M)',
     'STILL_WAITING_RX = re.compile(r"STILL WAITING:")'),
    ("67: STILL WAITING read in any case", 'STILL_WAITING_RX = re.compile(r"^STILL WAITING:", re.M)',
     'STILL_WAITING_RX = re.compile(r"^STILL WAITING:", re.M | re.I)'),
    # item 68 (0.2.45, D-01): config.json "endWithPrompt": false turns the end-with-a-prompt note off
    ("68: the switch not read", "    if not end_with_prompt(root):", "    if False:"),
    ("68: any false value turns it off", 'cfg.get("endWithPrompt") is False)', 'not cfg.get("endWithPrompt", True))'),
    ("68: the string false turns it off", 'cfg.get("endWithPrompt") is False)',
     'cfg.get("endWithPrompt") in (False, "false"))'),
    ("68: an unreadable config turns it off", "    except (OSError, ValueError):\n        return True\n",
     "    except (OSError, ValueError):\n        return False\n"),
    # item 70 (0.2.47): the hooks fall back to CLAUDE_PROJECT_DIR when the session's folder left the project
    ("70: CLAUDE_PROJECT_DIR not read", '    project = os.environ.get("CLAUDE_PROJECT_DIR")', "    project = None"),
    ("70: CLAUDE_PROJECT_DIR before the cwd",
     "    for path in [cwd] + ([project] if project and os.path.isabs(project) else []):",
     "    for path in ([project] if project and os.path.isabs(project) else []) + [cwd]:"),
    ("70: a relative CLAUDE_PROJECT_DIR read", "([project] if project and os.path.isabs(project) else [])",
     "([project] if project else [])"),
    ("70: git steps run in the folder outside", "            return root, path, None", "            return root, cwd, None"),
    # review round 1: a git that cannot answer stops the lookup, and the note says why
    ("70: a git failure falls back", '            return None, path, "git"', "            continue"),
    ("70: the git note names the session's folder", '            return None, path, "git"',
     '            return None, cwd, "git"'),
    ("70: the note does not say git failed", "NO_ROOT_NOTE[why] % cwd", 'NO_ROOT_NOTE["none"] % cwd'),
    ("70: no note when nothing was recorded", "        if given or pushes or mandates or posts or closes:  # item 70",
     "        if False:  # item 70"),
    ("70: the Stop hook reads the cwd only", "        root = hook_root(ev)[0]",
     '        root = devproc_root(ev.get("cwd") or os.getcwd())'),
    # item 71 (0.2.48): one devproc post line for several items
    ("71: a list line not read", 'POST_ID + r"(?:[ \\t]*,[ \\t]*" + POST_ID + r")*)[ \\t]+"', 'POST_ID + r")[ \\t]+"'),
    ("71: only a list's first item posted", "for item in post_ids(ids)]", "for item in post_ids(ids)[:1]]"),
    ("71: ranges not expanded", "        m = POST_RANGE.fullmatch(part)", "        m = None"),
    ("71: a range's last item left out", "range(int(a), int(b) + 1)", "range(int(a), int(b))"),
    ("71: a reversed range read", 'b[0] == "0" or int(a) >= int(b)\n', 'b[0] == "0"\n'),
    ("71: leading zeros read", 'or a[0] == "0" or b[0] == "0" or', "or"),
    ("71: a range of any size read", "or int(b) - int(a) >= POST_IDS_MAX):", "or False):"),
    ("71: any number of items read", "    if len(lines) > POST_IDS_MAX:", "    if False:"),
    # review round 1: the largest allowed inputs pass; an unreadable line refuses; numbers over 9 digits refused
    ("71: the widest range refused", "int(b) - int(a) >= POST_IDS_MAX):", "int(b) - int(a) >= POST_IDS_MAX - 1):"),
    ("71: 50 items refused", "    if len(lines) > POST_IDS_MAX:", "    if len(lines) >= POST_IDS_MAX:"),
    ("71: an unreadable post line skipped",
     "    if len(POST_START.findall(question)) != len(POST_LINE.findall(question)):", "    if False:"),
    ("71: a post line not at a line's start skipped", 'POST_START = re.compile(r"devproc post:")',
     'POST_START = re.compile(r"(?m)^[ \\t>*`-]*devproc post:")'),
    ("71: a number over 9 digits read", "if (len(a) > 9 or len(b) > 9 or a[0]", "if (a[0]"),
    ("67: the note repeats the steps", 'do not repeat them: end with one line `STILL WAITING: <what>, "\n'
     '             "your steps from <time>, unchanged`. "',
     'repeat them. "'),
    # item 63 (0.2.41, F-61): the baseline commit in a .meta written as `head: <id>`
    ("63: head: <id> not read", 'm = re.fullmatch(r"(?:head:[ \\t]*)?([0-9a-f]{40})", lines[1].strip())',
     'm = re.fullmatch(r"([0-9a-f]{40})", lines[1].strip())'),
    ("63: any word before the id read", 'm = re.fullmatch(r"(?:head:[ \\t]*)?([0-9a-f]{40})", lines[1].strip())',
     'm = re.fullmatch(r"(?:\\w+:[ \\t]*)?([0-9a-f]{40})", lines[1].strip())'),
    ("63: a short id read", 'm = re.fullmatch(r"(?:head:[ \\t]*)?([0-9a-f]{40})", lines[1].strip())',
     'm = re.fullmatch(r"(?:head:[ \\t]*)?([0-9a-f]{12,40})", lines[1].strip())'),
    # item 40: the Stop hook
    ("stop: the choice prompt not checked", "    if not names or names[-1] == ASK_TOOL:", "    if not names:"),
    ("stop: a turn with no tool call noted", "    if not names or names[-1] == ASK_TOOL:",
     "    if names and names[-1] == ASK_TOOL:"),
    ("stop: background tasks ignored", '    if ev.get("background_tasks"):\n        return 0\n', ""),
    ("stop: stop_hook_active ignored", ' or ev.get("stop_hook_active") is not False:', ":"),
    ("stop: unattended not left out", '    if u is not None and u.get("task") == task:\n        return 0\n', ""),
    ("stop: any task's unattended switch quiets it", '    if u is not None and u.get("task") == task:',
     "    if u is not None:"),
    ("stop: the mode always step-gated", '    mode = "autonomous" if a is not None and a.get("task") == task else "step-gated"',
     '    mode = "step-gated"'),
    ("stop: the earlier turn's calls counted", "                return list(reversed(names))\n",
     "                return list(reversed(names + pending))\n"),
    ("stop: a subagent's calls counted", 'if not isinstance(e, dict) or e.get("isSidechain") or e.get("type")',
     'if not isinstance(e, dict) or e.get("type")'),
    ("stop: a skill's text ends the turn", "            elif e.get(\"promptId\") == prompt_id:\n",
     "            elif e.get(\"promptId\") == prompt_id and not e.get(\"isMeta\"):\n"),
    ("stop: the first turn not read", '    return list(reversed(names)) if seen.get("start") else None', "    return None"),
    ("stop: no prompt id taken as a match", ' or not isinstance(prompt_id, str) or not prompt_id:', ":"),
    ("stop: calls in one entry read in the wrong order", "pending.extend(b.get(\"name\") for b in reversed(c if",
     "pending.extend(b.get(\"name\") for b in (c if"),
    ("stop: the event name not checked", 'ev.get("hook_event_name") != "Stop" or ', ""),
    ("stop: a closed task noted", "        task = open_task(root)\n    except (Refused, OSError, ValueError,",
     "        task = open(os.path.join(root, \".claude\", \"devproc\", \"CURRENT\")).read().strip()\n"
     "    except (Refused, OSError, ValueError,"),
    # item 49: the tag and the notes in the commit+push click; the one-question close
    ("49: tag not recorded", '            nxt["tag"] = "refs/tags/" + tag\n', ""),
    ("49: an existing tag accepted", '            if (git(cwd, "rev-parse", "--verify", "-q", "refs/tags/" + tag) is not None',
     "            if (False"),
    ("49: tag name not checked",
     '            if tag.endswith(".lock") or ".." in tag or git(cwd, "check-ref-format", "refs/tags/" + tag) is None:',
     "            if False:"),
    ("49: tag not in the push", "([nexts[0][1]] + ([tag] if tag else []) if nexts else [])",
     "([nexts[0][1]] if nexts else [])"),
    ("49: release pass not written", "    if notes:  # item 49 (D-01)", "    if False:  # item 49 (D-01)"),
    ("49: release pass for any notes", '"tag": tag, "notes": notes,', '"tag": tag, "notes": None,'),
    ("49: release pass kept when the push pass write fails", "            remove(root, RELEASEPASS)  # no release pass",
     "            pass  # no release pass"),
    ("49: release pass without the remote", '"remote": remote, "tag": tag,', '"tag": tag,'),
    ("49: release tag form not checked", '            if not re.fullmatch(r"v[0-9][A-Za-z0-9._-]*", tag):', "            if False:"),
    ("49: a branch of the tag's name accepted",
     '                    or git(cwd, "rev-parse", "--verify", "-q", "refs/heads/" + tag) is not None):', "                    ):"),
    ("49: release pass kept on a new answer", "        gone = remove(root, RELEASEPASS) or gone", "        pass"),
    ("49: the close label not read", "zip(posts, labels) if lab in POST_LABELS]", "zip(posts, labels) if lab == POST_LABEL]"),
    ("49: the word to close given for Post alone", "    closes = label in (POST_CLOSE_LABEL, POST_CLOSE_DONE_LABEL)\n",
     "    closes = True\n"),
    # review round 1 of item 40
    ("stop: a line across read chunks split", "        parts = (f.read(step) + rest).split(b\"\\n\")\n",
     "        parts = f.read(step).split(b\"\\n\")\n"),
    ("stop: a cut-off read taken as the whole turn", '    return list(reversed(names)) if seen.get("start") else None',
     "    return list(reversed(names))"),
    ("stop: an unexpected error fails the hook", "        return stop_check(raw)\n    except Exception:",
     "        return stop_check(raw)\n    except KeyError:"),
    ("stop: the read limit not applied to the step", "        step = min(262144, pos, limit)\n",
     "        step = min(262144, pos)\n"),
    ("stop: an odd entry ends the read", '                c = msg.get("content") if isinstance(msg, dict) else None\n',
     '                c = msg.get("content")\n'),
    # items 36 + 42 (D-01): the close click closes the task; Done only for a shipped task and the Done label
    ("36: the close click does not close", "    closes = label in (POST_CLOSE_LABEL, POST_CLOSE_DONE_LABEL)\n",
     "    closes = False\n"),
    ("36: the record lacks the task", '    record[task] = {"at": at, "head": head}\n', ""),
    ("36: an existing record dropped", "                record = data if isinstance(data, dict) else {}\n",
     "                record = {}\n"),
    ("36: a CLOSED link read", "        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n        try:\n"
     "            if stat.S_ISREG(os.fstat(fd).st_mode):\n                with os.fdopen(fd, encoding=\"utf-8\") as f:\n",
     "        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)\n        try:\n"
     "            if stat.S_ISREG(os.fstat(fd).st_mode):\n                with os.fdopen(fd, encoding=\"utf-8\") as f:\n"),
    ("36: the Status line not written", "        write_file(tpath, s)\n    except OSError as e:", "        pass\n    except OSError as e:"),
    ("36: Mark closed not read", "    if label != CLOSE_LABEL:\n        return None\n", "    if True:\n        return None\n"),
    ("36: any Close answer closes", "    if label != CLOSE_LABEL:\n        return None\n",
     "    if not label:\n        return None\n"),
    ("36: Mark closed on a task not open", "        task = open_task(root)\n        text = close_task(root, task)\n",
     "        task = open(os.path.join(root, \".claude\", \"devproc\", \"CURRENT\")).read().strip()\n"
     "        text = close_task(root, task)\n"),
    ("42: an item named twice passes", "    if len({ln[0] for ln in lines}) != len(lines):\n", "    if False:\n"),
    ("42: a done line without the Done label", "    if wants_done and label != POST_CLOSE_DONE_LABEL:\n", "    if False:\n"),
    ("42: the Done label without a done line", "    if label == POST_CLOSE_DONE_LABEL and not wants_done:\n",
     "    if False:\n"),
    ("42: Done without the shipped check", '"done": bool(done) and ok,', '"done": bool(done),'),
    ("42: HEAD behind origin counts as shipped", "    if refs[base] != head:", "    if False:"),
    ("42: the release tag not checked", "    if tags and head not in {", "    if False and head not in {"),
    ("42: no v* tags read as not shipped", "    if tags and head not in {", "    if head not in {"),
    ("R3: a tag on a commit this clone lacks spoils the check",
     '    if tags and head not in {refs.get(t + "^{}", refs.get(t)) for t in tags}:',
     '    if tags and any(refs.get(t + "^{}", refs.get(t)) != head for t in tags):'),
    # review round 5: only v* tags count, output that is not UTF-8 is read
    ("R5: a non-v tag ending in refs/tags/v counts", 'ref.startswith("refs/tags/v")}', 'ref.startswith("refs/tags/")}'),
    ("R5: output that is not UTF-8 read strictly", 'errors="surrogateescape", ', ""),
    # review round 4 (D-07): the URL as ls-remote reads it, a %-encoded file:// path, a linked baseline .meta
    ("R4: the URL not resolved as ls-remote reads it", '    real = g("ls-remote", "--get-url", url).stdout.strip() or url',
     "    real = url"),
    # review round 8: only a plain file:///<path> is read (replaces the round 4, 6 and 7 defects of the %-decoding
    # and host-dropping code, which is gone)
    ("R8: a file:// URL with a host part read", '        if not local.startswith("/") or "%" in local',
     '        if "%" in local'),
    ("R8: a file:// URL with %xx read", 'local.startswith("/") or "%" in local or "[" in local:',
     'local.startswith("/") or "[" in local:'),
    ("R8: a file:// URL with [ ] read", ' or "%" in local or "[" in local:', ' or "%" in local:'),
    ("R6: a gate line encoded strictly", '"utf-8", "backslashreplace"))', '"utf-8"))'),
    ("R4: a linked baseline .meta read", "            fd = os.open(os.path.join(rdir, n), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)",
     "            fd = os.open(os.path.join(rdir, n), os.O_RDONLY | os.O_NONBLOCK)"),
    ("R3: a URL inside the project without a leading dot allowed",
     'None if "://" in real or re.match(r"[^/]*:", real) else real',
     'None if "://" in real or re.match(r"[^/]*:", real) or not real.startswith((".", "/")) else real'),
    ("R3: a URL starting with - allowed", '    if url.startswith("-") or real.startswith("-"):', "    if False:"),
    # D-03: read from origin, its HEAD's branch first, and an annotated tag by its commit
    ("D-03: origin's HEAD not read", '            default = sha[len("ref: "):].strip()\n', "            pass\n"),
    ("D-03: origin unreachable read as shipped", '    if r.returncode != 0:\n        return False, "origin could not be read',
     '    if False:\n        return False, "origin could not be read'),
    # review round 2: the task's own committed work, an origin of its own, a doneCommand
    ("R2: work not committed counted", '    if g("status", "--porcelain", "--untracked-files=no").stdout.strip():',
     "    if False:"),
    ("R2: HEAD at the baseline counted", "    if start == head:  # D-07", "    if False:  # D-07"),
    ("R2: no baseline counted", '    if not start:\n        return False, "the task has no baseline',
     '    if not start:\n        start = head\n    if False:\n        return False, "the task has no baseline'),
    ("R2: no origin remote read as a path", '    if not url:\n        return False, "there is no origin remote"',
     '    url = url or "origin"\n    if False:\n        return False, "there is no origin remote"'),
    ("R2: an origin inside the project allowed", '            return False, "origin is a folder inside the project"',
     "            pass"),
    ("R2: Done without a doneCommand", "    if ok and not done_command_set(root):", "    if False:"),
    ("D-03: no branch on origin read as shipped", "    if not base:\n        return False, \"origin has no default branch",
     "    if not base:\n        return True, \"origin has no default branch"),
    ("42: --done left out of the command", '" --done" if e["done"] else ""', '""'),
    # review round 1: the Status line's place, and a Close question beside a Post question
    ("36: the Status line not under Ticket", 'for anchor in (r"(?m)^(- Ticket:[^\\n]*\\n)", r"\\A([^\\n]*\\n)"):',
     'for anchor in (r"\\A([^\\n]*\\n)",):'),
    ("36: a last line with no newline not ended", '        if s and not s.endswith("\\n"):\n            s += "\\n"\n',
     ""),
    ("36: a Close beside a Post read", "for a in closes[:1]) if n] if not posts else", "for a in closes[:1]) if n] if True else"),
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


def in_order(text, *parts):
    """Every part is in text, each after the one before it (item 45: a check that is red, never a crash)."""
    at = 0
    for p in parts:
        k = text.find(p, at)
        if k < 0:
            return False
        at = k + len(p)
    return True


def run(script, args, cwd, stdin="", env=None):
    r = subprocess.run([sys.executable, "-I", script] + args, cwd=cwd, input=stdin, capture_output=True,
                       text=True, env=env or ENV)
    if "Traceback" in r.stderr:  # item 45: on stderr, so --mutants sees a crash wherever a check cuts its detail
        print("CRASH: a Traceback from %s %s" % (os.path.basename(script), " ".join(args)[:80]), file=sys.stderr)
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


def range_of(d, task="2026-12-04-item-9-x"):
    """The text of TASK.md's `- Range:` line, "" when there is none or it is empty."""
    m = re.search(r"(?m)^- Range:[ \t]*(.*)$", task_md(d, task=task))
    return m.group(1).strip() if m else ""


def transcript(d, entries, name="t.jsonl"):
    """A Claude Code transcript (one JSON object per line, compact as Claude Code writes it) from short specs:
    ("prompt", id) the owner's prompt or a notification; ("meta", id) a skill's text in the same prompt;
    ("result", id) a tool result; ("use", names...) one assistant entry calling those tools; ("text",) assistant
    text; ("side", names...) a subagent's assistant entry; ("other",) an entry of another type."""
    lines = []
    for s in entries:
        if s[0] in ("prompt", "meta"):
            e = {"type": "user", "promptId": s[1], "message": {"role": "user", "content": "hello"}}
            if s[0] == "meta":
                e["isMeta"] = True
        elif s[0] == "result":
            e = {"type": "user", "promptId": s[1], "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}}
        elif s[0] in ("use", "side"):
            e = {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "x", "name": n, "input": {}} for n in s[1:]]}}
            if s[0] == "side":
                e["isSidechain"] = True
        elif s[0] == "big":  # ("big", name, size): one call whose input makes the line `size` bytes or more
            e = {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "x", "name": s[1], "input": {"q": "x" * s[2]}}]}}
        elif s[0] == "odd":  # an assistant entry whose message is not an object
            e = {"type": "assistant", "message": "x"}
        elif s[0] == "text":
            e = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "done"}]}}
        else:
            e = {"type": "attachment", "attachment": {"type": "x"}}
        lines.append(json.dumps(e, separators=(",", ":")))
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write("\n".join(lines) + "\n")
    return p


def project_dir_cases(script, root, check):
    """item 70: the session's folder left the project (a `cd` outside it): the answer and Stop hooks use
    CLAUDE_PROJECT_DIR; with no devproc project either way, an answer devproc reads gets a note, never silence."""
    outside = os.path.join(root, "outside")  # a plain folder: no git repo, no devproc
    os.makedirs(outside)
    d = project(root, "h70a")
    with_dir = dict(ENV, CLAUDE_PROJECT_DIR=d)
    rc, out = run(script, ["--hook"], outside, event(outside), env=with_dir)
    m = mandate(d)
    check("70 Mode click from a folder outside -> switched in CLAUDE_PROJECT_DIR", rc == 0 and m is not None
          and m.get("task") == "2026-12-04-item-9-x" and "unattended mode is on" in out
          and 'mode: "Unattended (devproc)"' in decisions_md(d), out)
    d = project(root, "h70b")
    rc, out = run(script, ["--hook"], outside, event(outside, header="Proceed?", picked="Go"),
                  env=dict(ENV, CLAUDE_PROJECT_DIR=d))
    check("70 another question from outside -> its gate line in CLAUDE_PROJECT_DIR", rc == 0
          and 'Proceed?: typed: "Go"' in decisions_md(d) and out == "", out + decisions_md(d))
    rc, out = run(script, ["--hook"], outside, event(outside))
    check("70 Mode click from outside, no CLAUDE_PROJECT_DIR -> said, nothing recorded", rc == 0
          and "this answer was not recorded" in out and "is in no devproc project" in out and outside in out
          and os.listdir(outside) == [], out)
    for h in ("Mandate", "Push", "Post", "Close"):
        rc, out = run(script, ["--hook"], outside, event(outside, header=h, picked="x"))
        check("70 %s answer from outside, no project -> said" % h, rc == 0 and "this answer was not recorded" in out, out)
    rc, out = run(script, ["--hook"], outside, event(outside, header="Proceed?", picked="Go"))
    check("70 another question from outside, no project -> quiet", rc == 0 and out == "", out)
    # a relative path that would lead to a project from the hook's folder
    rc, out = run(script, ["--hook"], outside, event(outside), env=dict(ENV, CLAUDE_PROJECT_DIR="../h70a"))
    check("70 a relative CLAUDE_PROJECT_DIR is not read", rc == 0 and "this answer was not recorded" in out, out)
    d, other = project(root, "h70c"), project(root, "h70d")
    rc, out = run(script, ["--hook"], d, event(d), env=dict(ENV, CLAUDE_PROJECT_DIR=other))
    check("70 a cwd in a devproc project keeps its own root", rc == 0 and mandate(d) is not None
          and mandate(other) is None, out)
    d = started(root, "h70e")
    br = "item-9-x"
    sha = subprocess.run(["git", "rev-parse", br], cwd=d, capture_output=True, text=True, env=ENV).stdout.strip()
    q = {"question": "Push now?\ndevproc push: origin %s=%s" % (br, sha), "header": "Push",
         "options": [{"label": "Push (devproc)", "description": "x"}, {"label": "Not yet", "description": "y"}]}
    ev = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": outside,
                     "tool_input": {"questions": [q]},
                     "tool_response": {"questions": [q], "answers": {q["question"]: "Push (devproc)"}}})
    rc, out = run(script, ["--hook"], outside, ev, env=dict(ENV, CLAUDE_PROJECT_DIR=d))
    p = mandate(d, "PUSHPASS")
    check("70 Push click from outside -> pass for the project's repo", rc == 0 and p is not None
          and p.get("repo") == os.path.realpath(os.path.join(d, ".git"))
          and p.get("refs") == {"refs/heads/" + br: sha} and "push pass recorded" in out and "no push pass" not in out,
          out)
    # review round 1: a session folder in a git repo of its own inside the project (no devproc there): the pass
    # binds to the project's repo, never the nested one
    nested = os.path.join(d, "sub")
    os.makedirs(nested)
    sh("git", "init", "-q", "-b", br, cwd=nested)
    sh("git", "commit", "-q", "--allow-empty", "-m", "nested", cwd=nested)
    if p is not None:  # a planted defect that wrote no pass above is red there, never a crash here (item 45)
        os.remove(os.path.join(d, ".claude", "devproc", "PUSHPASS"))
    rc, out = run(script, ["--hook"], nested, ev.replace(json.dumps(outside), json.dumps(nested)),
                  env=dict(ENV, CLAUDE_PROJECT_DIR=d))
    p = mandate(d, "PUSHPASS")
    check("70 Push click from a nested repo -> pass for the project's repo", rc == 0 and p is not None
          and p.get("repo") == os.path.realpath(os.path.join(d, ".git"))
          and p.get("refs") == {"refs/heads/" + br: sha} and "no push pass" not in out, out)
    # review round 1: git missing (or slow) for the cwd: no fall back, and the note says git could not tell
    nogit = os.path.join(root, "nogit-path")
    os.makedirs(nogit)
    d = project(root, "h70g")
    rc, out = run(script, ["--hook"], outside, event(outside), env=dict(ENV, CLAUDE_PROJECT_DIR=d, PATH=nogit))
    check("70 git missing -> said, nothing recorded", rc == 0 and "git could not tell" in out and mandate(d) is None, out)
    # review round 2: git fails for the cwd but would answer for CLAUDE_PROJECT_DIR: still no fall back; and when
    # only the project folder fails, the note names that folder
    code = ("import importlib.util, json, os, sys\nspec = importlib.util.spec_from_file_location('u', sys.argv[1])\n"
            "u = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(u)\nreal = u.devproc_root\n"
            "def fake(p):\n    if p == sys.argv[4]:\n        raise u.subprocess.TimeoutExpired('git', 20)\n"
            "    return real(p)\nu.devproc_root = fake\nos.environ['CLAUDE_PROJECT_DIR'] = sys.argv[3]\n"
            "print(json.dumps(u.hook_root({'cwd': sys.argv[2]})))\n")

    def root_of(cwd, project_dir, failing):
        r = subprocess.run([sys.executable, "-I", "-c", code, script, cwd, project_dir, failing], capture_output=True,
                           text=True, timeout=60, env=ENV, stdin=subprocess.DEVNULL)
        return r.stdout.strip(), r.stdout + r.stderr
    d = project(root, "h70i")
    got, detail = root_of(outside, d, outside)
    check("70 git fails for the cwd only -> no fall back", got == json.dumps([None, outside, "git"]), detail)
    got, detail = root_of(outside, d, d)
    check("70 git fails for the project folder -> the note's folder is that one",
          got == json.dumps([None, d, "git"]), detail)
    d = project(root, "h70f")
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], outside, stop_ev(outside, t), env=dict(ENV, CLAUDE_PROJECT_DIR=d))
    check("70 Stop hook from outside -> its note for CLAUDE_PROJECT_DIR's task", rc == 0
          and "devproc (rule 10-modes.md, Stop hook): this turn in task 2026-12-04-item-9-x" in out, out)
    rc, out = run(script, ["--stop-hook"], outside, stop_ev(outside, t))
    check("70 Stop hook from outside, no project -> quiet", rc == 0 and out == "", out)


def stop_ev(d, path, prompt="p2", active=False, background=(), last="done"):
    return json.dumps({"hook_event_name": "Stop", "cwd": d, "session_id": "s", "transcript_path": path,
                       "prompt_id": prompt, "stop_hook_active": active, "last_assistant_message": last,
                       "background_tasks": list(background), "session_crons": []})


# the turn before p2 called a tool and asked nothing: only p2's own entries may count
EARLIER = [("prompt", "p1"), ("use", "Bash"), ("result", "p1"), ("text",)]


def stop_cases(script, root, check):
    """item 40: the Stop hook (D-01 a note to the agent; D-02 step-gated and autonomous only; D-03 quiet when the
    turn called no tool or background tasks run)."""
    def noted(out):
        try:
            o = json.loads(out)
        except ValueError:
            return None
        h = o.get("hookSpecificOutput") or {}
        return h.get("additionalContext") if h.get("hookEventName") == "Stop" else None

    d = project(root, "s1")
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Read"), ("result", "p2"), ("use", "Bash"),
                                 ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    n = noted(out) or ""
    check("40 stop: tools called, no prompt -> a note to the agent", rc == 0 and "ends without a choice prompt" in n
          and "2026-12-04-item-9-x" in n and "step-gated mode" in n and "AskUserQuestion" in n, out)
    check("50 stop: the note says an owner-typed command is plain text", "name it in plain text, in backticks" in n
          and "slash command" in n, out)
    # item 50 (D-01): a last text that names a slash command in backticks is the owner's next step: no note
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Next:\n1. Type `/reload-plugins`.\n2. Then `/devproc:close`."))
    check("50 stop: the last text names a slash command in backticks -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Type `/devproc:mode autonomous` when ready."))
    check("50 stop: a slash command with its arguments in backticks -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Then type /reload-plugins and go on."))
    check("50 stop: a slash command outside backticks -> a note (D-01: backticks)", rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Saved to `/home/user/run/out.txt`."))
    check("50 stop: a file path in backticks is no command -> a note", rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last=["`/reload-plugins`"]))
    check("50 stop: a last message that is not text -> a note", rc == 0 and noted(out), out)
    # D-02: the devproc skills the agent runs itself are not the owner's commands
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Recorded with skill `/devproc:decision`; ran `/devproc:verify`."))
    check("50 stop: only agent skills named (decision, verify) -> a note (D-02)", rc == 0 and noted(out), out)
    for s in ("present", "baseline", "mistake", "usage", "start"):
        rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="See skill `/devproc:%s`." % s))
        check("50 stop: agent skill /devproc:%s alone -> a note" % s, rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Ran `/devproc:verify`. Next: type `/devproc:close`."))
    check("50 stop: an agent skill and an owner command -> quiet", rc == 0 and out.strip() == "", out)
    # 0.2.40 (D-02 of task 2026-12-17-short-prompts): a shell command the owner types here, `! <command>`
    check("0.2.40 stop: the note names a `! <command>` as typed here", "`! <command>`" in n, n)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Next: type `! asctl off 1483`, then tell me."))
    check("0.2.40 stop: a `! <command>` in backticks -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Next: type ! asctl off 1483, then tell me."))
    check("0.2.40 stop: a ! command outside backticks -> a note", rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="It checks `!` and `!=` in `a != b`."))
    check("0.2.40 stop: a ! with no command after it -> a note", rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last=["`! asctl off 1483`"]))
    check("0.2.40 stop: a `! <command>` in a last message that is not text -> a note", rc == 0 and noted(out), out)
    # item 62 (0.2.41, F-62): an action only the owner can do outside the session: a `YOUR STEPS:` line, no wait
    check("62 stop: the note names the YOUR STEPS line, no wait prompt", "`YOUR STEPS:`" in n
          and "Done, go on" not in n, n)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Recorded D-02.\n\nYOUR STEPS:\n1. Open the dashboard."
                                                                "\n2. Make the two test users.\nThen send me the results."))
    check("62 stop: a YOUR STEPS line after other text -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="YOUR STEPS:\n1. Merge the pull request on GitHub."))
    check("62 stop: a YOUR STEPS line first -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Do as in YOUR STEPS: above, then tell me."))
    check("62 stop: YOUR STEPS in the middle of a line -> a note", rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Your steps:\n1. Merge the pull request."))
    check("62 stop: the words in lower case -> a note", rc == 0 and noted(out), out)
    # item 67 (0.2.44, F-66): a later turn while the same steps wait ends with one STILL WAITING line, not the steps
    check("67 stop: the note names the STILL WAITING line", "`STILL WAITING: <what>, your steps from <time>, "
          "unchanged`" in n and "do not repeat them" in n, n)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Fixed two records from the review.\n\nSTILL WAITING:"
                                                                " the colleague's answers, your steps from 14:05, unchanged"))
    check("67 stop: a STILL WAITING line after other text -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="STILL WAITING: your steps from 14:05, unchanged"))
    check("67 stop: a STILL WAITING line first -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="The review is STILL WAITING: on two answers."))
    check("67 stop: STILL WAITING in the middle of a line -> a note", rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last="Still waiting: your steps from 14:05."))
    check("67 stop: the words in lower case -> a note", rc == 0 and noted(out), out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, last=["STILL WAITING: your steps from 14:05, unchanged"]))
    check("67 stop: STILL WAITING in a last message that is not text -> a note", rc == 0 and noted(out), out)
    # item 68 (0.2.45, D-01): the owner's per-project switch, config.json "endWithPrompt"; only JSON false turns it off
    cfg_path = os.path.join(d, ".claude", "devproc", "config.json")
    for body, quiet, name in (('{"endWithPrompt": false}\n', True, "false -> quiet"),
                              ('{"endWithPrompt": true}\n', False, "true -> a note"),
                              ('{"endWithPrompt": "false"}\n', False, "the string \"false\" -> a note"),
                              ('{"endWithPrompt": 0}\n', False, "0 -> a note"),
                              ('{"endWithPrompt": null}\n', False, "null -> a note"),
                              ('{"endWithPrompt": false\n', False, "a config that is not JSON -> a note")):
        with open(cfg_path, "w") as fh:
            fh.write(body)
        rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
        check("68 stop: endWithPrompt " + name, rc == 0 and (out.strip() == "" if quiet else noted(out) is not None), out)
    with open(cfg_path, "w") as fh:
        fh.write("{}\n")
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("use", "AskUserQuestion"),
                                 ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: the turn's last call is the choice prompt -> quiet", rc == 0 and out.strip() == "", out)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "AskUserQuestion"), ("result", "p2"), ("use", "Edit"),
                                 ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: a tool call after the choice prompt -> a note", rc == 0 and noted(out), out)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash", "AskUserQuestion"), ("result", "p2"),
                                 ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: the choice prompt last in one entry of several calls -> quiet", rc == 0 and out.strip() == "", out)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: no tool call in the turn (the turn before had one) -> quiet", rc == 0 and out.strip() == "", out)
    t = transcript(d, EARLIER[:3] + [("use", "Bash"), ("prompt", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: the turn before ended on a call with no result (interrupted) -> not this turn's, quiet",
          rc == 0 and out.strip() == "", out)
    t = transcript(d, [("prompt", "p0"), ("use", "AskUserQuestion"), ("result", "p0"), ("text",)] + EARLIER[:3]
                   + [("use", "AskUserQuestion"), ("prompt", "p2"), ("use", "Glob"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: the earlier turn's choice prompt does not count for this turn", rc == 0 and noted(out), out)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("use", "Skill"),
                                 ("result", "p2"), ("meta", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: a skill's text in the same prompt does not end the turn -> a note", rc == 0 and noted(out), out)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "AskUserQuestion"), ("result", "p2"), ("side", "Bash"),
                                 ("other",), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: a subagent's calls are not the turn's -> quiet", rc == 0 and out.strip() == "", out)
    t = transcript(d, [("use", "Bash"), ("prompt", "p2"), ("use", "Write"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: the session's first turn is read to the file's start -> a note", rc == 0 and noted(out), out)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, background=[{"id": "b1", "type": "shell"}]))
    check("40 stop: background tasks still run -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t, active=True))
    check("40 stop: the hook spoke already this turn (stop_hook_active) -> quiet", rc == 0 and out.strip() == "", out)
    t0 = transcript(d, [("prompt", None), ("use", "Bash"), ("result", None), ("text",)], name="t0.jsonl")
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t0, prompt=None))
    check("40 stop: no prompt id (entries without one either) -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, os.path.join(d, "missing.jsonl")))
    check("40 stop: no transcript -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, "not json")
    check("40 stop: bad input -> quiet", rc == 0 and out.strip() == "", out)
    rc, out = run(script, ["--stop-hook"], d, json.dumps(dict(json.loads(stop_ev(d, t)), hook_event_name="SubagentStop")))
    check("40 stop: another event -> quiet", rc == 0 and out.strip() == "", out)
    write_switch(d, "AUTONOMOUS", {"task": "2026-12-04-item-9-x", "by": "t", "at": "t"})
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: autonomous mode is checked and named", rc == 0 and "autonomous mode" in (noted(out) or ""), out)
    write_switch(d, "AUTONOMOUS", {"task": "2026-12-01-other", "by": "t", "at": "t"})
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: another task's autonomous switch is not this task's mode", rc == 0
          and "step-gated mode" in (noted(out) or ""), out)
    write_switch(d, "UNATTENDED", {"task": "2026-12-04-item-9-x", "branch": "item-9-x", "by": "t", "at": "t"})
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: unattended mode is left out (D-02) -> quiet", rc == 0 and out.strip() == "", out)
    write_switch(d, "UNATTENDED", {"task": "2026-12-01-other", "branch": "other", "by": "t", "at": "t"})
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: another task's unattended switch does not quiet it", rc == 0 and noted(out), out)
    # item 33 (D-01): TASK.md names a mode its switch files do not back (a lost switch): a note at every turn's end
    d33 = project(root, "s33")
    task_md(d33, "# Task: t\n- Mode: autonomous  (set by the owner's Mode answer at t)\n- Status: open\n")
    asked = transcript(d33, EARLIER + [("prompt", "p2"), ("use", "AskUserQuestion"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked))
    n = noted(out) or ""
    check("33 stop: TASK.md says autonomous, no switch file -> the lost-switch note, also after a choice prompt",
          rc == 0 and "says autonomous, but the switch files do not match" in n and "runs it step-gated now" in n
          and '"Autonomous (devproc)" first' in n and "2026-12-04-item-9-x" in n, out)
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked, background=[{"id": "b1", "type": "shell"}],
                                                        last="Type `/reload-plugins`."))
    check("33 stop: the lost-switch note also with background tasks and an owner command", rc == 0
          and "switch files do not match" in (noted(out) or ""), out)
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked, active=True))
    check("33 stop: the hook spoke already this turn -> quiet", rc == 0 and out.strip() == "", out)
    write_switch(d33, "AUTONOMOUS", {"task": "2026-12-01-other", "by": "t", "at": "t"})
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked))
    check("33 stop: another task's autonomous switch does not back the Mode line -> the note", rc == 0
          and "switch files do not match" in (noted(out) or ""), out)
    write_switch(d33, "AUTONOMOUS", {"task": "2026-12-04-item-9-x", "by": "t", "at": "t"})
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked))
    check("33 stop: the switch file backs the Mode line -> quiet", rc == 0 and out.strip() == "", out)
    task_md(d33, "# Task: t\n- Mode: unattended  (set by the owner's Mode answer at t)\n- Status: open\n")
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked))
    check("33 stop: TASK.md says unattended, only the autonomous switch is on -> the note names both", rc == 0
          and "says unattended" in (noted(out) or "") and "runs it autonomous now" in (noted(out) or ""), out)
    os.remove(os.path.join(d33, ".claude", "devproc", "AUTONOMOUS"))
    task_md(d33, "# Task: t\n- Mode: step-gated  (paused by the agent at t, was autonomous)\n- Status: open\n")
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked))
    check("33 stop: a step-gated Mode line with no switch -> quiet", rc == 0 and out.strip() == "", out)
    task_md(d33, "# Task: t\n- **Mode:** Autonomous (the owner wrote it)\n- Status: open\n")
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked))
    check("33 stop: a Mode line in bold and capitals is read too", rc == 0
          and "says autonomous" in (noted(out) or ""), out)
    task_md(d33, "# Task: t\n- Mode: `autonomous`.\n- Status: open\n")
    rc, out = run(script, ["--stop-hook"], d33, stop_ev(d33, asked))
    check("33 stop: a Mode word in backticks is read too", rc == 0 and "says autonomous" in (noted(out) or ""), out)
    # review round 1: a line longer than one read chunk (256 KiB) across chunk boundaries; the choice prompt is in it
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("big", "AskUserQuestion", 600000),
                                 ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: a choice prompt on a line longer than a read chunk is read whole -> quiet",
          rc == 0 and out.strip() == "", out)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("odd",), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: an entry whose message is not an object is skipped -> a note", rc == 0 and noted(out), out)
    # the read limit, through the module itself (a turn whose start lies beyond it is not known: None, quiet)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("big", "Read", 5000), ("result", "p2"), ("use", "Bash"),
                                 ("result", "p2"), ("text",)])
    try:
        import importlib.util
        sys.dont_write_bytecode = True  # no __pycache__ beside the script under test
        spec = importlib.util.spec_from_file_location("unattended_under_test", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cut, whole = mod.turn_tools(t, "p2", limit=1000), mod.turn_tools(t, "p2", limit=100000)
    except Exception as ex:  # noqa: BLE001 - a crash of the module is a red case, never the test's own crash
        cut, whole = "crash", repr(ex)
        print("CRASH: a Traceback from turn_tools (%s)" % type(ex).__name__, file=sys.stderr)  # review round 2
    check("40 stop: a turn whose start is beyond the read limit is not known (None)", cut is None, repr(cut))
    check("40 stop: within the limit the turn's calls are read in order", whole == ["Read", "Bash"], repr(whole))
    with open(os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "TASK.md"), "wb") as fh:
        fh.write(b"# Task: t\n- Status: open\n\xff\xfe\n")
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: a TASK.md that is not UTF-8 -> quiet, exit 0", rc == 0 and out.strip() == "", out)
    # review round 2: the wrapper that keeps an unexpected error quiet (a cwd that is no string fails inside git's
    # call). Run directly, not with run(): without the wrapper the symptom is a stack trace on stderr, and the
    # case must stay a red case, not be read as a crash of the test
    r = subprocess.run([sys.executable, "-I", script, "--stop-hook"], cwd=d, capture_output=True, text=True, env=ENV,
                       input=json.dumps(dict(json.loads(stop_ev(d, t)), cwd=12)))
    check("40 stop: an unexpected error in the hook -> exit 0, nothing on stderr", r.returncode == 0
          and r.stdout.strip() == "" and r.stderr == "",
          "exit %d, stdout %d chars, stderr %d lines" % (r.returncode, len(r.stdout), len(r.stderr.splitlines())))
    d = project(root, "s2", status="closed")
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: a closed task -> quiet", rc == 0 and out.strip() == "", out)
    d = os.path.join(root, "s3")
    os.makedirs(d)
    t = transcript(d, EARLIER + [("prompt", "p2"), ("use", "Bash"), ("result", "p2"), ("text",)])
    rc, out = run(script, ["--stop-hook"], d, stop_ev(d, t))
    check("40 stop: not a devproc folder -> quiet", rc == 0 and out.strip() == "", out)
    with open(os.path.join(HERE, "..", "plugin", "hooks", "hooks.json")) as f:
        stop = (json.load(f).get("hooks") or {}).get("Stop") or []
    cmds = [h.get("command", "") for e in stop for h in e.get("hooks", [])]
    check("40 hooks.json runs the Stop hook", cmds == ['python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/unattended.py" '
                                                       '--stop-hook'], json.dumps(stop))


def cases(script):
    root = tempfile.mkdtemp(prefix="devproc-unattended-test-")
    results = []

    def check(label, ok, detail=""):
        ok = bool(ok)  # a condition like `rc == 0 and remote_ref(...)` can be None or a sha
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
        # item 44, review round 1: the refused switch's default Range is rolled back, with no mandate gate line
        check("44 a refused switch: the default Range rolled back, no mandate line", range_of(d) == ""
              and "mandate:" not in decisions_md(d), "%r | %s" % (range_of(d), decisions_md(d)[-300:]))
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
        m = mandate(d) or {}  # item 45: a switch that failed leaves none: the cases below go red, no crash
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
        check("ship: push first, then the PR, exact commands", rc == 0 and in_order(
            out, "would run: git push --no-follow-tags --recurse-submodules=no %s.git HEAD:refs/heads/item-9-x" % d,
            "would run: gh pr create --repo example/demo --head item-9-x --title T --body-file b.md --draft"), out)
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

        # items 39 + 41: ship --merge [--release V --notes N], the end of the task in the same one ask
        def end_project(name, rng="all units to close ask · merge · release", version="1.2.3",
                        email="t@users.noreply.github.com"):
            d = started(root, name)
            sh("git", "remote", "set-url", "origin", "https://github.com/example/demo.git", cwd=d)
            sh("git", "remote", "set-url", "--push", "origin", d + ".git", cwd=d)
            sh("git", "fetch", "-q", d + ".git", "main:refs/remotes/origin/main", cwd=d)
            sh("git", "config", "user.name", "t", cwd=d)
            sh("git", "config", "user.email", email, cwd=d)
            os.makedirs(os.path.join(d, "plugin", ".claude-plugin"))
            with open(os.path.join(d, "plugin", ".claude-plugin", "plugin.json"), "w") as fh:
                json.dump({"name": "demo", "version": version}, fh)
            sh("git", "add", "plugin", cwd=d)
            sh("git", "commit", "-q", "-m", "release " + version, cwd=d)
            for f, t in (("b.md", "Work.\n"), ("n.md", "Notes.\n")):
                with open(os.path.join(d, f), "w") as fh:
                    fh.write(t)
            task_md(d, "# Task: t\n- Status: open\n\n## Mandate\n- Range: %s\n" % rng)
            switch(script, d)
            return d

        def head(d):
            return subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True,
                                  env=ENV).stdout.strip()

        end_args = ["ship", "--title", "T", "--body-file", "b.md", "--merge", "--release", "1.2.3", "--notes", "n.md"]
        d = end_project("e1")
        sha = head(d)
        rc, out = run(script, end_args + ["--dry-run"], d, env=fenv)
        steps = ["git push --no-follow-tags --recurse-submodules=no %s.git HEAD:refs/heads/item-9-x" % d,
                 "gh pr create --repo example/demo --head item-9-x --title T --body-file b.md --base main",
                 "%s:refs/heads/main" % sha,
                 "git tag -a v1.2.3 -m 'demo 1.2.3' %s" % sha, "refs/tags/v1.2.3:refs/tags/v1.2.3",
                 "gh release create v1.2.3 --repo example/demo --title 'demo 1.2.3' --notes-file n.md --verify-tag"]
        at = [out.find(s) for s in steps]
        check("ship --merge --release: dry run lists every step in order", rc == 0 and -1 not in at
              and at == sorted(at) and remote_ref(d, "refs/heads/main") != sha, out)
        if os.path.exists(os.path.join(root, "gh.log")):
            os.remove(os.path.join(root, "gh.log"))
        rc, out = run(script, end_args, d, env=fenv)
        with open(os.path.join(root, "gh.log")) if os.path.exists(os.path.join(root, "gh.log")) else open(os.devnull) as fh:
            ghlog = fh.read()
        tagged = subprocess.run(["git", "--git-dir", d + ".git", "rev-parse", "--verify", "-q", "refs/tags/v1.2.3^{commit}"],
                                capture_output=True, text=True, env=ENV).stdout.strip()
        local_main = subprocess.run(["git", "-C", d, "rev-parse", "main"], capture_output=True, text=True,
                                    env=ENV).stdout.strip()
        check("ship --merge --release: main fast-forwarded, tag at the shipped commit, release created", rc == 0
              and remote_ref(d, "refs/heads/main") == sha and tagged == sha and local_main == sha
              and "release create v1.2.3 --repo example/demo --title demo 1.2.3 --notes-file n.md --verify-tag" in ghlog,
              out + ghlog)
        d = end_project("e2")
        sha = head(d)
        other = os.path.join(root, "e2-other")
        sh("git", "clone", "-q", "-b", "main", d + ".git", other, cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m",
           "moved", cwd=other)
        sh("git", "push", "-q", "origin", "main", cwd=other)
        moved = remote_ref(d, "refs/heads/main")
        rc, out = run(script, end_args, d, env=fenv)
        check("ship --merge: a main that moved is not forced and nothing is tagged", rc == 1
              and "NOT fast-forwarded" in out and remote_ref(d, "refs/heads/main") == moved
              and remote_ref(d, "refs/tags/v1.2.3") is None and remote_ref(d, "refs/heads/item-9-x") == sha, out)
        for name, kw, args, why in (
                ("e3", {"rng": "all units to close ask"}, end_args[:6], "does not name merge"),
                ("e4", {"rng": "all units to close ask · merge"}, end_args, "does not name release"),
                ("e5", {"version": "1.2.4"}, end_args, "not 1.2.3"),
                ("e6", {"email": "t@example.com"}, end_args, "not a noreply address"),
                ("e7", {}, end_args[:8], "needs --notes"),
                ("e8", {}, end_args[:5] + end_args[6:], "and --merge")):
            d = end_project(name, **kw)
            rc, out = run(script, args, d, env=fenv)
            check("ship --merge/--release refused before any push: " + why, rc == 1 and why in out
                  and remote_ref(d, "refs/heads/item-9-x") is None, out)

        # review of items 39 + 41: what the first round left open
        def git_out(d, *a):
            return subprocess.run(["git", "-C", d] + list(a), capture_output=True, text=True, env=ENV).stdout.strip()

        def tagged_on_origin(d):
            sh("git", "--git-dir", d + ".git", "tag", "v1.2.3", "refs/heads/main", cwd=root)

        for name, kw, args, setup, why in (
                ("e9", {"rng": "all units to close ask · no merge · no release"}, end_args, None, "does not name merge"),
                ("e10", {"rng": "units 1-5 · merge · never release"}, end_args, None, "does not name release"),
                ("e11", {"email": "noreply.t@example.org"}, end_args, None, "not a noreply address"),
                ("e12", {}, end_args, tagged_on_origin, "exists already on origin"),
                ("e13", {}, end_args[:5] + ["--base=main"] + end_args[5:], None, "as two words"),
                ("e14", {}, end_args[:5] + ["--ba", "main"] + end_args[5:], None, "unrecognized arguments"),
                # review round 2
                ("e21", {"rng": "all units · merge · no tag/release"}, end_args, None, "does not name release"),
                ("e22", {}, end_args + ["--base", "trunk"], None, "origin has no branch trunk"),
                ("e23", {}, end_args + ["--draft"], None, "a draft pull request is not ready to merge"),
                ("e24", {}, end_args, lambda d: os.rename(d + ".git", d + ".gone"), "could not read origin"),
                # item 65 (0.2.42): the short Mandate labels, written as the Range by the hook
                ("e25", {"rng": "PR only, I review"}, end_args, None, "does not name merge"),
                ("e26", {"rng": "Merge, no release"}, end_args, None, "does not name release")):
            d = end_project(name, **kw)
            if setup:
                setup(d)
            rc, out = run(script, args, d, env=fenv)
            check("ship --merge/--release refused before any push: " + why, rc in (1, 2) and why in out
                  and remote_ref(d, "refs/heads/item-9-x") is None and remote_ref(d, "refs/heads/main") != head(d),
                  out)

        d = end_project("e27", rng="Merge + release")  # item 65: the short label names both
        rc, out = run(script, end_args + ["--dry-run"], d, env=fenv)
        check("65 ship: the Range \"Merge + release\" names merge and release", rc == 0
              and "gh release create v1.2.3" in out and remote_ref(d, "refs/heads/item-9-x") is None, out)
        d = end_project("e15")  # the owner's checkout has main checked out: its main is not moved under it
        sha, old = head(d), git_out(d, "rev-parse", "main")
        sh("git", "worktree", "add", "-q", os.path.join(root, "e15-main"), "main", cwd=d)
        rc, out = run(script, end_args, d, env=fenv)
        check("ship --merge: a main checked out in a worktree is left where it is", rc == 0
              and remote_ref(d, "refs/heads/main") == sha and git_out(d, "rev-parse", "main") == old
              and "left where it is" in out, out)
        d = end_project("e16")  # the local main has a commit of its own: not moved
        sha, old = head(d), git_out(d, "rev-parse", "main")
        own = git_out(d, "commit-tree", "-p", old, "-m", "own", old + "^{tree}")
        sh("git", "update-ref", "refs/heads/main", own, cwd=d)
        rc, out = run(script, end_args, d, env=fenv)
        check("ship --merge: a local main with its own commit is left where it is", rc == 0
              and remote_ref(d, "refs/heads/main") == sha and git_out(d, "rev-parse", "main") == own
              and "left where it is" in out, out)
        d = end_project("e17")  # origin's main as last fetched is not an ancestor of the shipped commit
        sha, old = head(d), git_out(d, "rev-parse", "main")
        side = git_out(d, "commit-tree", "-p", old, "-m", "side", old + "^{tree}")
        sh("git", "update-ref", "refs/remotes/origin/main", side, cwd=d)
        sh("git", "update-ref", "refs/heads/main", side, cwd=d)
        rc, out = run(script, end_args, d, env=fenv)
        check("ship --merge: the local main moves only as a fast-forward", rc == 0
              and remote_ref(d, "refs/heads/main") == sha and git_out(d, "rev-parse", "main") == side, out)
        relfail = os.path.join(root, "relfailbin")  # gh opens the PR, then fails on the release
        os.makedirs(relfail)
        with open(os.path.join(relfail, "gh"), "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = release ] && exit 1\nexit 0\n')
        os.chmod(os.path.join(relfail, "gh"), 0o755)
        d = end_project("e18")
        sha = head(d)
        rc, out = run(script, end_args, d, env=dict(ENV, PATH=relfail + os.pathsep + ENV.get("PATH", "")))
        check("ship --release: a failed release says where it stopped and not to ship again", rc == 1
              and "the release stopped at `gh release create" in out and "Do not run ship again" in out
              and remote_ref(d, "refs/heads/main") == sha and remote_ref(d, "refs/tags/v1.2.3^{commit}") == sha, out)
        d = end_project("e19")
        sh("git", "remote", "set-url", "origin", "https://github.com/example/demo-repo.git", cwd=d)
        sh("git", "rm", "-q", "-r", "plugin", cwd=d)
        sh("git", "commit", "-q", "-m", "no plugin", cwd=d)
        switch(script, d)
        rc, out = run(script, end_args + ["--dry-run"], d, env=fenv)
        check("ship --release: without a plugin.json the title is the GitHub repo's name, not the folder's", rc == 0
              and "--title 'demo-repo 1.2.3'" in out and "e19 1.2.3" not in out, out)
        d = end_project("e20")  # push.followTags on: no other tag goes out with main or the release tag
        sh("git", "config", "push.followTags", "true", cwd=d)
        sh("git", "tag", "-a", "-m", "local", "v0.0.9", "HEAD", cwd=d)
        switch(script, d)
        rc, out = run(script, end_args, d, env=fenv)
        check("ship --merge --release: no other tag is pushed", rc == 0 and remote_ref(d, "refs/tags/v1.2.3")
              and remote_ref(d, "refs/tags/v0.0.9") is None, out)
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
        # item 44 (D-01, D-02): a Mode answer alone with an empty Range means the whole task, never merge or release
        rc, out = switch(script, d, picked="Step-gated (devproc)")
        check("44 step-gated alone: the Range stays empty", rc == 0 and range_of(d) == "", task_md(d))
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("44 autonomous alone with an empty Range: the default whole-task Range, switched, said", rc == 0
              and mandate(d, "AUTONOMOUS") is not None
              and range_of(d).startswith("Whole task to close ask · retries 2 · no extra stops  (the default")
              and "merge" not in range_of(d) and "the range was empty" in out.lower(), "%r | %s" % (range_of(d),
                                                                                         out[-200:]))
        check("44 the default gets its own gate line", 'mandate: "Whole task to close ask · retries 2 · no extra '
              'stops" (the default: the owner\'s Mode answer came with no Mandate question, recorded by the hook)'
              in decisions_md(d), decisions_md(d)[-400:])
        task_md(d, "# Task: t\n- Profile: Standard\n- Mode: step-gated  (x)\n- Status: open\n\n## Mandate\n"
                   "- Range: units 3-5\n")
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("44 a Range already there is kept (D-01)", rc == 0 and range_of(d) == "units 3-5"
              and "the range was empty" not in out.lower(), out + task_md(d))
        d44 = project(root, "m44")
        rc44, out44 = switch(script, d44)
        check("44 unattended alone with an empty Range: the default, never merge or release (D-02)", rc44 == 0
              and mandate(d44) is not None and range_of(d44).startswith("Whole task to close ask")
              and "merge" not in range_of(d44) and "release" not in range_of(d44), "%r | %s" % (range_of(d44),
                                                                                              out44[-200:]))
        # review round 1 of item 44: only a Mode question asked alone gets the default
        d44 = project(root, "m44b")
        sq = {"question": "Which units?", "header": "Scope", "options": [{"label": "Units 1-2", "description": "x"}]}
        ev44 = json.loads(event(d44, picked="Autonomous (devproc)"))
        for k in ("tool_input", "tool_response"):
            ev44[k]["questions"].append(sq)
        ev44["tool_response"]["answers"]["Which units?"] = "Units 1-2"
        rc44, out44 = run(script, ["--hook"], d44, json.dumps(ev44))
        check("44 Mode with another question: no default, autonomous refused for no Range", rc44 == 0
              and mandate(d44, "AUTONOMOUS") is None and range_of(d44) == "" and "no Range yet" in out44,
              "%r | %s" % (range_of(d44), out44[-200:]))
        for form in ("Range: units 1-2", "| Range | units 1-2 |", "1. Range: units 1-2", "> Range: units 1-2"):
            d44 = project(root, "m44c%d" % len(form))
            task_md(d44, "# Task: t\n- Profile: Standard\n- Mode: step-gated  (x)\n- Status: open\n\n## Mandate\n"
                         "%s\n" % form)
            rc44, out44 = switch(script, d44, picked="Autonomous (devproc)")
            check("44 a Range written as %r: kept, switch refused, said" % form, rc44 == 0
                  and mandate(d44, "AUTONOMOUS") is None and "Whole task" not in task_md(d44)
                  and "form the hook does not read" in out44, "%s | %s" % (task_md(d44)[-120:], out44[-200:]))
        # review round 2: only the Mandate section counts
        d44 = project(root, "m44e")
        task_md(d44, "# Task: t\n- Profile: Standard\n- Mode: step-gated  (x)\n- Status: open\n\n## Scope\n"
                     "| Range | Meaning |\nrange: the units\n\n## Mandate (autonomous and unattended runs only)\n"
                     "- Range:\n- Retry budget: 2\n")
        rc44, out44 = switch(script, d44, picked="Autonomous (devproc)")
        check("44 a Range table or line in Scope: still the default", rc44 == 0
              and mandate(d44, "AUTONOMOUS") is not None and range_of(d44).startswith("Whole task to close ask"),
              "%r | %s" % (range_of(d44), out44[-200:]))
        d44 = project(root, "m44d")
        dv = os.path.join(d44, ".claude", "devproc")
        os.chmod(dv, 0o555)  # the switch file cannot be written: set_mode fails with an OSError
        try:
            rc44, out44 = switch(script, d44, picked="Autonomous (devproc)")
        finally:
            os.chmod(dv, 0o755)
        check("44 a switch that fails on a file: the default Range rolled back, said", rc44 == 0
              and mandate(d44, "AUTONOMOUS") is None and range_of(d44) == ""
              and "a file could not be written" in out44, "%r | %s" % (range_of(d44), out44[-200:]))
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
        check("pause: a gate line with the reason, marked as devproc pause's (item 43)", "paused by the agent (was "
              "unattended): a test went red twice (written by the agent: devproc pause)\n" in decisions_md(d),
              decisions_md(d)[-300:])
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
        # item 33 (D-01): the autonomous switch lost while TASK.md still says autonomous
        d = project(root, "m33")
        task_md(d, "# Task: t\n- Status: open\n- Range: r\n")
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("33 setup: the Mode click switched autonomous on", mandate(d, "AUTONOMOUS") is not None, out)
        if mandate(d, "AUTONOMOUS") is not None:  # a red case above, never a crash here (M-02)
            os.remove(os.path.join(d, ".claude", "devproc", "AUTONOMOUS"))  # as the planted-defect run of item 32 did
        rc, out = run(script, ["status"], d)
        check("33 status: TASK.md says autonomous, the switch is gone -> said, with what to do", rc == 0
              and "autonomous: off" in out and "mode lost: TASK.md of task 2026-12-04-item-9-x says autonomous" in out
              and "Mode question once" in out, out)
        rc, out = run(script, ["pause", "a red test"], d)
        p = mandate(d, "PAUSED") or {}
        check("33 pause with a lost switch -> paused from the lost mode, the Mode line step-gated, said", rc == 0
              and p.get("previous") == "autonomous" and p.get("reason", "").startswith("the autonomous switch file was lost")
              and "- Mode: step-gated  (paused by the agent" in task_md(d) and "was already lost" in out
              and "Autonomous (devproc)" in out, out)
        rc, out = run(script, ["status"], d)
        check("33 status after that pause: no lost line, the pause said", rc == 0 and "mode lost" not in out
              and "from autonomous mode" in out, out)
        # review round 1: a live switch that does not match the line is no lost one; a Mode line that cannot be written
        d = project(root, "m33b")
        task_md(d, "# Task: t\n- Mode: unattended\n- Status: open\n")
        write_switch(d, "AUTONOMOUS", {"task": "2026-12-04-item-9-x", "by": "t", "at": "t"})
        rc, out = run(script, ["pause", "a red test"], d)
        check("33 pause from a live autonomous switch while the line says unattended -> previous autonomous, not "
              "'already lost'", rc == 0 and (mandate(d, "PAUSED") or {}).get("previous") == "autonomous"
              and "already lost" not in out, out)
        d = project(root, "m33w")
        task_md(d, "# Task: t\n- Status: open\n- Range: r\n")
        tdir = os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x")
        os.chmod(tdir, 0o555)  # TASK.md is replaced through a temp file: the folder refuses it
        try:
            rc, out = switch(script, d, picked="Autonomous (devproc)")
        finally:
            os.chmod(tdir, 0o755)
        check("33 a Mode line that cannot be written -> said in the hook's note", rc == 0
              and "Mode line of task 2026-12-04-item-9-x could not be written" in out, out)
        if mandate(d, "AUTONOMOUS") is not None:  # review round 2: pause says it too
            os.chmod(tdir, 0o555)
            try:
                rc, out = run(script, ["pause", "a red test"], d)
            finally:
                os.chmod(tdir, 0o755)
            check("33 pause with a Mode line that cannot be written -> said", rc == 0
                  and "Mode line of task 2026-12-04-item-9-x could not be written" in out, out)
        else:
            check("33 pause with a Mode line that cannot be written -> said (setup: no switch)", False, out)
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
        # item 35 (D-02): Mode + Mandate in one prompt; the owner's Mandate answer becomes the Range, then the switch
        def mm_ev(d, mode="Autonomous (devproc)", mandates=("Units 1-5 to commit ask (Recommended)",),
                  with_mode=True, offered=()):
            qs, ans = [], {}
            if with_mode:
                qs.append({"question": "Which mode?", "header": "Mode", "options": []})
                ans["Which mode?"] = mode
            for i, m in enumerate(mandates):
                q = "Mandate %d?" % i
                qs.append({"question": q, "header": "Mandate",
                           "options": [{"label": o, "description": "x"} for o in offered]})
                ans[q] = m
            return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
                               "tool_input": {"questions": qs}, "tool_response": {"questions": qs, "answers": ans}})
        template = ("# Task: t\n- Profile: Standard\n- Mode: step-gated  (x)\n- Status: open\n\n## Mandate (autonomous "
                    "and unattended runs only)\n- Range:\n- Retry budget: 2 fix attempts per red check\n")
        d = project(root, "mm1")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d))
        t = task_md(d)
        check("35 Mode + Mandate: one click switches autonomous on", rc == 0 and mandate(d, "AUTONOMOUS") is not None
              and "autonomous mode is on" in out and "- Mode: autonomous" in t, out)
        check("35 the Mandate answer is the Range, in place, Recommended dropped",
              "- Range: Units 1-5 to commit ask  (the owner's Mandate answer at " in t and t.count("Range") == 1
              and "(Recommended)" not in t and "- Retry budget: 2" in t, t)
        check("35 a gate line names the Mandate answer", 'mandate: "Units 1-5 to commit ask" (the owner\'s Mandate '
              "answer, recorded by the hook)" in decisions_md(d), decisions_md(d)[-300:])
        d = project(root, "mm2")
        rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=("units 2-3",)))
        t = task_md(d)
        check("35 no Range line: a Mandate section is added, switch on", rc == 0 and mandate(d, "AUTONOMOUS") is not None
              and "## Mandate" in t and "- Range: units 2-3  (the owner's" in t, t)
        d = project(root, "mm3")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mode="Step-gated (devproc)"))
        check("35 step-gated: the Mandate answer is not written", rc == 0 and mandate(d, "AUTONOMOUS") is None
              and "- Range:\n" in task_md(d) and "step-gated" in out, out)
        d = project(root, "mm4")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, with_mode=False))
        check("35 a Mandate answer without the Mode question: nothing recorded, said", rc == 0
              and "- Range:\n" in task_md(d) and mandate(d, "AUTONOMOUS") is None
              and "counts only with the Mode question" in out, out)
        d = project(root, "mm5")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=("  ",)))
        check("35 an empty Mandate answer: no switch, said", rc == 0 and mandate(d, "AUTONOMOUS") is None
              and "- Range:\n" in task_md(d) and "exactly one answered Mandate" in out, out)
        d = project(root, "mm6")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=("units 1-2", "units 1-9")))
        check("35 two Mandate questions: no switch, said", rc == 0 and mandate(d, "AUTONOMOUS") is None
              and "- Range:\n" in task_md(d) and "exactly one answered Mandate" in out, out)
        d = project(root, "mm7")
        task_md(d, template.replace("- Range:\n", "- Range: units 3-5\n"))
        rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=("units 1-2",)))
        check("35 a new Mandate answer replaces the Range; the gate line keeps the old one", rc == 0
              and "- Range: units 1-2  (the owner's" in task_md(d) and "units 3-5" not in task_md(d)
              and "was: units 3-5" in decisions_md(d), task_md(d) + decisions_md(d)[-300:])
        d = project(root, "mm8")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=("units 1\n- Status: closed\n## X",)))
        t = task_md(d)
        check("35 a multi-line Mandate answer is folded to one line", rc == 0 and "- Status: open" in t
              and "\n- Status: closed" not in t and "- Range: units 1 - Status: closed ## X  (the owner's" in t, t)
        d = project(root, "mm9")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mode="autonomous please"))
        check("35 a typed Mode answer: the Mandate answer is not written", rc == 0 and "- Range:\n" in task_md(d)
              and mandate(d, "AUTONOMOUS") is None and "mode is unchanged" in out, out)
        d = project(root, "mm10")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mode=LABEL))
        check("35 unattended + Mandate: Range written, unattended on", rc == 0 and mandate(d) is not None
              and "- Range: Units 1-5 to commit ask  (the owner's" in task_md(d), out)
        d = project(root, "mm11", origin=False)  # unattended needs one origin push URL: the switch is refused
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mode=LABEL))
        check("35 a refused switch leaves the Range as it was, no mandate gate line", rc == 0 and mandate(d) is None
              and "- Range:\n" in task_md(d) and "could not switch" in out and "mandate:" not in decisions_md(d),
              task_md(d) + out)
        # item 41 (F-25): only an offered set or a typed range becomes the Range
        for name, answer, offered, on in (
                ("mm12", "what is this question again?  why are we asking", (), False),
                ("mm13", "go ahead", (), False),
                ("mm14", "units 1-3?", (), False),
                ("mm15", "Merge and release (Recommended)", ("Merge and release (Recommended)", "Stop at PR"), True),
                ("mm16", "the whole task", (), True),
                ("mm17", "all units to close ask", (), True),
                # review of Unit 4: one accepted case per pattern, and sentences that name a unit but ask or negate
                ("mm18", "units 1-3", (), True),
                ("mm19", "all units", (), True),
                ("mm20", "Units 1-4 to commit ask · retries 2 · no extra stops", (), True),
                ("mm21", "what does unit 2 mean", (), False),
                ("mm22", "no, not unit 3", (), False),
                ("mm23", "I dont want to commit yet", (), False),
                ("mm24", "stop, I do not want the whole task", (), False),
                # review round 2 of Unit 4: a phone's ’, and an order that starts with "Do"
                ("mm26", "don’t run units 3-4", (), False),
                ("mm27", "I won’t approve units 1-4 yet", (), False),
                ("mm28", "Do units 1-4, then stop", (), True)):
            d = project(root, name)
            task_md(d, template)
            rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=(answer,), offered=offered))
            t = task_md(d)
            if on:
                check("41 Mandate %r: switched, Range written" % answer, rc == 0
                      and mandate(d, "AUTONOMOUS") is not None and "(the owner's Mandate answer at" in t, out)
            else:
                check("41 Mandate %r: no switch, Range empty, said" % answer, rc == 0
                      and mandate(d, "AUTONOMOUS") is None and "- Range:\n" in t
                      and "neither an offered set nor a range" in out and "mandate:" not in decisions_md(d), out)
        d = project(root, "mm25")  # unattended, with a Range already there: a refused answer leaves both as they were
        task_md(d, template.replace("- Range:\n", "- Range: units 1-2\n"))
        rc, out = run(script, ["--hook"], d, mm_ev(d, mode=LABEL, mandates=("why are we asking",)))
        check("41 unattended + a typed question: no switch, the old Range kept", rc == 0 and mandate(d) is None
              and "- Range: units 1-2\n" in task_md(d) and "neither an offered set nor a range" in out, out)
        # item 35: the owner's Post click writes a one-time pass for exactly the post its line names
        sha_ = "ab" * 32

        def post_ev(d, line, picked="Post (devproc)", n=1):
            qs, ans = [], {}
            for i in range(n):
                q = {"question": "Post the close note? %d\n%s" % (i, line), "header": "Post", "options": []}
                qs.append(q)
                ans[q["question"]] = picked
            return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
                               "tool_input": {"questions": qs}, "tool_response": {"questions": qs, "answers": ans}})
        d = project(root, "po1")
        cfg = __import__("hashlib").sha256(open(os.path.join(d, ".claude", "devproc", "config.json"), "rb").read()).hexdigest()
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_))
        p = mandate(d, "POSTPASS")
        check("35 post click -> pass for that item and sha, config pinned", rc == 0 and p is not None
              and p.get("posts") == [{"id": "32", "sha256": sha_, "done": False}] and p.get("closes") is False
              and p.get("config") == cfg
              and p.get("task") == "2026-12-04-item-9-x" and "post pass recorded for 32" in out
              and "post 32 FILE --sha256 " + sha_ in out, out)
        check("35 post pass: 10 minutes", p is not None and 590 <= p.get("expires", 0) - __import__("time").time() <= 600,
              str(p))
        check("35 post click -> gate line", 'post: "Post (devproc)" for 32 sha256 %s (' % sha_[:12]
              in decisions_md(d), decisions_md(d)[-300:])
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_, picked="Not yet"))
        check("35 a later Not yet removes the post pass, said", rc == 0 and mandate(d, "POSTPASS") is None
              and "earlier one was removed" in out, out)
        d = project(root, "po2")
        rc, out = run(script, ["--hook"], d, post_ev(d, "post it"))
        check("35 no devproc post line -> no pass, said", rc == 0 and mandate(d, "POSTPASS") is None
              and "one line per item" in out, out)
        d = project(root, "po3")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_, n=2))
        check("35 two Post questions -> no pass", rc == 0 and mandate(d, "POSTPASS") is None, out)
        d = project(root, "po4", status="closed 2026-12-05T10:00:00+07:00 at abc")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_))
        check("35 no open task -> no post pass, said", rc == 0 and mandate(d, "POSTPASS") is None
              and "not open" in out, out)
        d = project(root, "po5")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_, picked="yes post it"))
        check("35 a typed Post answer -> no pass, said", rc == 0 and mandate(d, "POSTPASS") is None
              and "so no post pass was recorded" in out, out)
        d = project(root, "po6")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_,
                                                     picked="Post (devproc) (Recommended)"))
        check("35 the Post label marked (Recommended) counts", rc == 0 and mandate(d, "POSTPASS") is not None, out)
        d = project(root, "po7")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_).replace(
            '"header": "Post"', '"header": "Push"'))
        check("35 a Post label under another header -> no post pass", mandate(d, "POSTPASS") is None, out)
        # item 35: commit + push in one Push click; the line names the staged tree and the branch's commit now
        def staged(d, name="new.txt"):
            with open(os.path.join(d, name), "w") as fh:
                fh.write("new\n")
            sh("git", "add", name, cwd=d)
            return subprocess.run(["git", "write-tree"], cwd=d, capture_output=True, text=True, env=ENV).stdout.strip()
        d = started(root, "cp1")
        tree = staged(d)
        line = "devproc commit+push: origin %s tree=%s parent=%s" % (br, tree, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, line))
        p = mandate(d, "PUSHPASS")
        check("35 commit+push click -> pass with the tree and parent", rc == 0 and p is not None
              and p.get("next") == {"ref": "refs/heads/" + br, "tree": tree, "parent": rev(d, br)}
              and p.get("refs") == {} and "commit + push pass recorded" in out and "git push origin %s" % br in out, out)
        check("35 commit+push click -> gate line", "commit+push: \"Push (devproc)\" for one commit of tree %s" % tree[:12]
              in decisions_md(d), decisions_md(d)[-300:])
        d = started(root, "cp2")
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s"
                                                     % (br, tree, "0" * 40)))
        check("35 commit+push: a parent that is not the branch's commit -> no pass", rc == 0
              and mandate(d, "PUSHPASS") is None and "is not at" in out, out)
        d = started(root, "cp3")
        tree = staged(d)
        staged(d, "more.txt")
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s"
                                                     % (br, tree, rev(d, br))))
        check("35 commit+push: more staged after the question -> no pass", rc == 0
              and mandate(d, "PUSHPASS") is None and "staged files are not the tree" in out, out)
        d = started(root, "cp4")
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin main tree=%s parent=%s"
                                                     % (tree, rev(d, "main"))))
        check("35 commit+push: a branch not checked out -> no pass", rc == 0 and mandate(d, "PUSHPASS") is None
              and "not the branch checked out" in out, out)
        d = started(root, "cp5")
        tree = staged(d)
        both = "devproc commit+push: origin %s tree=%s parent=%s\ndevproc push: origin %s=%s" % (
            br, tree, rev(d, br), br, rev(d, br))
        rc, out = run(script, ["--hook"], d, push_ev(d, both))
        check("35 commit+push and push lines together -> no pass", rc == 0 and mandate(d, "PUSHPASS") is None
              and "exactly one line" in out, out)
        # item 49: the line names a tag (pushed with the branch) and the notes' sha256 (one GitHub release)
        d = started(root, "cp6")
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s tag=v9.9.9"
                                                     % (br, tree, rev(d, br))))
        p = mandate(d, "PUSHPASS")
        check("49 commit+push with a tag -> the pass names the tag, the push names both", rc == 0 and p is not None
              and (p.get("next") or {}).get("tag") == "refs/tags/v9.9.9" and "git push origin %s v9.9.9" % br in out
              and "git tag -a v9.9.9" in out and mandate(d, "RELEASEPASS") is None, out)
        check("49 commit+push with a tag -> gate line names the tag", "the tag v9.9.9 on it" in decisions_md(d),
              decisions_md(d)[-300:])
        d = started(root, "cp7")
        tree = staged(d)
        sh("git", "tag", "v9.9.9", cwd=d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s tag=v9.9.9"
                                                     % (br, tree, rev(d, br))))
        check("49 a tag that exists already -> no pass", rc == 0 and mandate(d, "PUSHPASS") is None
              and "exists here already" in out, out)
        d = started(root, "cp8")
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s tag=v1..2"
                                                     % (br, tree, rev(d, br))))
        check("49 a tag name git refuses -> no pass", rc == 0 and mandate(d, "PUSHPASS") is None
              and "not a tag name git takes" in out, out)
        d = started(root, "cp9")
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s tag=v9.9.9 "
                                                     "notes=%s" % (br, tree, rev(d, br), sha_)))
        r_ = mandate(d, "RELEASEPASS")
        check("49 commit+push with tag and notes -> a release pass for that tag, notes, tree and parent", rc == 0
              and r_ is not None and r_.get("tag") == "v9.9.9" and r_.get("notes") == sha_ and r_.get("tree") == tree
              and r_.get("parent") == rev(d, br) and r_.get("task") == "2026-12-04-item-9-x" and r_.get("remote") == "origin"
              and r_.get("expires") == (mandate(d, "PUSHPASS") or {}).get("expires")
              and "gh release create v9.9.9 --verify-tag --notes-file FILE" in out, out)
        rc, out = run(script, ["--hook"], d, push_ev(d, "x", picked="Not yet"))
        check("49 a later Push answer removes the release pass too", rc == 0 and mandate(d, "RELEASEPASS") is None
              and mandate(d, "PUSHPASS") is None, out)
        d = started(root, "cp10")
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s notes=%s"
                                                     % (br, tree, rev(d, br), sha_)))
        check("49 notes without a tag -> no pass (the line is not read)", rc == 0 and mandate(d, "PUSHPASS") is None
              and mandate(d, "RELEASEPASS") is None, out)
        for name, tag_, setup, want in (("cp11", "HEAD", None, "not a release tag"),
                                        ("cp12", "v9.9.9", ("branch", "v9.9.9"), "exists here already")):
            d = started(root, name)
            if setup:
                sh("git", *setup, cwd=d)
            tree = staged(d)
            rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s tag=%s "
                                                         "notes=%s" % (br, tree, rev(d, br), tag_, sha_)))
            check("49 tag %s%s -> no pass" % (tag_, " (a branch of that name)" if setup else ""), rc == 0
                  and mandate(d, "PUSHPASS") is None and mandate(d, "RELEASEPASS") is None and want in out, out)
        # item 49: the close asks one question; "Post and close (devproc)" is the post's go and the word to close
        d = project(root, "po8")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_,
                                                     picked="Post and close (devproc) (Recommended)"))
        # item 36 (D-01): the click closes the task itself: the CLOSED record and the Status line, written by the hook
        p, rec, t = mandate(d, "POSTPASS") or {}, mandate(d, "CLOSED") or {}, task_md(d)
        check("36 Post and close -> the post pass, the task closed at the click (record and Status line)", rc == 0
              and [e.get("id") for e in p.get("posts", [])] == ["32"] and p.get("closes") is True
              and "2026-12-04-item-9-x" in rec and re.search(r"(?m)^- Status: closed \S+ at [0-9a-f]{12}$", t)
              and "The owner's click closed the task" in out and "do not set the Status line yourself" in out, out)
        check("36 Post and close -> gate line with the close", 'post: "Post and close (devproc)" for 32' in
              decisions_md(d) and "; task closed " in decisions_md(d), decisions_md(d)[-300:])
        d = project(root, "po9")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_))
        check("49 Post (devproc) alone -> a post pass, the task stays open", rc == 0
              and mandate(d, "POSTPASS") is not None and mandate(d, "CLOSED") is None
              and "- Status: open" in task_md(d) and "closed the task" not in out, out)
        # items 36 + 42 (D-01): one click, one line per item; Done only for a shipped task and the Done label
        two = "devproc post: 32 sha256=%s\ndevproc post: 33 sha256=%s" % (sha_, "cd" * 32)
        d = project(root, "pm1")
        rc, out = run(script, ["--hook"], d, post_ev(d, two, picked="Post and close (devproc)"))
        p = mandate(d, "POSTPASS") or {}
        check("42 two lines, one click -> one pass with both posts, each command named", rc == 0
              and [(e.get("id"), e.get("sha256")) for e in p.get("posts", [])] == [("32", sha_), ("33", "cd" * 32)]
              and "post 32 FILE --sha256 " + sha_ in out and "post 33 FILE --sha256 " + "cd" * 32 in out, out)
        d = project(root, "pm2")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=%s\ndevproc post: 32 sha256=%s"
                                                     % (sha_, "cd" * 32)))
        check("42 the same item twice -> no pass, said", rc == 0 and mandate(d, "POSTPASS") is None
              and "names an item twice" in out, out)
        d = project(root, "pm3")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=%s done" % sha_,
                                                     picked="Post and close (devproc)"))
        check("42 a done line without the Done label -> no pass, not closed", rc == 0
              and mandate(d, "POSTPASS") is None and mandate(d, "CLOSED") is None
              and "but the answer was not" in out, out)
        d = project(root, "pm4")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=" + sha_,
                                                     picked="Post, close, Done (devproc)"))
        check("42 the Done label with no done line -> no pass, not closed", rc == 0
              and mandate(d, "POSTPASS") is None and mandate(d, "CLOSED") is None and "no line says" in out, out)
        # item 71: one line for items that share the file: a comma list with numeric ranges
        d = project(root, "pl1")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 3, 27-30 sha256=%s\ndevproc post: 5 sha256=%s"
                                                     % (sha_, "cd" * 32)))
        p = mandate(d, "POSTPASS") or {}
        check("71 a list line with a range, then a line of its own -> one post each, in order, each command named",
              rc == 0 and [(e.get("id"), e.get("sha256")) for e in p.get("posts", [])]
              == [(i, sha_) for i in ("3", "27", "28", "29", "30")] + [("5", "cd" * 32)]
              and all("post %s FILE --sha256 %s" % (i, sha_) in out for i in ("3", "27", "28", "29", "30"))
              and "post 5 FILE --sha256 " + "cd" * 32 in out, out)
        d = project(root, "pl2")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: AB-12,AB-13 sha256=" + sha_))
        p = mandate(d, "POSTPASS") or {}
        check("71 ids with a dash that are not numbers -> each one item, no range", rc == 0
              and [e.get("id") for e in p.get("posts", [])] == ["AB-12", "AB-13"], out)
        d = project(root, "pl3")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 3,4 sha256=%s done" % sha_,
                                                     picked="Post and close (devproc)"))
        check("71 a list line with done, no Done label -> no pass, not closed (done holds for each item)", rc == 0
              and mandate(d, "POSTPASS") is None and mandate(d, "CLOSED") is None
              and "but the answer was not" in out, out)
        for name, text, want in (("pl5", "3-5\ndevproc post: 4", "names an item twice"),
                                 ("pl6", "3,3", "names an item twice"),
                                 ("pl7", "30-27", "not a range of item numbers"),
                                 ("pl8", "5-5", "not a range of item numbers"),
                                 ("pl9", "07-09", "not a range of item numbers"),
                                 ("pl10", "1-60", "not a range of item numbers"),
                                 ("pl11", "1-40,41-60", "more than 50"),
                                 ("pl12", "3,,4\ndevproc post: 5", "not a line the hook can read"),
                                 ("pl13", "3 4\ndevproc post: 5", "not a line the hook can read"),
                                 ("pl15", "3\n2. devproc post: 5", "not a line the hook can read"),
                                 ("pl14", "1234567890-1234567891", "not a range of item numbers")):
            d = project(root, name)
            first, _, rest = text.partition("\n")
            q = "devproc post: %s sha256=%s" % (first, sha_) + ("\n%s sha256=%s" % (rest, "cd" * 32) if rest else "")
            rc, out = run(script, ["--hook"], d, post_ev(d, q))
            check("71 post line %r -> no pass, said" % text.replace("\n", " + ")[:40], rc == 0
                  and mandate(d, "POSTPASS") is None and want in out, out)
        d = project(root, "pl16")
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 1-50 sha256=" + sha_))
        p = mandate(d, "POSTPASS") or {}
        check("71 the widest range, 1-50 (50 items, the most a question may name) -> one post each", rc == 0
              and [e.get("id") for e in p.get("posts", [])] == [str(n) for n in range(1, 51)], out)

        # D-03: shipped is read from origin itself (git ls-remote), so each project pushes to its bare origin
        main_ = ("push", "-q", "origin", "HEAD:refs/heads/main")
        tag1 = (("tag", "-a", "v0.1.0", "-m", "rel"), ("push", "-q", "origin", "v0.1.0"))
        later = ("commit", "-q", "--allow-empty", "-m", "later")
        for name, steps, want_done, says, what in (
                ("ds1", (main_,) + tag1, True, None, "shipped (origin's main and a pushed tag hold HEAD)"),
                ("ds2", tag1, False, "origin has no default branch", "no branch on origin"),
                ("ds3", tag1 + (later, main_), False, "no v* release tag on origin is at HEAD",
                 "the pushed tag is on an older commit"),
                ("ds4", (main_,), True, None, "no v* tags on origin: its main is enough"),
                ("ds5", (main_, later) + tag1, False, "not at HEAD", "HEAD not on origin's main"),
                ("ds6", tag1 + (later, main_, ("tag", "-a", "v0.2.0", "-m", "local only")), False,
                 "no v* release tag on origin is at HEAD", "the new tag not pushed (a failed tag push)"),
                ("ds7", (("update-ref", "refs/remotes/origin/main", "HEAD"), ("tag", "-a", "v0.1.0", "-m", "x")), False,
                 "origin has no default branch", "refs made in this clone only"),
                ("ds8", (main_, later, ("push", "-q", "origin", "HEAD:refs/heads/trunk")), True, None,
                 "origin's HEAD names trunk, main is behind"),
                ("ds9", (main_, ("remote", "set-url", "origin", os.path.join(root, "gone.git"))), False,
                 "origin could not be read", "origin unreachable"),
                # review round 2: the task's own work, an origin of its own, a tracker that can set Done
                ("ds10", (main_,) + tag1, False,
                 "tracked files have changes that are not committed", "the task's work staged, not committed"),
                ("ds11", (main_,) + tag1, False, "holds no commit of the task",
                 "HEAD is the baseline (the last release, no task commit)"),
                ("ds12", (main_,) + tag1 + (("remote", "remove", "origin"),), False, "there is no origin remote",
                 "no origin remote"),
                ("ds13", (main_,) + tag1 + (("clone", "-q", "--bare", ".", "inner.git"),
                                             ("remote", "set-url", "origin", "./inner.git")), False,
                 "origin is a folder inside the project", "origin a folder made inside the project"),
                ("ds14", (main_,) + tag1, False, "doneCommand is not set", "shipped, but no doneCommand"),
                ("ds15", (main_,) + tag1, False, "the task has no baseline", "no baseline .meta"),
                # review round 3: a tag commit this clone lacks, a relative URL with no dot, a URL that is an option
                ("ds16", (main_,) + tag1, True, None, "origin also has a tag on a commit this clone lacks"),
                ("ds17", (main_,) + tag1 + (("clone", "-q", "--bare", ".", "inner.git"),
                                             ("remote", "set-url", "origin", "inner.git")), False,
                 "origin is a folder inside the project", "origin a relative folder inside the project, no dot"),
                ("ds18", (main_,) + tag1, False, "origin's URL starts with -", "origin's URL starts with -"),
                # review round 4 (D-07): a graft made in this clone, a URL rewritten twice, a %-encoded file:// path,
                # a baseline .meta that is a link
                ("ds19", (("push", "-q", "origin", "HEAD~1:refs/heads/main"), ("tag", "-a", "v0.1.0", "-m", "x", "HEAD~1"),
                          ("push", "-q", "origin", "v0.1.0"), ("replace", "--graft", "HEAD~1", "HEAD")), False,
                 "not at HEAD", "a graft makes HEAD look like the pushed history"),
                ("ds20", (main_,) + tag1 + (("clone", "-q", "--bare", ".", os.path.join("sub", "x.git")),
                                             ("remote", "set-url", "origin", "https://a.invalid/x.git")), False,
                 "origin is a folder inside the project", "a pushInsteadOf, then an insteadOf, to a folder inside"),
                ("ds21", (main_,) + tag1 + (("clone", "-q", "--bare", ".", "inner.git"),), False,
                 "is not a plain file:///", "a %-encoded file:// URL to a folder inside"),
                ("ds22", (main_,) + tag1, False, "the task has no baseline", "the baseline .meta is a link"),
                # review round 5: a non-v tag whose name ends in refs/tags/v..., a branch name that is not UTF-8
                ("ds23", (("tag", "-a", "v0.1.0", "-m", "x", "HEAD~1"), ("push", "-q", "origin", "v0.1.0"), main_,
                          ("tag", "x/refs/tags/v9"), ("push", "-q", "origin", "x/refs/tags/v9")), False,
                 "no v* release tag on origin is at HEAD", "only a non-v tag ending in refs/tags/v9 at HEAD"),
                ("ds24", (main_,) + tag1 + (("push", "-q", "origin", "HEAD:" + os.fsdecode(b"refs/heads/x\xff")),),
                 True, None, "origin has a branch whose name is not UTF-8"),
                # review round 6: origin's HEAD names a branch that is not UTF-8 and is behind; a %FF file:// URL
                ("ds25", tag1 + (("push", "-q", "origin", "HEAD~1:" + os.fsdecode(b"refs/heads/x\xff")),), False,
                 "not at HEAD", "origin's default branch is not UTF-8 and behind HEAD"),
                ("ds26", (main_,) + tag1 + (("clone", "-q", "--bare", ".", "inner.git"),), False,
                 "is not a plain file:///", "a %FF file:// URL through a link to a folder inside"),
                # review round 7: a file:// URL with a host part, which git drops
                ("ds27", (main_,) + tag1 + (("clone", "-q", "--bare", ".", "inner.git"),), False,
                 "is not a plain file:///", "a file://..<path> URL to a folder inside"),
                # review round 8: brackets in a file:// URL, a path that starts with //
                ("ds28", (main_,) + tag1 + (("clone", "-q", "--bare", ".", "inner.git"),), False,
                 "is not a plain file:///", "a file:///a@[b]<path> URL to a folder inside"),
                ("ds29", (main_,) + tag1 + (("clone", "-q", "--bare", ".", "inner.git"),), False,
                 "origin is a folder inside the project", "a file:////<path> URL (a leading //) to a folder inside"),
                # item 63 (0.2.41, F-61): line 2 of the baseline .meta as `head: <id>`; other forms stay unread
                ("ds30", (main_,) + tag1, True, None, "the baseline .meta says head: <id> (item 63)"),
                ("ds31", (main_,) + tag1, False, "the task has no baseline", "the baseline .meta says commit: <id>"),
                ("ds32", (main_,) + tag1, False, "the task has no baseline", "the baseline .meta says head: <12 chars>")):
            d = project(root, name)
            base_ = rev(d, "HEAD")
            os.makedirs(os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "run"), exist_ok=True)
            with open(os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "run",
                                   "baseline-x.meta"), "w") as fh:
                fh.write("2026-12-04T10:00:00+07:00\n%s\n0\ncommand: x\nexit: 0\n"
                         % {"ds30": "head: " + base_, "ds31": "commit: " + base_,
                            "ds32": "head: " + base_[:12]}.get(name, base_))
            if name != "ds14":
                with open(os.path.join(d, ".claude", "devproc", "config.json"), "w") as fh:
                    json.dump({"tracker": {"kind": "github-project", "doneCommand": ["x", "{id}", "{file}"]}}, fh)
            if name != "ds11":  # the task's own commit after its baseline
                with open(os.path.join(d, "work.txt"), "w") as fh:
                    fh.write("work\n")
                sh("git", "add", "work.txt", cwd=d)
                sh("git", "commit", "-q", "-m", "task work", cwd=d)
            if name == "ds15":
                os.remove(os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "run", "baseline-x.meta"))
            if name == "ds10":  # a staged change left after the push
                with open(os.path.join(d, "work.txt"), "w") as fh:
                    fh.write("more work\n")
                sh("git", "add", "work.txt", cwd=d)
            for step in steps:
                sh("git", *step, cwd=d)
            if name == "ds8":
                sh("git", "--git-dir", d + ".git", "symbolic-ref", "HEAD", "refs/heads/trunk", cwd=root)
            if name == "ds16":  # another clone pushes a tag on a commit this clone never fetched
                sh("git", "clone", "-q", d + ".git", d + "-other", cwd=root)
                sh("git", "commit", "-q", "--allow-empty", "-m", "elsewhere", cwd=d + "-other")
                sh("git", "tag", "-a", "v0.0.9", "-m", "elsewhere", cwd=d + "-other")
                sh("git", "push", "-q", "origin", "v0.0.9", cwd=d + "-other")
            if name == "ds20":  # push URL https://b.invalid/x.git, which ls-remote reads as the folder sub/x.git
                sh("git", "config", "url.https://b.invalid/.pushInsteadOf", "https://a.invalid/", cwd=d)
                sh("git", "config", "url.%s/.insteadOf" % os.path.join(d, "sub"), "https://b.invalid/", cwd=d)
            if name == "ds21":  # the project folder's first letter written as %64 ("d")
                sh("git", "remote", "set-url", "origin", "file://%s/%%64%s/inner.git" % (root, name[1:]), cwd=d)
            if name == "ds25":  # origin's HEAD names the branch x<0xff>
                sh("git", "--git-dir", d + ".git", "symbolic-ref", "HEAD", os.fsdecode(b"refs/heads/x\xff"), cwd=root)
            if name == "ds26":  # a link outside the project, named l<0xff>, to inner.git; the URL spells it %FF
                os.symlink(os.path.join(d, "inner.git"), os.path.join(root, os.fsdecode(b"ds26-l\xff")))
                sh("git", "remote", "set-url", "origin", "file://%s/ds26-l%%FF" % root, cwd=d)
            if name == "ds27":  # git reads the path from the first / and drops the host part ".."
                sh("git", "remote", "set-url", "origin", "file://..%s/inner.git" % d, cwd=d)
            if name == "ds28":  # git skips a bracketed host part
                sh("git", "remote", "set-url", "origin", "file:///a@[b]%s/inner.git" % d, cwd=d)
            if name == "ds29":  # a path that starts with //, read as /
                sh("git", "remote", "set-url", "origin", "file:///%s/inner.git" % d, cwd=d)
            if name == "ds22":  # the only baseline .meta is a link to a file outside the task
                meta_ = os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "run", "baseline-x.meta")
                os.rename(meta_, os.path.join(d, "outside.meta"))
                os.symlink(os.path.join(d, "outside.meta"), meta_)
            if name == "ds18":  # git config will not take a value that starts with -, so the file is edited
                cfg_ = os.path.join(d, ".git", "config")
                with open(cfg_) as fh:
                    text_ = fh.read()
                with open(cfg_, "w") as fh:
                    fh.write(re.sub(r"(?m)^(\s*url = ).*$", r"\1-x", text_, count=1))
            rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 sha256=%s done" % sha_,
                                                         picked="Post, close, Done (devproc) (Recommended)"))
            p = mandate(d, "POSTPASS") or {}
            done = [e.get("done") for e in p.get("posts", [])]
            ok = rc == 0 and done == [want_done] and "2026-12-04-item-9-x" in (mandate(d, "CLOSED") or {})
            if want_done:
                ok = ok and "--sha256 %s --done`" % sha_ in out and "No item is set Done" not in out
            else:
                ok = ok and "--done" not in out and "No item is set Done: " in out and says in out
            if name == "ds25":  # review round 6: the click's gate line is written, the name as an escape
                dec_ = os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "DECISIONS.md")
                ok = ok and os.path.isfile(dec_) and "x\\udcff is at" in open(dec_, encoding="utf-8").read()
            check("42 Done label, %s -> %s" % (what, "done" if want_done else "no Done, said"), ok, out)
        # item 36 (D-01): "Mark closed (devproc)" with no post; any other answer closes nothing
        def close_ev(d, picked):
            q = {"question": "Mark the task closed?", "header": "Close",
                 "options": [{"label": "Mark closed (devproc)"}, {"label": "Not yet"}]}
            return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
                               "tool_input": {"questions": [q]},
                               "tool_response": {"questions": [q], "answers": {q["question"]: picked}}})
        d = project(root, "cl1")
        rc, out = run(script, ["--hook"], d, close_ev(d, "Mark closed (devproc) (Recommended)"))
        check("36 Mark closed -> record, Status line, gate line", rc == 0
              and "2026-12-04-item-9-x" in (mandate(d, "CLOSED") or {})
              and re.search(r"(?m)^- Status: closed \S+ at [0-9a-f]{12}$", task_md(d))
              and 'close: "Mark closed (devproc)"' in decisions_md(d) and "closed task" in out, out)
        d = project(root, "cl2")
        rc, out = run(script, ["--hook"], d, close_ev(d, "Not yet"))
        check("36 Close question, Not yet -> nothing closed, the answer recorded", rc == 0
              and mandate(d, "CLOSED") is None and "- Status: open" in task_md(d)
              and 'Close: "Not yet"' in decisions_md(d), out)
        d = project(root, "cl3")
        outside = os.path.join(root, "cl3-outside.json")
        with open(outside, "w") as fh:
            fh.write('{"keep": 1}\n')
        os.symlink(outside, os.path.join(d, ".claude", "devproc", "CLOSED"))
        rc, out = run(script, ["--hook"], d, close_ev(d, "Mark closed (devproc)"))
        with open(outside) as fh:
            kept = fh.read()
        check("36 a CLOSED link -> replaced by a file, its target untouched (S-1)", rc == 0
              and not os.path.islink(os.path.join(d, ".claude", "devproc", "CLOSED"))
              and set(mandate(d, "CLOSED") or {}) == {"2026-12-04-item-9-x"} and kept == '{"keep": 1}\n', out)
        d = project(root, "cl4")
        with open(os.path.join(d, ".claude", "devproc", "CLOSED"), "w") as fh:
            fh.write('{"2026-12-01-older": {"at": "x", "head": "y"}}\n')
        rc, out = run(script, ["--hook"], d, close_ev(d, "Mark closed (devproc)"))
        check("36 an existing record keeps its tasks", rc == 0
              and set(mandate(d, "CLOSED") or {}) == {"2026-12-01-older", "2026-12-04-item-9-x"}, out)
        # review round 1: a TASK.md with no Status line gets one under Ticket, else under the title (a last line
        # with no newline included); a Close question in the same prompt as a Post question closes nothing
        for name, text, want in (
                ("cl6", "# Task: t\n- Ticket: item 3\nScope.\n", r"\A# Task: t\n- Ticket: item 3\n- Status: closed \S+ at "
                 r"[0-9a-f]{12}\nScope\.\n\Z"),
                ("cl7", "# Task: t", r"\A# Task: t\n- Status: closed \S+ at [0-9a-f]{12}\n\Z")):
            d = project(root, name)
            task_md(d, text)
            rc, out = run(script, ["--hook"], d, close_ev(d, "Mark closed (devproc)"))
            check("36 no Status line (%s) -> the Status line %s" % (
                "a Ticket line" if name == "cl6" else "a title with no newline",
                "under Ticket" if name == "cl6" else "under the title"), rc == 0 and re.search(want, task_md(d)),
                  task_md(d) + out)
        d = project(root, "cl8")
        both = json.loads(post_ev(d, "devproc post: 32 sha256=" + sha_))
        cq = json.loads(close_ev(d, "Mark closed (devproc)"))["tool_input"]["questions"][0]
        both["tool_input"]["questions"].append(cq)
        both["tool_response"]["questions"].append(cq)
        both["tool_response"]["answers"][cq["question"]] = "Mark closed (devproc)"
        rc, out = run(script, ["--hook"], d, json.dumps(both))
        check("36 Post and Close in one prompt -> the post pass, the Close not read, said", rc == 0
              and (mandate(d, "POSTPASS") or {}).get("closes") is False and mandate(d, "CLOSED") is None
              and "- Status: open" in task_md(d) and "came with a Post question" in out, out)
        d = project(root, "cl5", status="closed 2026-12-05T10:00:00+07:00 at abc")
        rc, out = run(script, ["--hook"], d, close_ev(d, "Mark closed (devproc)"))
        check("36 Mark closed on a task that is not open -> not closed again, said", rc == 0
              and mandate(d, "CLOSED") is None and "not open" in out, out)

        # item 51 (D-01): git ids as their first 12 characters; the notes and the close file named in the task's run/
        def run_dir(d, *files):
            """The task's run/ folder with the files given as (name, text); returns the folder."""
            r_dir = os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "run")
            os.makedirs(r_dir, exist_ok=True)
            for name, text in files:
                os.makedirs(os.path.dirname(os.path.join(r_dir, name)), exist_ok=True)
                with open(os.path.join(r_dir, name), "w") as fh:
                    fh.write(text)
            return r_dir

        def sha_of(path):
            return __import__("hashlib").sha256(open(path, "rb").read()).hexdigest()
        d = started(root, "sh1")
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s"
                                                     % (br, tree[:12], rev(d, br)[:12])))
        p = mandate(d, "PUSHPASS")
        check("51 commit+push with 12-character ids -> pass with the full tree and parent", rc == 0 and p is not None
              and p.get("next") == {"ref": "refs/heads/" + br, "tree": tree, "parent": rev(d, br)}, out)
        d = started(root, "sh2")
        tree = staged(d)
        staged(d, "more.txt")
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s"
                                                     % (br, tree[:12], rev(d, br)[:12])))
        check("51 a 12-character tree that is not the staged one -> no pass", rc == 0
              and mandate(d, "PUSHPASS") is None and "are not the tree" in out, out)
        d = started(root, "sh3")
        tree = staged(d)
        for n_ in (11, 13):
            rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s"
                                                         % (br, tree[:n_], rev(d, br)[:12])))
            check("51 a %d-character tree -> the line is not read, no pass" % n_, rc == 0
                  and mandate(d, "PUSHPASS") is None and "exactly one line" in out, out)
        d = started(root, "sh4")
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc push: origin %s=%s" % (br, rev(d, br)[:12])))
        p = mandate(d, "PUSHPASS")
        check("51 push line with a 12-character id -> pass with the full id", rc == 0 and p is not None
              and p.get("refs") == {"refs/heads/" + br: rev(d, br)}, out)
        d = started(root, "sh5")
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc push: origin %s=%s" % (br, rev(d, "main")[:12])))
        check("51 push line with the 12 characters of another commit -> no pass", rc == 0
              and mandate(d, "PUSHPASS") is None and "is not at" in out, out)
        d = started(root, "sh6")
        r_dir = run_dir(d, ("notes-9.9.9.md", "Notes.\n"))
        tree = staged(d)
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s tag=v9.9.9 "
                                                     "notes=run/notes-9.9.9.md" % (br, tree[:12], rev(d, br)[:12])))
        r_ = mandate(d, "RELEASEPASS")
        check("51 notes named as run/<file> -> a release pass with that file's sha256, the note names its path",
              rc == 0 and r_ is not None and r_.get("notes") == sha_of(os.path.join(r_dir, "notes-9.9.9.md"))
              and r_.get("tree") == tree and mandate(d, "PUSHPASS") is not None
              and "FILE: .claude/devproc/tasks/2026-12-04-item-9-x/run/notes-9.9.9.md," in out, out)
        for name, setup, rel, want in (
                ("sh7", None, "run/missing.md", "is not a file in the task's run/ folder"),
                ("sh8", "up", "run/sub/../../TASK.md", "is not a file in the task's run/ folder"),
                ("sh9", "link", "run/link.md", "is not a file in the task's run/ folder"),
                ("sh10", "dir", "run/sub", "is not a regular file"),
                ("sh11", "big", "run/big.md", "is not a regular file of at most 2 MiB")):
            d = started(root, name)
            r_dir = run_dir(d, ("sub/x.md", "x\n"))
            if setup == "link":
                os.symlink(os.path.join(r_dir, "sub", "x.md"), os.path.join(r_dir, "link.md"))
            if setup == "big":
                run_dir(d, ("big.md", "x" * (2 * 1024 * 1024 + 1)))
            tree = staged(d)
            rc, out = run(script, ["--hook"], d, push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s "
                                                         "tag=v9.9.9 notes=%s" % (br, tree[:12], rev(d, br)[:12], rel)))
            check("51 notes %s -> no pass" % rel, rc == 0 and mandate(d, "PUSHPASS") is None
                  and mandate(d, "RELEASEPASS") is None and want in out, out)
        d = project(root, "sp1")
        r_dir = run_dir(d, ("close-1/close.md", "Close note.\n"))
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 file=run/close-1/close.md"))
        p = mandate(d, "POSTPASS")
        check("51 post line with file=run/<path> -> a post pass with that file's sha256, the note names its path",
              rc == 0 and p is not None and [e.get("id") for e in p.get("posts", [])] == ["32"]
              and p["posts"][0].get("sha256") == sha_of(os.path.join(r_dir, "close-1", "close.md"))
              and "--sha256 " + p["posts"][0].get("sha256", "-") in out
              and "FILE: .claude/devproc/tasks/2026-12-04-item-9-x/run/close-1/close.md)" in out, out)
        d = project(root, "sp2")
        r_dir = run_dir(d)
        os.symlink(os.path.join(d, ".claude", "devproc", "config.json"), os.path.join(r_dir, "close.md"))
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 file=run/close.md"))
        check("51 post file that is a link -> no pass", rc == 0 and mandate(d, "POSTPASS") is None
              and "is not a file in the task's run/ folder" in out, out)
        # review round 1: run/ itself a link to a folder outside the task; a FIFO; a link the realpath compare missed
        d = project(root, "sp3")
        outside = os.path.join(root, "sp3-outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "close.md"), "w") as fh:
            fh.write("Not the task's.\n")
        os.symlink(outside, os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "run"))
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 32 file=run/close.md"))
        check("51 run/ itself a link to a folder outside the task -> no pass", rc == 0
              and mandate(d, "POSTPASS") is None and "is not a file in the task's run/ folder" in out, out)
        d = project(root, "pl4")  # item 71
        r_dir = run_dir(d, ("close-1/close.md", "Close note.\n"))
        rc, out = run(script, ["--hook"], d, post_ev(d, "devproc post: 3,4 file=run/close-1/close.md"))
        p, f_sha = mandate(d, "POSTPASS") or {}, sha_of(os.path.join(r_dir, "close-1", "close.md"))
        check("71 a list line with file=run/<path> -> each item gets that file's sha256", rc == 0
              and [(e.get("id"), e.get("sha256")) for e in p.get("posts", [])] == [("3", f_sha), ("4", f_sha)], out)

        def in_hook(code, *args):
            """Run code with the hook's module loaded as u, 20 s at most (a hang is red, not a stuck run)."""
            pre = ("import importlib.util, sys\nspec = importlib.util.spec_from_file_location('u', sys.argv[1])\n"
                   "u = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(u)\n")
            try:
                r = subprocess.run([sys.executable, "-I", "-c", pre + code, script] + list(args), capture_output=True,
                                   text=True, timeout=20, env=ENV, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                return "TIMEOUT: the hook hung"
            return r.stdout + r.stderr
        refused = ("try:\n    print('SHA', u.run_file_sha256(sys.argv[2], '2026-12-04-item-9-x', sys.argv[3]))\n"
                   "except u.Refused as e:\n    print('REFUSED', e)\n")
        d = project(root, "sp4")
        os.mkfifo(os.path.join(run_dir(d), "pipe"))
        out = in_hook(refused, d, "run/pipe")
        check("51 a FIFO in run/ -> refused at once, no hang", "REFUSED run/pipe is not a regular file" in out, out)
        d = project(root, "sp5")
        r_dir = run_dir(d, ("real.md", "x\n"))
        os.symlink("real.md", os.path.join(r_dir, "link.md"))
        out = in_hook("u.os.path.realpath = lambda p: p  # the file swapped for a link after the compare\n" + refused,
                      d, "run/link.md")
        check("51 a link the path compare did not see -> the open refuses it", "REFUSED run/link.md is not a file"
              in out, out)
        # S-1 (review round 2 of item 33, D-03): the hook never writes through a link an agent planted: at an old
        # temp name, a linked task folder, a linked TASK.md or DECISIONS.md
        t9dir = lambda d: os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x")

        def victim(d, name="victim.txt"):
            v = os.path.join(root, os.path.basename(d) + "-" + name)
            with open(v, "w") as fh:
                fh.write("victim\n")
            return v

        def text_of(p):
            with open(p) as fh:
                return fh.read()
        d = project(root, "s1a")
        task_md(d, "# Task: t\n- Status: open\n- Range: r\n")
        va, vd, vb = victim(d, "a"), victim(d, "d"), victim(d, "b")
        os.symlink(va, os.path.join(t9dir(d), "TASK.md.tmp"))
        os.symlink(vd, os.path.join(t9dir(d), "DECISIONS.md"))
        os.symlink(vb, os.path.join(d, ".claude", "devproc", "AUTONOMOUS.tmp"))
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("S-1 links at TASK.md.tmp, AUTONOMOUS.tmp and DECISIONS.md -> none followed, the switch made",
              rc == 0 and text_of(va) == text_of(vd) == text_of(vb) == "victim\n" and mandate(d, "AUTONOMOUS") is not None
              and "- Mode: autonomous" in task_md(d), out)
        d = started(root, "s1p")
        vp = victim(d, "p")
        os.symlink(vp, os.path.join(d, ".claude", "devproc", "PUSHPASS.tmp"))
        rc, out = run(script, ["--hook"], d, push_ev(d, "devproc push: origin %s=%s" % (br, rev(d, br))))
        check("S-1 a link at PUSHPASS.tmp -> not followed, the pass made", rc == 0 and text_of(vp) == "victim\n"
              and mandate(d, "PUSHPASS") is not None, out)
        d = project(root, "s1f")
        task_md(d, "# Task: t\n- Status: open\n- Range: r\n")
        out_dir = os.path.join(root, "s1f-outside")
        os.rename(t9dir(d), out_dir)
        os.symlink(out_dir, t9dir(d))
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("S-1 a linked task folder -> TASK.md out there not written, said", rc == 0
              and "Mode:" not in text_of(os.path.join(out_dir, "TASK.md")) and "could not be written" in out, out)
        d = project(root, "s1t")
        real = os.path.join(root, "s1t-real.md")
        os.rename(os.path.join(t9dir(d), "TASK.md"), real)
        with open(real, "a") as fh:
            fh.write("- Range: r\n")
        os.symlink(real, os.path.join(t9dir(d), "TASK.md"))
        rc, out = switch(script, d, picked="Autonomous (devproc)")
        check("S-1 a linked TASK.md -> left a link, its target not written", rc == 0
              and os.path.islink(os.path.join(t9dir(d), "TASK.md")) and "Mode:" not in text_of(real), out)
        # review round 4: Unattended asked with another question (no Range read or written) on a linked TASK.md
        ev = json.loads(event(d, picked="Unattended (devproc)"))
        nq = {"question": "Next?", "header": "Next", "options": [{"label": "Go", "description": "x"},
                                                                 {"label": "Stop", "description": "y"}]}
        for part in (ev["tool_input"], ev["tool_response"]):
            part["questions"].append(nq)
        ev["tool_response"]["answers"]["Next?"] = "Go"
        rc, out = run(script, ["--hook"], d, json.dumps(ev))
        check("S-1 Unattended + another question on a linked TASK.md -> refused, no switch", rc == 0
              and mandate(d) is None and "cannot be read safely" in out
              and os.path.islink(os.path.join(t9dir(d), "TASK.md")), out)
        d = project(root, "s1n")
        vn = victim(d, "n")
        os.symlink(vn, os.path.join(t9dir(d), "DECISIONS.md"))
        out = in_hook("u.os.path.islink = lambda p: False  # a link made after the check\n"
                      "u.gate_line(sys.argv[2], '2026-12-04-item-9-x', 'a gate')\nprint('DONE')\n", d)
        check("S-1 a DECISIONS.md link the check did not see -> the append does not follow it", "DONE" in out
              and text_of(vn) == "victim\n", out)
        # review round 3: a link at TASK.md is not read where it is opened (its target would be copied into the
        # task's TASK.md), also one swapped in after any check, and neither is a pipe
        d = project(root, "s1r")
        vr = victim(d, "r")
        os.remove(os.path.join(t9dir(d), "TASK.md"))
        os.symlink(vr, os.path.join(t9dir(d), "TASK.md"))
        out = in_hook("print('SET', u.set_mode_line(sys.argv[2], '2026-12-04-item-9-x', 'x'))\n"
                      "try:\n    u.set_range(sys.argv[2], '2026-12-04-item-9-x', 'r')\n    print('RANGE written')\n"
                      "except OSError:\n    print('RANGE refused')\n", d)
        check("S-1 a TASK.md link the check did not see -> not read, not replaced", "SET False" in out
              and "RANGE refused" in out and os.path.islink(os.path.join(t9dir(d), "TASK.md"))
              and text_of(vr) == "victim\n", out)
        d = project(root, "s1q")
        os.remove(os.path.join(t9dir(d), "TASK.md"))
        os.mkfifo(os.path.join(t9dir(d), "TASK.md"))
        out = in_hook("print('SET', u.set_mode_line(sys.argv[2], '2026-12-04-item-9-x', 'x'))\n", d)
        check("S-1 a pipe at TASK.md -> not read, left a pipe", "SET False" in out
              and stat.S_ISFIFO(os.lstat(os.path.join(t9dir(d), "TASK.md")).st_mode), out)
        # review round 3: a rewritten file keeps its mode; a new one gets what a plain open gives (0666 less umask)
        d = project(root, "s1m")
        task_md(d, "# Task: t\n- Status: open\n- Range: r\n")
        os.chmod(os.path.join(t9dir(d), "TASK.md"), 0o640)
        mask, old_mask = 0o022, os.umask(0o022)  # round 4: a fixed umask, so 0666 less it is never 0600
        try:
            rc, out = switch(script, d, picked="Autonomous (devproc)")
        finally:
            os.umask(old_mask)
        try:  # a switch that did not happen is a red case, never the test's own crash
            modes = (os.stat(os.path.join(t9dir(d), "TASK.md")).st_mode & 0o7777,
                     os.stat(os.path.join(d, ".claude", "devproc", "AUTONOMOUS")).st_mode & 0o7777)
        except OSError:
            modes = (-1, -1)
        check("round 3 TASK.md keeps 0640, a new switch file gets 0666 less the umask", rc == 0
              and modes == (0o640, 0o666 & ~mask) and "- Mode: autonomous" in task_md(d), "%o %o %s" % (modes + (out,)))
        # review round 4 of item 49: the push pass cannot be written: the release pass goes too. Since S-1 the temp
        # name is new each time, so the failure is made in the hook's own process (moved here from case cp13)
        d = started(root, "cp13")
        tree = staged(d)
        ev13 = push_ev(d, "devproc commit+push: origin %s tree=%s parent=%s tag=v9.9.9 notes=%s"
                       % (br, tree, rev(d, br), sha_))
        out = in_hook("orig = u.write_json\n"
                      "def failing(p, data):\n"
                      "    if p.endswith('PUSHPASS'):\n"
                      "        raise OSError('no room')\n"
                      "    orig(p, data)\n"
                      "u.write_json = failing\n"
                      "u.hook(sys.argv[3])\n", d, ev13)
        check("49 push pass not written -> no release pass either", mandate(d, "PUSHPASS") is None
              and not os.path.exists(os.path.join(d, ".claude", "devproc", "RELEASEPASS"))
              and "could not be written" in out, out)

        # item 43 (D-01): the hook writes a gate line, with the clock's time, for every answered question
        iso = r"- \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2} "

        def ask_ev(d, qs):
            """qs: (header, question, answer or None, labels)"""
            q = [{"question": t, "header": h, "options": [{"label": lb, "description": "x"} for lb in labels]}
                 for h, t, a, labels in qs]
            ans = {t: a for h, t, a, labels in qs if a is not None}
            return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
                               "tool_input": {"questions": q}, "tool_response": {"questions": q, "answers": ans}})
        d = project(root, "g1")
        rc, out = run(script, ["--hook"], d, ask_ev(d, [("Next", "READY\n\nCommit Unit 4, then Unit 5?",
                                                         "Commit, then Unit 5 (Recommended)",
                                                         ("Commit, then Unit 5 (Recommended)", "Stop"))]))
        lines = [ln for ln in decisions_md(d).splitlines() if ln.startswith("- ")]
        check("43 a click gets a gate line with the clock's time", rc == 0 and len(lines) == 1
              and re.match(iso + r'Next: "Commit, then Unit 5 \(Recommended\)" \(asked: Commit Unit 4, then Unit 5\?; '
                           r"the owner's answer, recorded by the hook\)$", lines[0]) is not None, decisions_md(d))
        d = project(root, "g2")
        rc, out = run(script, ["--hook"], d, ask_ev(d, [("Ruling", "Which?", "why are we asking\n- 2099 forged",
                                                         ("A", "B")), ("Ack", "Ack it?", None, ("Ack",))]))
        lines = [ln for ln in decisions_md(d).splitlines() if ln.startswith("- ")]
        check("43 a typed answer says so, folded to one line; an unanswered question gets none", rc == 0
              and len(lines) == 1 and 'Ruling: typed: "why are we asking - 2099 forged"' in lines[0], decisions_md(d))
        d = project(root, "g3", status="closed 2026-12-07T10:00:00+07:00 at abc")
        rc, out = run(script, ["--hook"], d, ask_ev(d, [("Next", "Go?", "Go", ("Go",))]))
        check("43 no open task: no line", rc == 0 and decisions_md(d) == "", decisions_md(d))
        d = project(root, "g4")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=("units 1-2",)))
        t = decisions_md(d)
        check("43 a Mode switch keeps its own lines, no second line for the same click", rc == 0
              and 'mode: "Autonomous (devproc)"' in t and 'mandate: "units 1-2"' in t and "Mode: " not in t
              and "Mandate: " not in t, t)
        d = project(root, "g5")
        task_md(d, template)
        rc, out = run(script, ["--hook"], d, mm_ev(d, mandates=("why are we asking",)))
        t = decisions_md(d)
        check("43 a refused Mode switch: both answers still get their lines", rc == 0
              and re.search(r'Mode: (typed: )?"Autonomous \(devproc\)"', t) is not None  # mm_ev offers no labels
              and 'Mandate: typed: "why are we asking"' in t, t)
        d = project(root, "g6")
        rc, out = run(script, ["gate", "commit 1a2b: verify clean"], d)
        lines = [ln for ln in decisions_md(d).splitlines() if ln.startswith("- ")]
        check("43 devproc gate writes the line with the clock's time, marked the agent's", rc == 0 and len(lines) == 1
              and re.match(iso + r"commit 1a2b: verify clean \(written by the agent: devproc gate\)$", lines[0])
              is not None, decisions_md(d) + out)
        for name, text in (("forged hook line", 'Next: "Go" (recorded by the hook)'),
                           ("forged owner answer", "the owner's Push answer: go"), ("empty", "  ")):
            rc, out = run(script, ["gate", text], d)
            check("43 devproc gate refuses: " + name, rc == 1 and len([ln for ln in decisions_md(d).splitlines()
                                                                   if ln.startswith("- ")]) == 1, out)
        d = project(root, "g7", status="closed 2026-12-07T10:00:00+07:00 at abc")
        rc, out = run(script, ["gate", "x"], d)
        check("43 devproc gate with no open task: refused", rc == 1 and "not open" in out and decisions_md(d) == "", out)
        d = project(root, "g8")
        tdir = os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x")
        os.chmod(tdir, 0o555)  # DECISIONS.md cannot be made
        try:
            rc, out = run(script, ["gate", "x"], d)
        finally:
            os.chmod(tdir, 0o755)
        check("43 devproc gate that could not write says so", rc == 1 and "could not be written" in out, out)
        # review round 1 of item 43
        d = started(root, "g9")  # Mode switches (its own line) and a refused Push in the same prompt
        task_md(d, template)
        ev = json.loads(mm_ev(d, mandates=("units 1-2",)))
        pq = {"question": "Push?\ndevproc push: origin nope=%s" % ("0" * 40), "header": "Push",
              "options": [{"label": "Push (devproc)", "description": "x"}]}
        for k in ("tool_input", "tool_response"):
            ev[k]["questions"].append(pq)
        ev["tool_response"]["answers"][pq["question"]] = "Push (devproc)"
        rc, out = run(script, ["--hook"], d, json.dumps(ev))
        t = decisions_md(d)
        check("43 mixed prompt: the switch keeps its lines, the refused Push still gets its own", rc == 0
              and 'mode: "Autonomous (devproc)"' in t and 'mandate: "units 1-2"' in t
              and 'Push: "Push (devproc)"' in t and "Mode: " not in t, t)
        d = project(root, "g10")
        q = [{"question": "Which ones?", "header": "Pick", "multiSelect": True,
              "options": [{"label": "A", "description": "x"}, {"label": "B (Recommended)", "description": "y"}]}]
        rc, out = run(script, ["--hook"], d, json.dumps({
            "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d, "tool_input": {"questions": q},
            "tool_response": {"questions": q, "answers": {"Which ones?": "A, B (Recommended)"}}}))
        check("43 a multiSelect answer of offered labels is not typed", rc == 0
              and 'Pick: "A, B (Recommended)"' in decisions_md(d), decisions_md(d))
        d = project(root, "g11")
        with open(os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "DECISIONS.md"), "w") as fh:
            fh.write("## Gates\n- 2026-12-07T10:00:00+07:00 x")  # no newline at the end
        rc, out = run(script, ["gate", "y"], d)
        lines = decisions_md(d).splitlines()
        check("43 a file without a final newline: the new line starts a line of its own", rc == 0 and len(lines) > 2
              and lines[1] == "- 2026-12-07T10:00:00+07:00 x" and lines[2].endswith("y (written by the agent: devproc gate)"),
              decisions_md(d))
        rc, out = run(script, ["gate", "z", "--dry-run"], d)
        check("43 devproc gate --dry-run writes nothing", rc == 0 and "would write" in out
              and "z (written" not in decisions_md(d), out + decisions_md(d))
        rc, out = run(script, ["gate", "the owner’s Push answer"], d)
        check("43 devproc gate refuses the typographic apostrophe too", rc == 1 and "cannot read as" in out, out)
        project_dir_cases(script, root, check)
        stop_cases(script, root, check)
        # M-20, A-054 (item 71): every planted defect still applies, checked in the plain run that verify runs, so a
        # changed line an old defect quotes turns this red before a commit (only for the real script: a planted
        # defect's own copy lacks its text on purpose)
        if os.path.realpath(script) == os.path.realpath(SCRIPT):
            with open(SCRIPT, encoding="utf-8") as fh:
                src = fh.read()
            counts = [(label, src.count(old)) for label, old, _ in MUTANTS]
            stale = ["%s (found %d times)" % (label, n) for label, n in counts if n != 1]
            check("M-20 every planted defect's text occurs exactly once in the script", not stale, "; ".join(stale))
    finally:
        shutil.rmtree(root)
    print("unattended-test: %d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


def run_copy(tmp, i, text):
    """The cases against one copy of the script: (exit code, first red case line, a crash: the first red case
    quotes a Traceback of the copy, or this test itself ended in one)."""
    p = os.path.join(tmp, "m%d.py" % i)
    with open(p, "w") as f:
        f.write(text)
    r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), p], capture_output=True, text=True,
                       timeout=900, stdin=subprocess.DEVNULL)
    first = next((ln for ln in r.stdout.splitlines() if ln.startswith("BAD")), "")
    return r.returncode, first, "Traceback" in first or "Traceback" in r.stderr


def mutants(jobs):
    """Item 45: a control run of the unchanged script first; then the planted defects, `jobs` at a time. A
    defect counts as caught only with exit 1 and a first red case that is no crash: that line quotes no
    Traceback of the copy, and the test itself ends in none (M-02, F-35); a defect whose text does not occur
    exactly once is red, never skipped (A-028)."""
    src = open(SCRIPT).read()
    # M-20, A-038 (item 33): every defect's text occurs exactly once, checked before anything runs
    missing = [(label, src.count(old)) for label, old, _ in MUTANTS if src.count(old) != 1]
    if missing:
        for label, n in missing:
            print("BAD  %-40s the change does not apply (found %d times)" % (label, n))
        print("unattended mutants: not run, %d planted defect(s) do not apply" % len(missing))
        return 1
    tmp = tempfile.mkdtemp(prefix="devproc-unattended-mutants-")
    bad = 0
    try:
        rc, first, tb = run_copy(tmp, 0, src)
        print("%s  %-40s exit %d%s" % ("ok " if rc == 0 and not tb else "BAD", "control: unchanged script", rc,
                                      " (a crash)" if tb else ""), flush=True)
        if rc != 0 or tb:
            print("unattended mutants: not run, the unchanged script fails its cases")
            return 1
        with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
            futs = []
            for i, (label, old, new) in enumerate(MUTANTS, 1):
                n = src.count(old)
                futs.append((label, n, pool.submit(run_copy, tmp, i, src.replace(old, new)) if n == 1 else None))
            for label, n, fut in futs:  # in list order
                if fut is None:
                    print("BAD  %-40s the change does not apply (found %d times)" % (label, n), flush=True)
                    bad += 1
                    continue
                rc, first, tb = fut.result()
                caught = rc == 1 and first != "" and not tb
                bad += not caught
                why = "a crash, not a catch" if tb else "no red case" if not first else first[:120]
                print("%s  %-40s exit %d, %s" % ("ok " if caught else "BAD", label, rc, why), flush=True)
    finally:
        shutil.rmtree(tmp)
    print("unattended mutants: %d/%d caught (%d at a time)" % (len(MUTANTS) - bad, len(MUTANTS), jobs))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--mutants"]:
        a = sys.argv[2:]
        if a and not (len(a) == 2 and a[0] == "-j" and a[1].isdigit() and int(a[1]) > 0):
            print(__doc__)
            sys.exit(2)
        sys.exit(mutants(int(a[1]) if a else min(8, os.cpu_count() or 1)))
    sys.exit(cases(os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else SCRIPT))
