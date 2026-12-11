#!/usr/bin/env python3
"""Tests for plugin/scripts/mistakes.py, the mistakes ledger reader (item 11).

usage: mistakes-test.py [path/to/mistakes.py]

Each case writes its own ledger in a temp folder and runs the script on it; the expected values
come from what the case wrote. A case is red when the script's exit, output or problems differ, or
when it prints a Traceback. Exit 0 = every case passed; 1 = a case failed.
"""
import atexit
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, "..", "plugin", "scripts", "mistakes.py")
TEMPLATE = os.path.join(HERE, "..", "plugin", "templates", "MISTAKES.md")
TMP = tempfile.mkdtemp(prefix="devproc-mistakes-test-")
atexit.register(shutil.rmtree, TMP, True)  # review round 1: removed also when a case raises
results = []

HEAD = """# Mistakes

## Rules
One line per lesson.
%s

## Ledger
Append only.

| id | date | task | rule | what happened | status |
|---|---|---|---|---|---|
%s
"""


def row(i, rule, what, status="[OPEN]"):
    return "| %s | 2026-12-01 | t | %s | %s | %s |" % (i, rule, what, status)


def ledger(name, rows, rules=("M-01", "M-02", "M-03")):
    d = os.path.join(TMP, name)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "MISTAKES.md")
    with open(p, "w", encoding="utf-8") as f:
        f.write(HEAD % ("\n".join("- %s: a rule - bites when." % r for r in rules), "\n".join(rows)))
    return p


def run(*args, cwd=None):
    r = subprocess.run([sys.executable, "-I", SCRIPT] + list(args), capture_output=True, text=True, cwd=cwd, timeout=60)
    return r.returncode, r.stdout, r.stderr


def case(name, ok, detail=""):
    results.append((name, ok, detail))


def check(name, got, want_exit, want_in=(), want_not=(), stream="out"):
    rc, out, err = got
    text = out if stream == "out" else err
    crash = "Traceback" in err or "Traceback" in out
    bad = [w for w in want_in if w not in text] + ["not wanted: " + w for w in want_not if w in text]
    ok = rc == want_exit and not bad and not crash
    detail = "" if ok else "exit %s (want %s)%s%s" % (rc, want_exit, "; Traceback" if crash else "",
                                                       "; " + "; ".join(bad) if bad else "")
    case(name, ok, detail)


def status_line(out, i):
    return next((l for l in out.splitlines() if l.startswith(i + " ")), "")


# 1 plain rows: current status, counts and steps, the open list
p = ledger("plain", [row("A-001", "M-01", "first."), row("A-002", "M-02", "second.", "[FIXED — verified] x"),
                     row("A-003", "M-02", "third.", "[NO-IMPACT / NOTED]")])
g = run(p)
check("plain: exit 0 and the counts", g, 0, ["M-01   1 row(s): no repeat", "M-02   2 row(s): first repeat",
                                             "3 row(s), 2 rule(s), 1 open: A-001"])
case("plain: each row's own status", "FIXED — verified" in status_line(g[1], "A-002")
     and "NO-IMPACT / NOTED" in status_line(g[1], "A-003") and "OPEN" in status_line(g[1], "A-001"))

# 2 a follow-up of the same rule: sets the status, no repeat
p = ledger("same", [row("A-001", "M-01", "first."), row("A-002", "M-01", "Verification of A-001: done.", "[FIXED — verified]")])
g = run(p)
check("same-rule follow-up: no repeat", g, 0, ["M-01   1 row(s): no repeat", "0 open"])
case("same-rule follow-up: sets the status, says by whom", "FIXED — verified" in status_line(g[1], "A-001")
     and "(by A-002)" in status_line(g[1], "A-001"))

# 3 a follow-up of another rule: sets the status and counts under its own rule
p = ledger("other", [row("A-001", "M-01", "first."), row("A-002", "M-02", "x."),
                     row("A-003", "M-02", "Correction of A-001's proof: wrong count.", "[FIXED — verified]")])
g = run(p)
check("other-rule follow-up: counted under its rule", g, 0, ["M-01   1 row(s)", "M-02   2 row(s): first repeat"])
case("other-rule follow-up: sets the status", "(by A-003)" in status_line(g[1], "A-001"))

# 4 the latest follow-up wins; "Status of" is a follow-up too
p = ledger("latest", [row("A-001", "M-01", "first."), row("A-002", "M-01", "Status of A-001: half.", "[FIXED — unverified]"),
                      row("A-003", "M-01", "Verification of A-001: all.", "[FIXED — verified]")])
g = run(p)
case("latest follow-up wins", "FIXED — verified" in status_line(g[1], "A-001") and "(by A-003)" in status_line(g[1], "A-001"),
     status_line(g[1], "A-001"))
check("Status of / Verification of: no repeat", g, 0, ["M-01   1 row(s): no repeat"])

# 5 pipes: an escaped one in the status cell, an unescaped one inside the "what happened" text
p = ledger("pipes", [row("A-001", "M-01", "ran `a | b` in a check.", "[FIXED — verified] counted by `x \\| y`"),
                     row("A-002", "M-01", "plain.", "[OPEN] see `p \\| q`")])
g = run(p)
check("pipes: no problem", g, 0, ["M-01   2 row(s)"], ["problem:"])
case("pipes: statuses read", "FIXED — verified" in status_line(g[1], "A-001") and "OPEN" in status_line(g[1], "A-002"))

# 6 problems: duplicate id, unknown follow-up target, rule not in Rules, too few cells, bad status, later target
probs = [
    ("duplicate id", [row("A-001", "M-01", "a."), row("A-001", "M-01", "b.")], "A-001 is used again"),
    ("unknown target", [row("A-001", "M-01", "Correction of A-009: x.")], "follows up A-009, which is not in the ledger"),
    ("rule not listed", [row("A-001", "M-07", "a.")], "rule M-07 is not in"),
    ("too few cells", ["| A-001 | 2026-12-01 | t | M-01 | a |"], "a ledger row with 5 cells"),
    ("bad status", [row("A-001", "M-01", "a.", "[DONE]")], "status is none of"),
    ("later target", [row("A-001", "M-01", "Correction of A-002: x."), row("A-002", "M-01", "b.")], "which comes later in the file"),
    ("no rule id", [row("A-001", "x", "a.")], "names no rule"),
]
for name, rows, want in probs:
    p = ledger("prob-" + name.replace(" ", "-"), rows)
    check("problem, default form: " + name, run(p), 1, ["problem: ", want])
    # review round 1: a problem can drop or misfile a row, so --rule exits 1 too (the answer still printed)
    check("problem, --rule form: exit 1: " + name, run(p, "--rule", "M-01"), 1, ["problem: ", want], stream="err")
    check("problem, --next-id form: exit 1: " + name, run(p, "--next-id"), 1, ["problem: ", want], stream="err")

# 6b review round 1: rows written without the usual spacing still count (a skipped row makes a count too low)
p = ledger("oddrows", [row("A-001", "M-03", "a."), "|A-002|2026-12-01|t|M-03|b.|[OPEN]|",
                       "  " + row("A-003", "M-03", "c."), "| X-1 | 2026-12-01 | t | M-03 | d. | [OPEN] |"])
check("odd rows: counted", run(p, "--rule", "M-03"), 1, ["M-03: 3 original row(s) (A-001, A-002, A-003)"])
check("odd rows: a row with no A-nnn id is named", run(p), 1, ["is no A-nnn id"])
check("odd rows: --next-id sees them all", run(p, "--next-id"), 1, ["A-004"])
# a row that names a follow-up phrase later in its text is an original row
p = ledger("midtext", [row("A-001", "M-01", "a."), row("A-002", "M-01", "Same slip again, as in the Correction of A-001 note.")])
check("a follow-up phrase mid-text: an original row", run(p, "--rule", "M-01"), 0, ["M-01: 2 original row(s) (A-001, A-002)"])
# 6c review round 2: a follow-up row is no open mistake of its own; chains; any case; header and separator
p = ledger("fuopen", [row("A-001", "M-01", "a."), row("A-002", "M-01", "Status of A-001: half done."),
                      row("A-003", "M-01", "Verification of A-001: all done.", "[FIXED — verified]")])
g = run(p)
check("follow-ups: not in the open list", g, 0, ["3 row(s), 1 rule(s), 0 open: none"])
case("follow-ups: shown as such", "(follow-up of A-001)" in status_line(g[1], "A-002"), status_line(g[1], "A-002"))
p = ledger("chain", [row("A-001", "M-01", "a."), row("A-002", "M-01", "Correction of A-001: the fix."),
                     row("A-003", "M-01", "Verification of A-002: proven.", "[FIXED — verified]")])
g = run(p)
case("chain: the first row gets the last status", "FIXED — verified" in status_line(g[1], "A-001")
     and "(by A-003)" in status_line(g[1], "A-001"), status_line(g[1], "A-001"))
check("chain: no repeat, nothing open", g, 0, ["M-01   1 row(s): no repeat", "0 open: none"])
# review round 3: a cycle ends (a hang would block every /devproc:mistake); a chain stops at a rule change
p = ledger("cycle", [row("A-001", "M-01", "Correction of A-002: x."), row("A-002", "M-01", "Correction of A-001: y.")])
try:
    g = subprocess.run([sys.executable, "-I", SCRIPT, p], capture_output=True, text=True, timeout=10)
    g = (g.returncode, g.stdout, g.stderr)
except subprocess.TimeoutExpired:
    g = (None, "", "timed out")
check("a cycle of follow-ups ends and is named", g, 1, ["A-001 follows up A-002, which comes later in the file"])
p = ledger("rulechain", [row("A-001", "M-01", "a.", "[FIXED — verified]"), row("A-002", "M-02", "Correction of A-001: new slip.", "[FIXED — verified]"),
                         row("A-003", "M-02", "Status of A-002: open again.")])
g = run(p)
case("a chain stops at a rule change", "FIXED — verified" in status_line(g[1], "A-001")
     and "OPEN" in status_line(g[1], "A-002"), status_line(g[1], "A-001") + " / " + status_line(g[1], "A-002"))
p = ledger("lower",[row("A-001", "M-01", "a."), row("A-002", "M-01", "verification of A-001: done.", "[FIXED — verified]")])
check("a follow-up phrase in lower case: no repeat", run(p, "--rule", "M-01"), 0, ["M-01: 1 original row(s) (A-001)"])
p = ledger("headerrow", [row("A-001", "M-01", "a."), "| ID | 2026-12-01 | t | M-01 | b. | [OPEN] |",
                         "| - | - | - | - | - | - |"])
check("a header-like line after the separator is a row", run(p), 1, ["'ID' is no A-nnn id", "'-' is no A-nnn id"])
d = os.path.join(TMP, "nohead")
os.makedirs(d)
p = os.path.join(d, "MISTAKES.md")
with open(p, "w", encoding="utf-8") as f:
    f.write("# Mistakes\n\n## Rules\n- M-01: a.\n\n## Ledger\n\n%s\n%s\n" % (row("A-001", "M-01", "a."), row("A-002", "M-01", "b.")))
check("a table with no header: named", run(p), 1, ["first line is no header", "second line is no separator"])

# a rule asked for that is not in "## Rules" (M-6 for M-06): a problem, not "no row yet"
p = ledger("norule", [row("A-001", "M-01", "a.")])
check("--rule for a rule not in Rules: exit 1", run(p, "--rule", "M-6"), 1, ["M-6 is not in"], stream="err")

# 7 --rule: counts, ids and the ladder step at 0, 1, 2, 3 and 4 rows
rows = [row("A-%03d" % k, "M-03", "x%d." % k) for k in range(1, 5)]
for n, want in ((0, "no row yet"), (1, "no repeat"), (2, "first repeat: automate it"),
                (3, "repeat 2: the owner acknowledges"), (4, "repeat 3: the owner acknowledges")):
    p = ledger("rule%d" % n, rows[:n])
    check("--rule with %d row(s)" % n, run(p, "--rule", "M-03"), 0,
          ["M-03: %d original row(s)" % n, want] + (["A-%03d" % n] if n else []))

# 8 --next-id: the highest id + 1 (ids out of order, a gap); an empty ledger gives A-001
p = ledger("next", [row("A-001", "M-01", "a."), row("A-005", "M-01", "b."), row("A-004", "M-01", "c.")])
check("--next-id after A-005 (out of order)", run(p, "--next-id"), 0, ["A-006"])
p = ledger("empty", [])
check("--next-id on an empty ledger", run(p, "--next-id"), 0, ["A-001"])
check("empty ledger: exit 0", run(p), 0, ["0 row(s), 0 rule(s), 0 open: none"])

# 9 the plugin's template reads clean
check("template: exit 0, no rows", run(TEMPLATE), 0, ["0 row(s)"], ["problem:"])
check("template: --next-id A-001", run(TEMPLATE, "--next-id"), 0, ["A-001"])

# 10 the default path: .claude/devproc/MISTAKES.md under the current folder
d = os.path.join(TMP, "proj")
os.makedirs(os.path.join(d, ".claude", "devproc"))
shutil.copy(ledger("forproj", [row("A-001", "M-02", "a.")]), os.path.join(d, ".claude", "devproc", "MISTAKES.md"))
check("default path under the current folder", run(cwd=d), 0, ["M-02   1 row(s)"])

# 11 exit 2: no file, no ledger section, usage errors
check("no file: exit 2", run(os.path.join(TMP, "nope.md")), 2, ["cannot read"], stream="err")
p = os.path.join(TMP, "noledger.md")
with open(p, "w") as f:
    f.write("# Mistakes\n\n## Rules\n- M-01: a.\n")
check("no ledger section: exit 2", run(p), 2, ["no \"## Ledger\" section"], stream="err")
p = ledger("usage", [row("A-001", "M-01", "a.")])  # review round 1: a good ledger, so only the usage check gives exit 2
check("bad rule id: exit 2", run(p, "--rule", "X-1"), 2, ["is no M-nn rule id"], stream="err")
check("unknown option: exit 2", run(p, "--what"), 2, ["usage:"], stream="err")
check("two files: exit 2", run(p, p), 2, ["usage:"], stream="err")

# 12 reads only: the ledger's bytes and the folder's names are the same after every form
p = ledger("readonly", [row("A-001", "M-01", "a.")])
before = (hashlib.sha256(open(p, "rb").read()).hexdigest(), sorted(os.listdir(os.path.dirname(p))))
run(p), run(p, "--rule", "M-01"), run(p, "--next-id")
after = (hashlib.sha256(open(p, "rb").read()).hexdigest(), sorted(os.listdir(os.path.dirname(p))))
case("reads only: file and folder unchanged", before == after)

bad =[r for r in results if not r[1]]
for name, ok, detail in results:
    print("%s %s%s" % ("ok  " if ok else "BAD ", name, "" if ok else ": " + detail))
print("mistakes-test: %d/%d passed" % (len(results) - len(bad), len(results)))
sys.exit(1 if bad else 0)
