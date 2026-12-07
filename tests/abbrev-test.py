#!/usr/bin/env python3
"""Item 28 (D-01): the guard denies git's short form of a long option it reads (`--mess` for `--message`).
This test checks the other side against the git on this machine: no exact long option that git lists for a
subcommand the guard reads (`git <sub> -h` and `--help-all`, with their --no- forms) is taken for a short form.
Limit: it checks the options of this machine's git; an option only another git version has is not checked.
usage: python3 -I tests/abbrev-test.py [plugin/scripts/guard.py]   exit 0 = passed, 1 = a check failed"""
import importlib.util
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True  # no __pycache__ next to the guard
GUARD = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else
                        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin", "scripts", "guard.py"))
spec = importlib.util.spec_from_file_location("devproc_guard", GUARD)
gd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gd)

SUBS = {"commit": [["commit"]], "tag": [["tag"]], "merge": [["merge"]], "notes": [["notes"], ["notes", "add"]],
        "commit-tree": [["commit-tree"]], "push": [["push"]]}
bad, counts = 0, {}
for kind, calls in SUBS.items():
    names = set()
    for words, flag in [(w, f) for w in calls for f in ("-h", "--help-all")]:  # --help-all adds hidden options
        r = subprocess.run(["git"] + words + [flag], capture_output=True, text=True)
        for m in re.finditer(r"(?<![\w-])--(\[no-\])?([a-z][a-z0-9-]*)", r.stdout + r.stderr):
            names.add("--" + m.group(2))
            if m.group(1):
                names.add("--no-" + m.group(2))
    counts[kind] = len(names)
    if not names:
        bad += 1
        print("BAD  git %s -h listed no long options: the check cannot run" % " ".join(calls[0]))
    for n in sorted(names):
        hit = gd.abbreviated_option(kind, [n])
        if hit:
            bad += 1
            print("BAD  git %s: the exact option %s is taken for a short form of %s" % (kind, n, ", ".join(hit[1])))
# the other side, so this test cannot pass on a helper that finds nothing
for kind, word, want in (("commit", "--mess", "--message"), ("push", "--tag", "--tags"),
                         ("tag", "--clean", "--cleanup")):
    hit = gd.abbreviated_option(kind, [word])
    if not hit or want not in hit[1]:
        bad += 1
        print("BAD  git %s %s: not taken for a short form of %s (got %r)" % (kind, word, want, hit))
print("abbrev-test: %s exact options checked (%s), %d failure(s)"
      % (sum(counts.values()), ", ".join("%s %d" % kv for kv in counts.items()), bad))
sys.exit(1 if bad else 0)
