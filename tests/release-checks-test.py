#!/usr/bin/env python3
"""Item 60: the release checks' isolation sweep lists a hardlinked twin of the repo's own git object, never as a hit.

    python3 -I tests/release-checks-test.py [RELEASE_CHECKS_PY] | --mutants

Fixture: a scratch "repo" folder with one file under .git/objects, and a "clone" folder named devproc-clone (so each
of its paths would be a sweep hit) whose object file is a hardlink of the repo's. Cases on split_twins():
- the hardlinked object is a twin, not a hit;
- a copy with the same bytes and no link is a hit;
- a file hardlinked to a file outside .git/objects is a hit;
- a symlink to the repo's object is a hit;
- a hit path that no longer exists stays a hit.
--mutants: planted defects in copies of release-checks.py; each must turn a case red (exit 1 with a red case, no
Traceback from this test); a control run of the unchanged file comes first. The call of split_twins() in main() is
not tested here: a release run shows it (isolation-twins.txt in its folder).
Exit 0 = every case passed; 1 = a case red; 2 = usage error.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT = os.path.join(HERE, "release-checks.py")


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


def main(path):
    spec = importlib.util.spec_from_file_location("release_checks_under_test", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    tmp = tempfile.mkdtemp(prefix="devproc-rc-test-")
    try:
        git = os.path.join(tmp, "repo", ".git")
        obj = os.path.join(git, "objects", "ab", "cdef01")
        os.makedirs(os.path.dirname(obj))
        write(obj, "blob\n")
        clone = os.path.join(tmp, "devproc-clone", ".git", "objects", "ab")
        os.makedirs(clone)
        twin, plain, other, sym, gone = (os.path.join(clone, x) for x in ("cdef01", "plain", "other", "sym", "gone"))
        os.link(obj, twin)
        write(plain, "blob\n")
        outside = os.path.join(tmp, "outside")
        write(outside, "blob\n")
        os.link(outside, other)
        os.symlink(obj, sym)
        left, twins = m.split_twins([twin, plain, other, sym, gone], git)
        cases = [("hardlinked object: a twin, not a hit", twin in twins and twin not in left),
                 ("copy with no link: a hit", plain in left and plain not in twins),
                 ("link to a file outside .git/objects: a hit", other in left and other not in twins),
                 ("symlink to the object: a hit", sym in left and sym not in twins),
                 ("path gone: still a hit", gone in left and gone not in twins)]
    finally:
        shutil.rmtree(tmp)
    red = [name for name, ok in cases if not ok]
    for name, ok in cases:
        print("%s  %s" % ("ok " if ok else "RED", name))
    print("release-checks test: %d/%d passed" % (len(cases) - len(red), len(cases)))
    return 1 if red else 0


MUTANTS = [
    ("a twin not found", "        if (s.st_dev, s.st_ino) in keys:\n            twins.append(p)",
     "        if False:\n            twins.append(p)"),
    ("every file a twin", "        if (s.st_dev, s.st_ino) in keys:", "        if True:"),
    ("twins still counted as hits", "    return [p for p in hits if p not in twins], twins", "    return hits, twins"),
    ("another folder walked", 'os.walk(os.path.join(git_dir, "objects"))', 'os.walk(os.path.join(git_dir, "refs"))'),
]


def mutants():
    with open(DEFAULT) as f:
        src = f.read()
    tmp = tempfile.mkdtemp(prefix="devproc-rc-mutants-")
    bad = 0
    try:
        def one(text):
            p = os.path.join(tmp, "release-checks.py")
            write(p, text)
            r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), p], capture_output=True, text=True)
            first = next((l for l in r.stdout.splitlines() if l.startswith("RED")), "")
            return r.returncode, first, "Traceback" in r.stdout or "Traceback" in r.stderr
        rc, _, crash = one(src)
        print("%s  %-40s exit %d%s" % ("ok " if rc == 0 and not crash else "BAD", "control: unchanged file", rc,
                                       " (a crash)" if crash else ""), flush=True)
        if rc != 0 or crash:
            print("release-checks mutants: not run, the unchanged file fails")
            return 1
        for label, old, new in MUTANTS:
            if src.count(old) != 1:
                print("BAD  %-40s its text occurs %d times, not once" % (label, src.count(old)))
                bad += 1
                continue
            rc, first, crash = one(src.replace(old, new))
            ok = rc == 1 and first and not crash
            bad += not ok
            print("%s  %-40s %s" % ("ok " if ok else "BAD", label,
                                     "a crash, not a catch" if crash else first or "no case red (exit %d)" % rc),
                  flush=True)
    finally:
        shutil.rmtree(tmp)
    print("release-checks mutants: %d/%d caught" % (len(MUTANTS) - bad, len(MUTANTS)))
    return 1 if bad else 0


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["--mutants"]:
        sys.exit(mutants())
    if len(a) > 1 or (a and a[0].startswith("-")):
        print(__doc__.split("\n\n")[1])
        sys.exit(2)
    sys.exit(main(a[0] if a else DEFAULT))
