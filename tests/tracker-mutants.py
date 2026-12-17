#!/usr/bin/env python3
"""Planted defects for plugin/scripts/tracker.py (P9: a check that cannot fail proves nothing).

usage: tracker-mutants.py

Each mutant is one exact text change to a copy of tracker.py; tests/tracker-test.py must fail
(exit 1) on every one. Exit 0 = all caught; exit 1 = a mutant survived or no longer applies.
Copies live in a temp dir; the source is never changed. A control run of the unchanged tracker.py
comes first. Item 45: the mutants run at most 8 at a time; one counts as caught only with exit 1
and a first red case that is no crash (no Traceback in it, none from the test itself).
"""
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "plugin", "scripts", "tracker.py")
TEST = os.path.join(HERE, "tracker-test.py")
JOBS = min(8, os.cpu_count() or 1)

MUTANTS = [
    ("id pattern: search, not fullmatch", 'not t["_id"].fullmatch(i)]', 'not t["_id"].search(i)]'),
    ("option-like ids allowed", 'i.startswith("-") or "{" in i', 'False or "{" in i'),
    ("ids not split on commas", r're.split(r"[,\s]+", bare(', r're.split(r"\s+", bare('),
    # item 32: an id written in the tracker's refFormat ("item 9") is its bare id
    ("refFormat ids not made bare", '    return re.sub(r"(?<![^\\s,])"', '    return text or re.sub(r"(?<![^\\s,])"'),
    ("a refFormat space matches one space only", 'r"\\s+".join(re.escape(w)', '" ".join(re.escape(w)'),
    ("refFormat suffix not matched", '+ lit(post) + r"(?=$|[\\s,])"', '+ r"(?=$|[\\s,])"'),
    ("prefix matched inside a word", 'r"(?<![^\\s,])" + lit(pre)', 'lit(pre)'),
    ("id part may span spaces", 'r"([^\\s,]+?)"', 'r"(.+?)"'),
    ("no end anchor after the suffix", 'r"(?=$|[\\s,])", r"\\1"', '"", r"\\1"'),
    ("Ticket id in refFormat twice accepted", '    if [i for i in ids if bare(t, i) != i]:\n', '    if False:\n'),
    ("duplicates kept", "return list(dict.fromkeys(ids))", "return ids"),
    ("unknown keys allowed", "    if unknown:\n        raise Bad", "    if False:\n        raise Bad"),
    # item 45: planted so the copy runs on with an unknown kind (read as github-project), not crash on DEFAULTS
    ("any kind allowed", '    if kind not in KINDS:\n        raise Bad("tracker.kind must be one of %s" % ", ".join(KINDS))\n',
     '    if kind not in KINDS:\n        kind = "github-project"\n'),
    ("bad regex not reported", '        out["_id"] = re.compile(out["idPattern"])', '        out["_id"] = re.compile("^[0-9]+$")'),
    ("refFormat not checked", 'if placeholders(out["refFormat"]) != ["id"]:', 'if False:'),
    ("commitSubject not checked", 'if placeholders(out["commitSubject"]) != ["ref"]:', 'if False:'),
    ("shell string command allowed", "if not isinstance(c, list) or not c or", "if not c or"),
    ("command placeholders not required", "        if need - found:\n", "        if False:\n"),
    ("program may be a placeholder", "        if placeholders(c[0]):\n", "        if False:\n"),
    ("unset kind counted as set", 't.get("kind", "") == ""', 'False'),
    ("post without the privacy scan", "            if s.returncode == 1:\n", "            if False:\n"),
    ("post on a scan that could not run", "                if s.returncode != 0:\n                    say(\"not posted: the privacy scan could NOT run",
     "                if False:\n                    say(\"not posted: the privacy scan could NOT run"),
    ("command exit ignored", "    if r.returncode:\n        say(\"%s exit %d\"", "    if False:\n        say(\"%s exit %d\""),
    ("Ticket parts not checked", "        if not (part.startswith(pre) and part.endswith(post)", "        if False and (part.startswith(pre)"),
    ("Ticket ids not checked", "    ids_of(t, ids)\n    return ids", "    return ids"),
    ("missing Ticket line passes", '        raise ValueError("%s has no \\"- Ticket:\\" line" % path)',
     "        return []"),
    ("subjects not checked", "    if missing:\n", "    if False:\n"),
    ("subject check looks at one ref only", "if not any(p.search(subj) for p in pats):", "if not pats[-1].search(subj):"),
    ("read: two ids run", "            if len(ids) != 1:\n                raise Bad(\"read takes one id\")", "            if False:\n                raise Bad(\"read takes one id\")"),
    # item 45: planted so kind none links items as github-project would, not crash on a missing refFormat
    ("kind none links items", '            raise NotSet("tracker kind is none: tasks link no items")',
     '            t = validate({"kind": "github-project"})'),
    ("ref matched inside a longer id", 're.compile(r"(?<![0-9A-Za-z_-])" + re.escape(t["refFormat"].replace("{id}", i)) + r"(?![0-9A-Za-z_-])")',
     're.compile(re.escape(t["refFormat"].replace("{id}", i)))'),
    ("merged-in commits counted", '"--first-parent", "--no-merges"', '"--no-merges"'),
    ("BASE not checked as an ancestor", '    if git("merge-base", "--is-ancestor", sha_base, "HEAD").returncode:\n',
     '    if False:\n'),
    ("BASE not resolved first", '    if r.returncode or base.startswith("-"):\n        raise Bad("BASE %r is not a commit" % base)',
     '    if False:\n        raise Bad("BASE %r is not a commit" % base)'),
    ("empty range reads as a pass", "    if not n:\n", "    if False:\n"),
    ("comma allowed in refFormat", '    if "," in out["refFormat"]:\n', '    if False:\n'),
    ("kind none takes any key", '        if set(t) - {"kind"}:\n', '        if False:\n'),
    ("braces allowed in ids", ' or "{" in i or "}" in i or ', ' or '),
    ("empty Ticket line counts as none", '    if not val or "{{" in val:\n', '    if False:\n'),
    ("post sends the original, not the scanned copy", 'return run(fill(t[command], id=ids[0], file=copy))',
     'return run(fill(t[command], id=ids[0], file=f))'),
    # item 35: --sha256
    ("post ignores --sha256", "                    if got != want:\n", "                    if False:\n"),
    ("post --sha256 not checked for hex", '                if not re.fullmatch(r"[0-9a-f]{64}", args[3]):\n',
     "                if False:\n"),
    ("post --sha256 not read", '            if len(args) == 4 and args[2] == "--sha256":', "            if False:"),
    # item 42 (D-01): --done runs doneCommand
    ("post --done not read", '            done = bool(args) and args[-1] == "--done"\n', "            done = False\n"),
    ("post --done runs postCommand", '            command = "doneCommand" if done else "postCommand"\n',
     '            command = "postCommand"\n'),
    ("doneCommand not validated", ', ("doneCommand", {"id", "file"})):', "):"),
    ("doneCommand an unknown key", '"postCommand", "doneCommand"}', '"postCommand"}'),
]


def main():
    src = open(SRC).read()
    tmp = tempfile.mkdtemp(prefix="devproc-tracker-mutants-")
    survived = 0
    try:
        base = subprocess.run([sys.executable, "-I", TEST, SRC], capture_output=True, text=True, timeout=600)
        if base.returncode != 0:
            print("the unmutated test FAILED: %s" % base.stdout.strip().splitlines()[-1:])
            return 1
        def one(i, a, b):
            d = os.path.join(tmp, "m%02d" % i)
            os.makedirs(d)
            p = os.path.join(d, "tracker.py")
            with open(p, "w") as f:
                f.write(src.replace(a, b))
            return subprocess.run([sys.executable, "-I", TEST, p], capture_output=True, text=True, timeout=600)

        with concurrent.futures.ThreadPoolExecutor(JOBS) as pool:  # item 45: in parallel, reported in list order
            futs = [(name, src.count(a), pool.submit(one, i, a, b) if src.count(a) == 1 else None)
                    for i, (name, a, b) in enumerate(MUTANTS)]
            for name, n, fut in futs:
                if fut is None:
                    print("STALE %-40s its text occurs %d times" % (name, n))
                    survived += 1
                    continue
                r = fut.result()
                last = (r.stdout.strip().splitlines() or ["no output"])[-1]
                first = next((ln for ln in r.stdout.splitlines() if ln.startswith("BAD")), "")
                # item 45: caught only with a red case that is no crash, and no crash of the test itself (M-02)
                crash = "Traceback" in first or "Traceback" in r.stderr
                if r.returncode == 1 and first and not crash:
                    print("ok   %-40s test exit 1 (%s)" % (name, last))
                else:
                    survived += 1
                    print("BAD  %-40s test exit %d (%s)" % (name, r.returncode, "a crash, not a catch" if crash
                                                           else last if first else "no red case"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("tracker mutants: %d/%d caught" % (len(MUTANTS) - survived, len(MUTANTS)))
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
