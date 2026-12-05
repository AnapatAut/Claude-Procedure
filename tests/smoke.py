#!/usr/bin/env python3
"""Smoke test of plugin/scripts/guard.py, run by the installer on this machine.

usage: smoke.py GUARD_SCRIPT

A few cases, one per kind of decision, to show the guard starts and decides on this machine's
Python and git: a guard that crashes in a hook turns its protection off without a word. The
installer runs it before writing anything and on the installed snapshot's guard, and requires
exit 1 on tests/mutant_noop.py, which proves it can fail. The full self-test (tests/selftest.py,
every case) is the release test. Exit 0 = every case matched, 1 = a mismatch, 2 = usage.
Builds throwaway repos in a temp dir; nothing outside it is touched; no network.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile


def load_selftest():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest.py")
    spec = importlib.util.spec_from_file_location("devproc_selftest", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main(argv):
    if len(argv) != 1 or not os.path.isfile(argv[0]):
        print(__doc__)
        return 2
    st = load_selftest()
    st.GUARD = os.path.abspath(argv[0])
    tmp = tempfile.mkdtemp(prefix="devproc-smoke-")
    back = os.getcwd()
    try:
        # every guard call starts in a folder of this test, never in the caller's (a live devproc folder: rule M-10)
        os.makedirs(os.path.join(tmp, "cwd"))
        os.chdir(os.path.join(tmp, "cwd"))
        st.ENV["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")  # the user's own private names stay out
        remote = os.path.join(tmp, "remote.git")
        st.sh("git", "init", "-q", "--bare", remote)
        clean = st.make_repo(tmp, "clean", remote, unpushed={"a.txt": "hello\n"})
        leaky = st.make_repo(tmp, "leaky", remote, unpushed={"cfg.py": "KEY = '%s'\n" % st.FAKE_KEY})
        trailer = st.make_repo(tmp, "trailer", remote)
        st.commit(trailer, "f.txt", "x\n", msg="fix\n\n" + st.TRAILER)
        text = os.path.join(tmp, "notes.md")
        st.write(text, "notes\n" + st.TRAILER + "\n")
        A, D, N = "ask", "deny", None
        cases = [
            ("push asks", st.bash("git push", clean), A),
            ("secret on push denied", st.bash("git push", leaky), D),
            ("session trailer on push denied", st.bash("git push", trailer), D),
            ("database write asks", st.bash("psql -c 'DROP TABLE x'", clean), A),
            ("plain command silent", st.bash("git status", clean), N),
            ("invalid event silent", "{nope", N),
        ]
        bad = 0
        for name, ev, want in cases:
            got, why = st.run_guard(ev)
            ok = got == want and not (got == D and any(x in why for x in (st.FAKE_KEY, st.SESS_ID)))
            bad += not ok
            print("%s  %-32s want=%-5s got=%-5s %s" % ("ok " if ok else "BAD", name, want, got,
                                                      "" if ok else why.replace("\n", " | ")[:160]))
        for name, args, want in (("--version runs", ["--version"], 0),
                                 ("--scan-text finds the trailer", ["--scan-text", text], 1),
                                 ("--scan-unpushed clean repo", ["--scan-unpushed", clean], 0)):
            r = subprocess.run([sys.executable, "-I", st.GUARD] + args, capture_output=True, text=True,
                               env=st.ENV, stdin=subprocess.DEVNULL, timeout=60)
            ok = r.returncode == want and st.SESS_ID not in r.stdout
            bad += not ok
            print("%s  %-32s want=exit%d got=exit%d" % ("ok " if ok else "BAD", name, want, r.returncode))
        total = len(cases) + 3
        print("smoke: %d/%d passed" % (total - bad, total))
        return 1 if bad else 0
    finally:
        os.chdir(back)
        subprocess.run(["rm", "-rf", tmp])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
