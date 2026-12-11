#!/usr/bin/env python3
"""Planted defects for plugin/scripts/mistakes.py (item 11; a check that cannot fail proves nothing).

usage: mistakes-mutants.py

Each mutant is one exact text change to a copy of mistakes.py; tests/mistakes-test.py must fail
(exit 1) on every one, with a first red case that is no crash. A control run of the unchanged script
comes first; a mutant whose text does not occur exactly once counts as not caught (stale). Copies
live in a temp folder; the source is never changed. Exit 0 = all caught; 1 = one survived or is stale.
"""
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "plugin", "scripts", "mistakes.py")
TEST = os.path.join(HERE, "mistakes-test.py")
JOBS = min(8, os.cpu_count() or 1)

MUTANTS = [
    ("Verification of is no follow-up", "(Correction|Status|Verification) of", "(Correction|Status) of"),
    ("a same-rule follow-up counts as a repeat", '            if r["rule"] == target["rule"]:\n                same[r["id"]]',
     "            if False:\n                same[r[\"id\"]]"),
    ("the first follow-up wins", '                current[t["id"]] = (r["status"], r["id"])',
     '                current[t["id"]] = current[t["id"]] if current[t["id"]][1] else (r["status"], r["id"])'),
    ("an escaped pipe splits a cell", "cells = [c.strip() for c in UNESCAPED_PIPE.split(body)]",
     'cells = [c.strip() for c in body.split("|")]'),
    ("a pipe in the text shifts the cells", '"what": "|".join(cells[4:-1]), "status_cell": cells[-1]',
     '"what": cells[4], "status_cell": cells[5]'),
    ("a duplicate id is not named",
     'problems.append("line %d: %s is used again (first at line %d)" % (r["line"], r["id"], by_id[r["id"]]["line"]))', "pass"),
    ("an unknown follow-up target is not named", '        if r["follows"] and target is None:\n', "        if False:\n"),
    ("a rule missing from Rules is not named", '        elif r["rule"] not in rules:\n', "        elif False:\n"),
    ("a row without a rule id is not named", '        if not RULE_ID.match(r["rule"]):\n', "        if False:\n"),
    ("a five-cell row is taken", "if len(cells) < 6:", "if len(cells) < 5:"),
    ("any bracketed status is taken",
     'STATUS = re.compile(r"^\\s*\\[(%s)\\]" % "|".join(re.escape(s) for s in STATUSES))', 'STATUS = re.compile(r"^\\s*\\[(.+?)\\]")'),
    ("a follow-up of a later row is taken", '        if target is not None and target["line"] < r["line"]:', "        if target is not None:"),
    ("first repeat at three rows", "    if n == 2:", "    if n == 3:"),
    ("the repeat number is the row count",
     'return "repeat %d: the owner acknowledges each new row before the step closes" % (n - 1)',
     'return "repeat %d: the owner acknowledges each new row before the step closes" % n'),
    ("next id = row count + 1", 'print("A-%03d" % (max(nums) + 1 if nums else 1))', 'print("A-%03d" % (len(nums) + 1))'),
    ("problems exit 0", "    return 1 if problems else 0", "    return 0"),
    # review round 1: --rule and --next-id exit 1 too, since a problem can drop or misfile a row
    ("--rule exits 0 on a ledger problem", "    return 1 if problems else 0", '    return 1 if problems and mode == "all" else 0'),
    ("a different-rule follow-up is not counted", '            if r["rule"] == target["rule"]:\n                same[r["id"]]',
     "            if True:\n                same[r[\"id\"]]"),
    # (dropping FOLLOW's "^" alone changes nothing, since re.match anchors at the start: the slip is a pattern
    # that lets the phrase sit anywhere in the text)
    ("the follow-up phrase matches mid-text", 'FOLLOW = re.compile(r"^\\s*(', 'FOLLOW = re.compile(r".*?('),
    ("rows without the usual spacing are skipped", 'line.lstrip().startswith("|")', 'line.startswith("| A-")'),
    ("--rule takes a rule not in Rules", "        if rule not in rules:  # review round 1", "        if False:  # review round 1"),
    ("the separator is read as a row", "            if tline == 2:", "            if tline == 0:"),
    ("no ledger section reads as empty", '    if not re.search(r"(?m)^## Ledger\\s*$", text):\n', "    if False:\n"),
    ("the default path is MISTAKES.md", 'os.path.join(".claude", "devproc", "MISTAKES.md")', '"MISTAKES.md"'),
    ("a bad rule id is taken", "    if rule is not None and not RULE_ID.match(rule):\n", "    if False:\n"),
    ("open list from the row's own status", 'opened = [i for i in by_id if i not in same and current[i][0] == "OPEN"]',
     'opened = [i for i in by_id if i not in same and by_id[i]["status"] == "OPEN"]'),
    # review round 2
    ("follow-up rows in the open list", 'opened = [i for i in by_id if i not in same and current[i][0] == "OPEN"]',
     'opened = [i for i in by_id if current[i][0] == "OPEN"]'),
    ("a chain of follow-ups not followed",
     '                t = up if up is not None and up["line"] < t["line"] and up["rule"] == t["rule"] else None',
     "                t = None"),
    # review round 3: the cycle guard (a hang; the test's 10 s timeout turns it red) and the rule stop
    ("a cycle of follow-ups loops", ' and up["line"] < t["line"] and up["rule"]', ' and up["rule"]'),
    ("a chain goes through a rule change", ' < t["line"] and up["rule"] == t["rule"] else None', ' < t["line"] else None'),
    ("the follow-up phrase in one case only", ", re.I)  # review round 2: any case", ")  # review round 2: any case"),
    ("a header-like line skipped anywhere", "            if tline == 1:", "            if tline == 1 or HEADER.match(body):"),
    ("a missing header not named", "                if not HEADER.match(body):\n                    problems.append",
     "                if False:\n                    problems.append"),
    ("a second file is taken", 'elif x.startswith("-") or path is not None:', 'elif x.startswith("-"):'),
]


def main():
    src = open(SRC).read()
    stale = [(name, src.count(a)) for name, a, _ in MUTANTS if src.count(a) != 1]
    for name, n in stale:  # before anything runs (M-20): a defect that does not apply proves nothing
        print("STALE %-45s its text occurs %d times" % (name, n))
    if stale:
        print("mistakes mutants: %d stale; fix them first" % len(stale))
        return 1
    tmp = tempfile.mkdtemp(prefix="devproc-mistakes-mutants-")
    survived = 0
    try:
        base = subprocess.run([sys.executable, "-I", TEST, SRC], capture_output=True, text=True, timeout=600)
        if base.returncode != 0:
            print("the unmutated test FAILED: %s" % base.stdout.strip().splitlines()[-1:])
            return 1

        def one(i, a, b):
            d = os.path.join(tmp, "m%02d" % i)
            os.makedirs(d)
            p = os.path.join(d, "mistakes.py")
            with open(p, "w") as f:
                f.write(src.replace(a, b))
            return subprocess.run([sys.executable, "-I", TEST, p], capture_output=True, text=True, timeout=600)

        with concurrent.futures.ThreadPoolExecutor(JOBS) as pool:
            futs = [(name, pool.submit(one, i, a, b)) for i, (name, a, b) in enumerate(MUTANTS)]
            for name, fut in futs:
                r = fut.result()
                last = (r.stdout.strip().splitlines() or ["no output"])[-1]
                first = next((ln for ln in r.stdout.splitlines() if ln.startswith("BAD")), "")
                crash = "Traceback" in first or "Traceback" in r.stderr
                if r.returncode == 1 and first and not crash:
                    print("ok   %-45s test exit 1 (%s)" % (name, first[:90]))
                else:
                    survived += 1
                    print("BAD  %-45s test exit %d (%s)" % (name, r.returncode, "a crash, not a catch" if crash
                                                           else last if first else "no red case"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("mistakes mutants: %d/%d caught" % (len(MUTANTS) - survived, len(MUTANTS)))
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
