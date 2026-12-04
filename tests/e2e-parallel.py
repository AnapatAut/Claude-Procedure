#!/usr/bin/env python3
"""Run tests/installer-e2e.sh as independent units in parallel (same checks, real Claude Code CLI).

    tests/e2e-parallel.py [-j N] [--unit-of CHECK] [--holds CHECK] [--units]

The e2e's sections ("echo "== ..."") are grouped into units: a unit starts at a section that
uses no variable and no file under $T that an earlier section set (helper logs that every user
rewrites aside). Each unit runs as its own script: the e2e's preamble (its own temp dir, Claude
Code config and source copy), the unit's sections, then the e2e's last section ("nothing of
devproc left in the registry"), so each unit also proves it leaves the registry clean.
-j N        units at a time (default: the number of CPUs)
--unit-of C run only the units that hold check C (its text up to its first $); used by
            tests/installer-mutants.py. Exit 2 if no unit holds it.
--holds C   exit 0 if a unit holds check C, else 1 (runs nothing).
--units     list the units (first line, title of their first section) and exit.
E2E_FAIL_FAST is passed on. The serial run (tests/installer-e2e.sh) stays the release check.
Exit 0 = every unit passed; 1 = a check failed or a unit stopped; 2 = usage or split error.
"""
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
E2E = os.path.join(SRC, "tests", "installer-e2e.sh")
TARGETS = "# ---- targets"
# set once in the preamble, or rewritten by every helper that reads them
GLOBAL = {"T", "SRC", "REAL_SRC", "CLAUDE_CONFIG_DIR", "PATH", "HOME", "OLD_SRC", "E2E_FAIL_FAST",
          "fails", "real", "T/fakebin", "T/src", "T/cfg", "T/refuse.log", "T/status.log"}
TAIL_LINES = 2  # `echo "installer-e2e: $fails failure(s)"` and `[ "$fails" -eq 0 ]`


def split(text):
    """(preamble, [(title, lines)] units, last section lines, tail lines)."""
    L = text.split("\n")
    if L and L[-1] == "":
        L.pop()
    try:
        start = next(i for i, l in enumerate(L) if l.startswith(TARGETS))
    except StopIteration:
        raise SystemExit("e2e-parallel: no %r line in %s" % (TARGETS, E2E))
    tail = L[-TAIL_LINES:]
    if not tail[0].startswith('echo "installer-e2e: $fails failure'):
        raise SystemExit("e2e-parallel: the e2e does not end with its summary lines")
    body = L[start:-TAIL_LINES]
    secs = []  # [title, first line index in body]
    for i, l in enumerate(body):
        m = re.match(r'echo "== (.*)"', l)
        if m:
            secs.append([m.group(1), i])
    if not secs:
        raise SystemExit("e2e-parallel: no sections")
    secs[0][1] = 0  # the targets block belongs to the first section
    bounds = [s[1] for s in secs] + [len(body)]
    defs, free = [], []
    for k in range(len(secs)):
        t = "\n".join(body[bounds[k]:bounds[k + 1]])
        d = set(re.findall(r"(?:^|[\s;(])([A-Za-z_][A-Za-z0-9_]*)=", t, re.M))
        d |= set(re.findall(r"\bfor ([A-Za-z_][A-Za-z0-9_]*) in", t))
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", t))
        paths = set(re.findall(r"\$T/([A-Za-z0-9_.-]+)", t))
        written = set(re.findall(r'(?:>|mkdir -p|cp [^"]*|mv [^"]*|touch|=)\s*"?\$T/([A-Za-z0-9_.-]+)', t))
        defs.append(d | {"T/" + p for p in paths})
        free.append((used - d) | {"T/" + p for p in paths - written})
    last = len(secs) - 1  # "nothing of devproc left in the registry": appended to every unit
    if (set().union(*defs[:last]) - GLOBAL) & free[last]:
        raise SystemExit("e2e-parallel: the last section depends on earlier ones; it must stand alone")
    starts = [0] + [k for k in range(1, last)
                    if not ((set().union(*defs[:k]) - GLOBAL) & set().union(*free[k:last]))]
    units = []
    for a, b in zip(starts, starts[1:] + [last]):
        # the source copy's version is state too: start the unit at the version the serial run has there
        vers = re.findall(r"\bsetver ([0-9A-Za-z.+_-]+)", "\n".join(body[:bounds[a]]))
        replay = ["setver %s  # e2e-parallel: the version the serial run has here" % vers[-1]] if vers else []
        units.append((secs[a][0], replay + body[bounds[a]:bounds[b]]))
    return L[:start], units, body[bounds[last]:], tail


CHECK_NAME = re.compile(r'\b(?:check|bad)\s+"((?:[^"\\]|\\.)*)"')
SHELL_EXPANSION = re.compile(r"\$(?:\{[^}]*\}|\([^)]*\)|[A-Za-z_][A-Za-z0-9_]*)")


def holds(lines, check):
    """Does a unit hold a check whose printed name contains `check` (as tests/installer-mutants.py
    matches it)? A $var or $(...) in the script's name stands for any text."""
    for l in lines:
        for name in CHECK_NAME.findall(l):
            name = name.replace('\\"', '"')
            pat = ".*?".join(re.escape(x) for x in SHELL_EXPANSION.split(name))
            if check in SHELL_EXPANSION.sub("\0", name) or re.fullmatch(pat, check, re.S):
                return True
    return False


def main(argv):
    jobs, unit_of, list_only, holds_only = os.cpu_count() or 2, None, False, False
    a = list(argv)
    while a:
        x = a.pop(0)
        if x == "-j" and a and a[0].isdigit() and int(a[0]) > 0:
            jobs = int(a.pop(0))
        elif x == "--unit-of" and a:
            unit_of = a.pop(0)
        elif x == "--holds" and a:
            unit_of, holds_only = a.pop(0), True
        elif x == "--units":
            list_only = True
        else:
            print(__doc__.split("\n\n")[1], file=sys.stderr)
            return 2
    with open(E2E, encoding="utf-8") as f:
        pre, units, last, tail = split(f.read())
    if list_only:
        for n, (title, lines) in enumerate(units):
            print("%2d  %4d lines  %s" % (n, len(lines), title))
        return 0
    picked = list(range(len(units)))
    if unit_of is not None:
        picked = [n for n, (_, lines) in enumerate(units) if holds(lines, unit_of)]
        if holds_only:
            return 0 if picked else 1
        if not picked:
            print("e2e-parallel: no unit holds check %r" % unit_of, file=sys.stderr)
            return 2
    env = dict(os.environ, E2E_REAL_SRC=SRC)
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="devproc-e2e-par-") as d:
        def run(n):
            script = os.path.join(d, "unit%02d.sh" % n)
            with open(script, "w", encoding="utf-8") as f:
                f.write("\n".join(pre + units[n][1] + last + tail) + "\n")
            log = os.path.join(d, "unit%02d.log" % n)
            with open(log, "w") as out:
                rc = subprocess.run(["bash", script], stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, env=env).returncode
            with open(log, encoding="utf-8", errors="replace") as f:
                return n, rc, f.read()
        with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
            results = sorted(pool.map(run, picked))
    fails = 0
    for n, rc, out in results:
        lines = out.splitlines()
        bad = [l for l in lines if l.startswith("BAD")]
        for l in lines:
            if l.startswith(("ok ", "==", "SKIP")):
                print(l)
            elif l.startswith("BAD"):
                print("%s  [unit %d]" % (l, n))
        if rc != 0 and not bad:
            print("BAD  unit %d (%s) stopped, exit %d:\n%s" % (n, units[n][0], rc, "\n".join(lines[-15:])))
            fails += 1
        fails += len(bad)
    print("installer-e2e (parallel: %d unit(s), %d at a time, %.0f s): %d failure(s)"
          % (len(results), jobs, time.time() - t0, fails))
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
