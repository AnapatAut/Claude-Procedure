#!/usr/bin/env python3
"""devproc mistakes ledger: each mistake's current status and each rule's ladder step (item 11).

    python3 -I mistakes.py [FILE]               every row's current status, each rule's count and step
    python3 -I mistakes.py [FILE] --rule M-nn   one rule's original rows and the ladder step due
    python3 -I mistakes.py [FILE] --next-id     the next free A-nnn id

FILE defaults to .claude/devproc/MISTAKES.md under the current folder. The ledger is append-only, so
a later row updates an earlier one: a row whose "what happened" starts with "Correction of A-nnn",
"Status of A-nnn" or "Verification of A-nnn" is a follow-up. The latest follow-up sets A-nnn's
current status; it counts toward its own rule's ladder only when its rule differs from A-nnn's (it
is then a new mistake of its own). The follow-up phrase is read in any case. A follow-up of a
follow-up sets the status up the chain too. A same-rule follow-up is shown as such and is never in
the open list. Every other row is an original row of its rule; a row that only mentions
"Correction of A-nnn" later in its text is an original row too.
Ladder (rule 30-work.md, skill /devproc:mistake): 1 row = no repeat; 2 rows = first repeat, automate
it or add a checklist line; 3 or more = the owner acknowledges each new row before the step closes.
The ledger table's first two lines are its header and separator; every later line of it is a row. A new occurrence of a mistake
is always a row of its own, never written as a follow-up.
Exit 0 = read; 1 = the ledger has a problem it names (a row it cannot read, a duplicate id, a
follow-up of an unknown or later row, a rule missing from "## Rules", for --rule the asked rule
too): the answer is still printed (problems go to stderr with --rule and --next-id), but a count or
id printed beside a problem is not to be trusted; 2 = usage error, the file cannot be read, or it has
no ledger table. Reads only; writes nothing.
"""
import os
import re
import sys

STATUSES = ("FIXED — verified", "FIXED — unverified", "OPEN", "NO-IMPACT / NOTED")
STATUS = re.compile(r"^\s*\[(%s)\]" % "|".join(re.escape(s) for s in STATUSES))
FOLLOW = re.compile(r"^\s*(Correction|Status|Verification) of (A-\d+)\b", re.I)  # review round 2: any case
ROW_ID = re.compile(r"^A-(\d+)$")
RULE_LINE = re.compile(r"^- (M-\d+):")
RULE_ID = re.compile(r"^M-\d+$")
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
HEADER = re.compile(r"^\|\s*id\s*\|", re.I)
SEPARATOR = re.compile(r"^\|[\s:|-]*-[\s:|-]*$")
USAGE = "usage: python3 -I mistakes.py [FILE] [--rule M-nn | --next-id]"


def parse(text):
    """(rules, rows, problems): rule ids from "## Rules"; rows in file order as dicts; problems as text."""
    rules, rows, problems = set(), [], []
    section, tline = None, 0
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if section == "Rules":
            m = RULE_LINE.match(line)
            if m:
                rules.add(m.group(1))
        elif section == "Ledger" and line.lstrip().startswith("|"):
            body = line.strip()
            tline += 1
            # review round 2: the header and separator are the table's first two lines, nowhere else
            if tline == 1:
                if not HEADER.match(body):
                    problems.append("line %d: the ledger table's first line is no header (| id | ... |)" % n)
                continue
            if tline == 2:
                if not SEPARATOR.match(body):
                    problems.append("line %d: the ledger table's second line is no separator (|---|...|)" % n)
                continue
            # review round 1: every other table line is a row (`|A-003|`, a leading space): one skipped
            # silently would make a rule's count too low and --next-id hand out a used id
            body = body[1:-1] if body.endswith("|") and not body.endswith("\\|") else body[1:]
            cells = [c.strip() for c in UNESCAPED_PIPE.split(body)]  # "\|" is a pipe inside a cell
            if len(cells) < 6:
                problems.append("line %d: a ledger row with %d cells (6 wanted)" % (n, len(cells)))
                continue
            # "what happened" may hold a "|" of its own (code in backticks): first four cells, then the last
            row = {"line": n, "id": cells[0], "date": cells[1], "task": cells[2], "rule": cells[3],
                   "what": "|".join(cells[4:-1]), "status_cell": cells[-1]}
            m = STATUS.match(row["status_cell"])
            row["status"] = m.group(1) if m else None
            if not ROW_ID.match(row["id"]):
                problems.append("line %d: %r is no A-nnn id" % (n, row["id"]))
                continue
            if row["status"] is None:
                problems.append("line %d: %s's status is none of %s" % (n, row["id"], ", ".join(STATUSES)))
            f = FOLLOW.match(row["what"])
            row["follows"] = f.group(2) if f else None
            rows.append(row)
    return rules, rows, problems


def assess(rules, rows, problems):
    """Current status per id, original rows per rule; adds the problems it finds to `problems`."""
    by_id = {}
    for r in rows:
        if r["id"] in by_id:
            problems.append("line %d: %s is used again (first at line %d)" % (r["line"], r["id"], by_id[r["id"]]["line"]))
            continue
        by_id[r["id"]] = r
    current = {i: (r["status"], None) for i, r in by_id.items()}
    originals, same = {}, {}  # same: a same-rule follow-up's id -> the id it follows (no mistake of its own)
    for r in rows:
        if by_id.get(r["id"]) is not r:
            continue  # a duplicate, already named
        if not RULE_ID.match(r["rule"]):
            problems.append("line %d: %s names no rule (%r)" % (r["line"], r["id"], r["rule"]))
        elif r["rule"] not in rules:
            problems.append("line %d: %s's rule %s is not in \"## Rules\"" % (r["line"], r["id"], r["rule"]))
        target = by_id.get(r["follows"]) if r["follows"] else None
        if r["follows"] and target is None:
            problems.append("line %d: %s follows up %s, which is not in the ledger" % (r["line"], r["id"], r["follows"]))
        if target is not None and target["line"] < r["line"]:
            # file order: the latest follow-up wins; review round 2: up the chain too (A-003 verifies A-002,
            # which corrects A-001: A-001's status is A-003's); each step goes to an earlier line, so it ends
            # (review round 3: a cycle, A-001 and A-002 following each other, stops there); the chain goes up
            # only through same-rule links: a different-rule follow-up is a new mistake, and reopening it does
            # not reopen the row it corrected
            t = target
            while t is not None:
                current[t["id"]] = (r["status"], r["id"])
                up = by_id.get(t["follows"]) if t["follows"] else None
                t = up if up is not None and up["line"] < t["line"] and up["rule"] == t["rule"] else None
            if r["rule"] == target["rule"]:
                same[r["id"]] = target["id"]
                continue  # the same mistake's follow-up, no repeat
        elif target is not None:
            problems.append("line %d: %s follows up %s, which comes later in the file" % (r["line"], r["id"], target["id"]))
        originals.setdefault(r["rule"], []).append(r["id"])
    return by_id, current, originals, same


def step(n):
    if n <= 1:
        return "no repeat"
    if n == 2:
        return "first repeat: automate it (script, test, check) or add a checklist line to rule 30-work.md"
    return "repeat %d: the owner acknowledges each new row before the step closes" % (n - 1)


def rule_key(rule):
    m = re.match(r"M-(\d+)$", rule)
    return (0, int(m.group(1))) if m else (1, rule)


def main(argv):
    path, mode, rule = None, "all", None
    a = list(argv)
    while a:
        x = a.pop(0)
        if x == "--rule" and a:
            mode, rule = "rule", a.pop(0)
        elif x == "--next-id":
            mode = "next"
        elif x.startswith("-") or path is not None:
            print(USAGE, file=sys.stderr)
            return 2
        else:
            path = x
    if rule is not None and not RULE_ID.match(rule):
        print("mistakes: %r is no M-nn rule id\n%s" % (rule, USAGE), file=sys.stderr)
        return 2
    path = path or os.path.join(".claude", "devproc", "MISTAKES.md")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        print("mistakes: cannot read %s: %s" % (path, e), file=sys.stderr)
        return 2
    if not re.search(r"(?m)^## Ledger\s*$", text):
        print("mistakes: %s has no \"## Ledger\" section" % path, file=sys.stderr)
        return 2
    rules, rows, problems = parse(text)
    by_id, current, originals, same = assess(rules, rows, problems)

    if mode == "next":
        nums = [int(ROW_ID.match(i).group(1)) for i in by_id]
        print("A-%03d" % (max(nums) + 1 if nums else 1))
    elif mode == "rule":
        if rule not in rules:  # review round 1: "M-6" for M-06 read as "no row yet"
            problems.append("%s is not in \"## Rules\"" % rule)
        ids = originals.get(rule, [])
        print("%s: %d original row(s)%s; %s" % (rule, len(ids), " (%s)" % ", ".join(ids) if ids else "",
                                               step(len(ids)) if ids else "no row yet"))
    else:
        for i, r in by_id.items():
            status, by = current[i]
            note = "(follow-up of %s)" % same[i] if i in same else "(by %s)" % by if by else ""
            print("%-6s %-5s %-20s %s" % (i, r["rule"], status or "?", note))
        print()
        for rl in sorted(originals, key=rule_key):
            print("%-5s %2d row(s): %s" % (rl, len(originals[rl]), step(len(originals[rl]))))
        # review round 2: a same-rule follow-up is no mistake of its own: its row's status is the
        # mistake's, already shown on the row it follows
        opened = [i for i in by_id if i not in same and current[i][0] == "OPEN"]
        print("\n%d row(s), %d rule(s), %d open: %s" % (len(by_id), len(originals), len(opened), ", ".join(opened) or "none"))
    for p in problems:
        print("problem: " + p, file=sys.stderr if mode != "all" else sys.stdout)
    # review round 1: a problem can drop or misfile a row, so a count or id printed with one is not to be
    # trusted: every form exits 1
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
