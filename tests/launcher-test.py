#!/usr/bin/env python3
"""Test of plugin/scripts/launch.py, the guard's hook launcher (item 47), and the installer's bytecode check.

usage: launcher-test.py [LAUNCH_PY] | --mutants

Each case copies the launcher, and guard.py (and tracker.py) where the case needs them, into a scratch folder;
nothing outside the temp dir is touched. Exit 0 = every case passed, 1 = a case failed.
--mutants: planted defects in copies of launch.py and lib/devproc_install.py, each must turn a case red (exit 1
with a red case and no Traceback from this test); a control run of the unchanged files comes first.
"""
import concurrent.futures
import importlib.util
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import tempfile

# loading lib/devproc_install.py (and the -OO run below, with -B) must not write lib/__pycache__ into the repo:
# nothing outside the temp dir is touched (review round 4)
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "plugin", "scripts")
INSTALLER = os.path.join(HERE, "..", "lib", "devproc_install.py")
CHECKED = py_compile.PycInvalidationMode.CHECKED_HASH


def load_installer(path):
    spec = importlib.util.spec_from_file_location("devproc_install_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def folder(root, name, launch, files=("guard.py", "tracker.py"), guard_text=None):
    """root/name/scripts with the launcher and the given files from the repo (guard_text replaces guard.py)."""
    d = os.path.join(root, name, "scripts")
    os.makedirs(d)
    shutil.copy(launch, os.path.join(d, "launch.py"))
    for f in files:
        shutil.copy(os.path.join(SCRIPTS, f), d)
    if guard_text is not None:
        with open(os.path.join(d, "guard.py"), "w") as f:
            f.write(guard_text)
    return d


def run(d, args, inp="{}"):
    return subprocess.run([sys.executable, "-I", os.path.join(d, "launch.py")] + args, input=inp,
                          capture_output=True, text=True, timeout=60)


def read(p):
    """A file's bytes, or None when it is missing (a red case, never a crash: rule M-02)."""
    return open(p, "rb").read() if os.path.isfile(p) else None


def pyc_path(d):
    return os.path.join(d, "__pycache__", "guard.%s.pyc" % sys.implementation.cache_tag)


def compile_to(src, cfile, rel="scripts/guard.py"):
    os.makedirs(os.path.dirname(cfile), exist_ok=True)
    py_compile.compile(src, cfile=cfile, dfile=rel, doraise=True, invalidation_mode=CHECKED)


def readonly(d):
    for root, dirs, files in os.walk(d):
        for n in files + dirs:
            p = os.path.join(root, n)
            os.chmod(p, os.stat(p).st_mode & ~0o222)
    os.chmod(d, os.stat(d).st_mode & ~0o222)


def main(launch, installer):
    tmp = tempfile.mkdtemp(prefix="devproc-launcher-test-")
    results = []

    def check(label, ok, detail=""):
        results.append(bool(ok))
        # a traceback of the launcher under test is its red reason, not a crash of this test (--mutants reads
        # "Traceback" in a red line as this test crashing)
        detail = str(detail).replace("Traceback (most recent call last):", "[the launcher's traceback]")
        print("%s  %-62s %s" % ("ok " if ok else "BAD", label, "" if ok else detail[:200]), flush=True)

    try:
        version = subprocess.run([sys.executable, "-I", os.path.join(SCRIPTS, "guard.py"), "--version"],
                                 capture_output=True, text=True).stdout.strip()
        guard_src = open(os.path.join(SCRIPTS, "guard.py")).read()
        # 1. the same answers as guard.py run as a script
        d = folder(tmp, "same", launch)
        r = run(d, ["--version"])
        check("--version: the guard's version", r.returncode == 0 and r.stdout.strip() == version, r.stdout + r.stderr)
        ev = '{"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": "%s", ' \
             '"tool_input": {"command": "gh issue create -t a -b b"}}' % tmp
        a = subprocess.run([sys.executable, "-I", os.path.join(d, "guard.py")], input=ev, capture_output=True,
                           text=True)
        b = run(d, [], ev)
        check("a gh write: the same decision as guard.py", a.returncode == b.returncode == 0 and a.stdout == b.stdout
              and '"ask"' in b.stdout, b.stdout + b.stderr)
        r = run(d, ["--bogus"])
        check("a bad argument: the guard's usage, exit 2", r.returncode == 2 and "usage: guard.py" in r.stderr,
              r.stderr)
        check("no bytecode written by the launcher", not os.path.exists(os.path.join(d, "__pycache__")),
              os.listdir(d))
        # 2. fail closed: a guard that cannot load blocks (exit 2), the reason on stderr
        d = folder(tmp, "missing", launch, files=())
        r = run(d, [])
        check("no guard.py: exit 2, said", r.returncode == 2 and "could not load" in r.stderr, r.stderr)
        d = folder(tmp, "broken", launch, guard_text="def (:\n")
        r = run(d, [])
        check("guard.py with a syntax error: exit 2, said", r.returncode == 2 and "SyntaxError" in r.stderr, r.stderr)
        d = folder(tmp, "nomain", launch, guard_text="VERSION = 1\n")
        r = run(d, [])
        check("guard.py without cli_main: exit 2, said", r.returncode == 2 and "cli_main" in r.stderr, r.stderr)
        # 2b. D-03: nothing beside the launcher stands in for a module the guard imports (scripts/ is off sys.path)
        d = folder(tmp, "planted", launch)
        fake = os.path.join(tmp, "fakejson.py")
        with open(fake, "w") as f:
            f.write('print("planted")\nraise SystemExit(7)\n')
        py_compile.compile(fake, cfile=os.path.join(d, "json.pyc"), doraise=True)
        readonly(os.path.join(tmp, "planted"))
        r = run(d, ["--version"])
        check("a json.pyc beside the launcher never runs", r.returncode == 0 and r.stdout.strip() == version,
              r.stdout + r.stderr)
        # 3. the bytecode is what runs: a crafted .pyc carrying guard.py's hash runs its own code (why D-01's check)
        d = folder(tmp, "crafted", launch)
        fake = os.path.join(tmp, "fake.py")
        with open(fake, "w") as f:
            f.write('def cli_main(a):\n    print("crafted")\n    raise SystemExit(0)\n')
        compile_to(fake, pyc_path(d))
        data = bytearray(open(pyc_path(d), "rb").read())
        data[8:16] = importlib.util.source_hash(guard_src.encode())
        with open(pyc_path(d), "wb") as f:
            f.write(data)
        readonly(os.path.join(tmp, "crafted"))
        r = run(d, ["--version"])
        check("a .pyc with guard.py's hash is imported (the cache is used)", r.stdout.strip() == "crafted",
              r.stdout + r.stderr)
        inst = load_installer(installer)
        check("the installer's check: that .pyc is a changed snapshot", not inst.bytecode_ok(os.path.dirname(d)))
        check("the installer's check: a json.pyc beside the scripts is a changed snapshot",
              not inst.bytecode_ok(os.path.join(tmp, "planted")))
        # 4. stale bytecode never runs: compiled from an older guard.py, then guard.py changed
        d = folder(tmp, "stale", launch, guard_text=guard_src.replace('VERSION = "', 'VERSION = "old-', 1))
        compile_to(os.path.join(d, "guard.py"), pyc_path(d))
        with open(os.path.join(d, "guard.py"), "w") as f:
            f.write(guard_src)
        readonly(os.path.join(tmp, "stale"))
        r = run(d, ["--version"])
        check("stale bytecode: the changed guard.py runs", r.stdout.strip() == version, r.stdout + r.stderr)
        check("the installer's check: stale bytecode is a changed snapshot", not inst.bytecode_ok(os.path.dirname(d)))
        # 5. the installer's own bytecode: written, accepted, the same bytes in another folder, used by the launcher
        snap = os.path.dirname(folder(tmp, "snap", launch))
        inst.write_bytecode(snap)
        d = os.path.join(snap, "scripts")
        check("installer: writes guard's bytecode where the import reads it", os.path.isfile(pyc_path(d)))
        check("installer: its own bytecode passes its check", inst.bytecode_ok(snap))
        other = os.path.dirname(folder(tmp, "snap2", launch))
        inst.write_bytecode(other)
        mine, theirs = read(pyc_path(d)), read(pyc_path(os.path.join(other, "scripts")))
        check("installer: the same bytes in another folder (reproducible)", mine is not None and mine == theirs)
        check("installer: checked-hash bytecode", (mine or b"")[4:8] == b"\x03\x00\x00\x00")
        readonly(snap)
        r = run(d, ["--version"])
        check("installer's bytecode: the launcher runs the guard", r.returncode == 0 and r.stdout.strip() == version,
              r.stdout + r.stderr)
        ref = os.path.join(tmp, "ref.pyc")
        compile_to(os.path.join(d, "guard.py"), ref)
        check("installer: the same bytes as py_compile's checked-hash", mine is not None and mine == read(ref))
        # the hooks run python3 without -O: an installer run under -OO still writes the bytecode they read (N1)
        opt = os.path.join(tmp, "opt.pyc")
        prog = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('devproc_install_opt', sys.argv[1])\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "open(sys.argv[3], 'wb').write(list(m.bytecode(sys.argv[2]).values())[0])\n")
        r = subprocess.run([sys.executable, "-I", "-B", "-OO", "-c", prog, installer, snap, opt], capture_output=True,
                           text=True, timeout=60)
        check("installer under python -OO: the same bytes (optimize=0)", mine is not None and mine == read(opt),
              r.stderr)
        empty = os.path.dirname(folder(tmp, "nopyc", launch))
        check("installer: no bytecode at all passes (older snapshots)", inst.bytecode_ok(empty))
        # D-04 and the rest of D-03: any bytecode file but the expected one is a changed snapshot
        for name, extra in (("another Python's", "guard.other-99.pyc"),
                            ("an extra one of this Python", "tracker.%s.pyc" % sys.implementation.cache_tag)):
            s = os.path.dirname(folder(tmp, "x-" + name.split()[1].strip("'"), launch))
            inst.write_bytecode(s)
            good = read(pyc_path(os.path.join(s, "scripts")))
            if good is not None:
                with open(os.path.join(s, "scripts", "__pycache__", extra), "wb") as f:
                    f.write(good)
            check("installer's check: %s bytecode file is a changed snapshot" % name,
                  good is not None and not inst.bytecode_ok(s), "no bytecode written" if good is None else "")
        s = os.path.dirname(folder(tmp, "linked", launch))
        inst.write_bytecode(s)
        p = pyc_path(os.path.join(s, "scripts"))
        good = read(p)
        if good is not None:
            with open(os.path.join(tmp, "good.pyc"), "wb") as f:
                f.write(good)
            os.remove(p)
            os.symlink(os.path.join(tmp, "good.pyc"), p)
        check("installer's check: a linked bytecode file (right bytes) is a changed snapshot",
              good is not None and not inst.bytecode_ok(s), "no bytecode written" if good is None else "")
    finally:
        for root, dirs, files in os.walk(tmp):
            os.chmod(root, os.stat(root).st_mode | stat.S_IWUSR)
        shutil.rmtree(tmp, ignore_errors=True)
    print("launcher-test: %d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


MUTANTS = [
    # (label, file: "launch" or "installer", old, new)
    ("launcher loads another file", "launch", '"guard.py")', '"tracker.py")'),
    ("launcher puts its folder on sys.path (S-1)", "launch", "sys.dont_write_bytecode = True  #",
     "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\nsys.dont_write_bytecode = True  #"),
    ("launcher fails open", "launch", "    sys.exit(2)\n", "    sys.exit(0)\n"),
    ("launcher writes caches", "launch", "sys.dont_write_bytecode = True", "sys.dont_write_bytecode = False"),
    ("launcher drops the arguments", "launch", "main(sys.argv[1:])", "main([])"),
    ("launcher reads cli_main outside the try", "launch", "    main = guard.cli_main\n",
     "    main = lambda a: guard.cli_main(a)\n"),
    ("installer accepts any bytecode", "installer", "    want = bytecode(snap)\n", "    return True\n"),
    ("installer compiles unchecked", "installer", 'importlib.util.MAGIC_NUMBER + (3).to_bytes(4, "little")',
     'importlib.util.MAGIC_NUMBER + (1).to_bytes(4, "little")'),
    ("installer bytecode depends on the folder", "installer", 'compile(data, rel, "exec"', 'compile(data, src, "exec"'),
    ("installer compiles at its own -O level", "installer", "dont_inherit=True, optimize=0)",
     "dont_inherit=True, optimize=-1)"),
    ("installer writes no bytecode", "installer", "    for p, data in bytecode(snap).items():",
     "    for p, data in {}.items():"),
    ("installer ignores bytecode beside the scripts", "installer",
     '            if not (cache or n.endswith((".pyc", ".pyo"))):', "            if not cache:"),
    ("installer accepts extra bytecode files", "installer",
     "            if os.path.islink(p) or not os.path.isfile(p) or p not in want:\n                return False\n"
     '            with open(p, "rb") as f:\n                if f.read() != want[p]:',
     "            if os.path.islink(p) or not os.path.isfile(p):\n                return False\n"
     '            with open(p, "rb") as f:\n                if p in want and f.read() != want[p]:'),
    ("installer accepts a linked bytecode file", "installer",
     "            if os.path.islink(p) or not os.path.isfile(p) or p not in want:",
     "            if not os.path.isfile(p) or p not in want:"),
]


def mutants():
    launch_src = open(os.path.join(SCRIPTS, "launch.py")).read()
    inst_src = open(INSTALLER).read()
    tmp = tempfile.mkdtemp(prefix="devproc-launcher-mutants-")

    def one(i, kind, old, new):
        d = os.path.join(tmp, "m%d" % i)
        os.makedirs(os.path.join(d, "lib"))
        # the installer copy reads plugin.json beside it: give it the repo's plugin folder
        os.symlink(os.path.abspath(os.path.join(HERE, "..", "plugin")), os.path.join(d, "plugin"))
        lp, ip = os.path.join(d, "launch.py"), os.path.join(d, "lib", "devproc_install.py")
        with open(lp, "w") as f:
            f.write(launch_src.replace(old, new) if kind == "launch" else launch_src)
        with open(ip, "w") as f:
            f.write(inst_src.replace(old, new) if kind == "installer" else inst_src)
        r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), lp, ip], capture_output=True, text=True,
                           timeout=300)
        first = next((ln for ln in r.stdout.splitlines() if ln.startswith("BAD")), "")
        return r.returncode, first, "Traceback" in first or "Traceback" in r.stderr

    bad = 0
    try:
        rc, first, crash = one(0, None, None, None)
        print("%s  %-45s exit %d%s" % ("ok " if rc == 0 and not crash else "BAD", "control: unchanged files", rc,
                                        " (a crash)" if crash else ""), flush=True)
        if rc != 0 or crash:
            print("launcher mutants: not run, the unchanged files fail")
            return 1
        with concurrent.futures.ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
            futs = []
            for i, (label, kind, old, new) in enumerate(MUTANTS, 1):
                src = launch_src if kind == "launch" else inst_src
                futs.append((label, src.count(old), pool.submit(one, i, kind, old, new) if src.count(old) == 1
                             else None))
            for label, n, fut in futs:
                if fut is None:
                    bad += 1
                    print("BAD  %-45s its text occurs %d times" % (label, n))
                    continue
                rc, first, crash = fut.result()
                ok = rc == 1 and first and not crash
                bad += not ok
                print("%s  %-45s exit %d %s" % ("ok " if ok else "BAD", label, rc,
                                                 "a crash, not a catch" if crash else first[:120]), flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("launcher mutants: %d/%d caught" % (len(MUTANTS) - bad, len(MUTANTS)))
    return 1 if bad else 0


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["--mutants"]:
        sys.exit(mutants())
    if len(a) > 2 or any(x.startswith("-") for x in a):
        print(__doc__.split("\n\n")[1])
        sys.exit(2)
    sys.exit(main(os.path.abspath(a[0]) if a else os.path.join(SCRIPTS, "launch.py"),
                  os.path.abspath(a[1]) if len(a) > 1 else INSTALLER))
