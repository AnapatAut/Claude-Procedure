#!/usr/bin/env python3
"""Run every release-time check in two lanes side by side, with an isolation sweep (item 55).

    python3 -I tests/release-checks.py --out DIR [--only NAME,NAME]

Run it from the repo's root. Before the lanes: the history scan. Lane 1 runs the planted-defect
runners one after another (each already uses all CPUs): guard, unattended, tracker, mistakes,
launcher, installer, release checks (item 60). Lane 2 runs beside it the serial e2e, then the kill sweep (they mostly wait on the
Claude Code CLI). Owner's ruling: D-01 of task 2026-12-11-parallel-release-checks. Each runner
checks that its planted defects' texts occur exactly once before it runs them.

Every runner gets TMPDIR = one fresh folder this script makes; after the lanes it must be empty.
Every runner also gets an environment token (DEVPROC_RC_TOKEN, random per run): a process that still
holds it after the lanes is left behind (red), and is ended (TERM, then KILL after 10 s); one that
outlives that for 60 s is red too. An error from find on the home folder or /tmp itself (that half
not swept) is red; git status must answer both times.
Isolation: every file newer than a marker made before the first runner, over the whole home folder
and /tmp, is listed in DIR/isolation-all.txt. Other programs on the machine write there too: review
that list before a release. A hit turns the run red and is listed in DIR/isolation-hits.txt: a path
with a component holding "devproc-" (the names the tests give their temp folders), one ending
".devproc-tmp", or one at or under the real ~/.config/devproc, ~/.claude/settings.json,
~/.claude/settings.local.json or ~/.claude/plugins. The installer mutants' own result cache
(devproc-tests under the cache folder) is not a hit, nor is a hardlinked twin of a file in the repo's own
.git/objects (a local clone's object a git write freshened; listed in DIR/isolation-twins.txt; item 60, test
tests/release-checks-test.py). `git status --porcelain` must be the same
after the run as before.

DIR gets each runner's full output (<name>.txt) and summary.txt: one line per check, "<name>
exit <code> <wall> s cpu <cpu> s" (cpu: the runner and every process it waited for), then the
total. --only runs the named runners only (the history scan and the other checks always run).
Exit 0 = every check passed; 1 = a check was red; 2 = usage error or a run stopped by a signal.
A stop (Ctrl-C, SIGTERM) sends TERM to every runner's process group; 15 s later, while a runner is
still alive, every process that holds the token gets TERM, then KILL after 10 s; then the fresh
TMPDIR is removed and the script exits 2.
"""
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

PY = [sys.executable, "-I"]
HISTORY = ("scan-history", PY + ["plugin/scripts/guard.py", "--scan-history", "."])
LANE1 = [
    ("guard-mutants", PY + ["tests/guard-mutants.py"]),
    ("unattended-mutants", PY + ["tests/unattended-test.py", "--mutants"]),
    ("tracker-mutants", PY + ["tests/tracker-mutants.py"]),
    ("mistakes-mutants", PY + ["tests/mistakes-mutants.py"]),  # item 11
    ("launcher-mutants", PY + ["tests/launcher-test.py", "--mutants"]),
    ("installer-mutants", PY + ["tests/installer-mutants.py"]),
    ("release-checks-mutants", PY + ["tests/release-checks-test.py", "--mutants"]),  # item 60
]
LANE2 = [
    ("e2e-serial", ["bash", "tests/installer-e2e.sh"]),
    ("killsweep", ["bash", "tests/installer-killsweep.sh"]),
]
HIT = re.compile(r"(^|/)[^/]*devproc-[^/]*(/|$)|\.devproc-tmp$")


def twins_of(git_dir):
    """Item 60 (D-05 of task 2026-12-15-verify-stage-spacing): the (device, inode) of every file under the repo's own
    `.git/objects`. A local clone made with hardlinks shares these files; a git write in the repo freshens their
    time, so the sweep sees them under the clone's path although no test wrote there."""
    keys = set()
    for d, _, fs in os.walk(os.path.join(git_dir, "objects")):
        for x in fs:
            try:
                s = os.lstat(os.path.join(d, x))
            except OSError:
                continue
            keys.add((s.st_dev, s.st_ino))
    return keys


def split_twins(hits, git_dir):
    """The hits that are no twin of the repo's own git object, and the twins (listed, never counted)."""
    keys = twins_of(git_dir)
    twins = []
    for p in hits:
        try:
            s = os.lstat(p)
        except OSError:
            continue
        if (s.st_dev, s.st_ino) in keys:
            twins.append(p)
    return [p for p in hits if p not in twins], twins
RED_PATHS = (".config/devproc", ".claude/settings.json", ".claude/settings.local.json", ".claude/plugins")
TOKEN = "DEVPROC_RC_TOKEN"
USAGE = "usage: python3 -I tests/release-checks.py --out DIR [--only NAME,NAME]"

LOCK = threading.RLock()  # re-entrant: the stop handler runs in the main thread, which may hold it
RUNNING = {}  # pid -> name: the process groups this script started (each runner leads its own)
STOPPED = threading.Event()
RESULTS = []  # (name, code, wall, cpu), in the order they end


def record(name, code, wall=0, cpu=0, show=True):
    with LOCK:
        RESULTS.append((name, code, wall, cpu))
    if show:
        print("%s exit %s %d s cpu %d s" % (name, code, wall, cpu), flush=True)


def run(name, cmd, out, env):
    """One runner, in its own session (so a stop can end its whole process group); output to out/<name>.txt."""
    if STOPPED.is_set():
        return
    t0 = time.time()
    try:
        with open(os.path.join(out, name + ".txt"), "wb") as log:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 env=env, start_new_session=True)
            with LOCK:
                RUNNING[p.pid] = name
                if STOPPED.is_set():  # the stop came between the check above and this line
                    os.killpg(p.pid, signal.SIGTERM)
            os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT)  # ended, not reaped: its pid is still ours
            with LOCK:
                del RUNNING[p.pid]  # no stop signals it from here on
            _, status, ru = os.wait4(p.pid, 0)
        code = os.waitstatus_to_exitcode(status) if not STOPPED.is_set() else "stopped"
        record(name, code, time.time() - t0, ru.ru_utime + ru.ru_stime)
    except Exception as e:  # noqa: BLE001 - a runner that could not start is red, never skipped
        record(name, "error(%s)" % e, time.time() - t0)


def lane(runners, out, env):
    for name, cmd in runners:
        run(name, cmd, out, env)


def stop(signum, frame):
    if not STOPPED.is_set():
        STOPPED.at = time.time()
    STOPPED.set()
    with LOCK:
        pids = list(RUNNING)
    for pid in pids:
        try:
            os.killpg(pid, signal.SIGTERM)  # the group this script started for that runner, nothing else
        except OSError:
            pass


def holds(pid, value):
    """Whether this process's environment holds this run's token (read now, right before a signal)."""
    try:
        with open("/proc/%d/environ" % pid, "rb") as f:
            return ("%s=%s" % (TOKEN, value)).encode() in f.read().split(b"\0")
    except OSError:  # gone, or not ours to read
        return False


def cmdline(pid):
    """What a left process runs, for the report (first 200 characters)."""
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="backslashreplace").strip()[:200]
    except OSError:
        return "(gone)"


def tokened(value):
    """Processes whose environment holds this run's token: ours, whatever session they moved to."""
    return [int(d) for d in os.listdir("/proc") if d.isdigit() and int(d) != os.getpid() and holds(int(d), value)]


def tokened_settled(value):
    """Two scans 0.5 s apart: a process in the middle of an exec can show an empty environment for a moment."""
    first = tokened(value)
    time.sleep(0.5)
    return sorted(set(first) | set(tokened(value)))


def end_tokened(value):
    """TERM every process holding the token, KILL what is left after 10 s; wait until none is left (60 s)."""
    t0 = time.time()
    sig = signal.SIGTERM
    while True:
        pids = tokened_settled(value)
        if not pids or time.time() - t0 > 60:
            return pids
        if time.time() - t0 > 10:
            sig = signal.SIGKILL
        for pid in pids:
            if not holds(pid, value):  # read again right before the signal: a pid can be reused
                continue
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        time.sleep(0.5)


def remove_tree(path):
    """The fresh TMPDIR: a stopped runner can leave read-only folders (planted-defect copies)."""
    for d, dirs, _ in os.walk(path):
        for x in dirs:
            p = os.path.join(d, x)
            if not os.path.islink(p):
                os.chmod(p, stat.S_IMODE(os.lstat(p).st_mode) | stat.S_IRWXU)
    shutil.rmtree(path, ignore_errors=True)  # what stays is found by the caller's check, never hidden


def main(argv):
    out, only = None, None
    a = list(argv)
    while a:
        x = a.pop(0)
        if x == "--out" and a:
            out = a.pop(0)
        elif x == "--only" and a:
            only = set(a.pop(0).split(","))
        else:
            print(USAGE, file=sys.stderr)
            return 2
    known = {n for n, _ in LANE1 + LANE2}
    if not out or (only is not None and not only <= known):
        print(USAGE + "\nrunners: " + ", ".join(n for n, _ in LANE1 + LANE2), file=sys.stderr)
        return 2
    if not os.path.isfile("tests/selftest.py") or not os.path.isfile("plugin/scripts/guard.py"):
        print("release-checks: run it from the repo's root", file=sys.stderr)
        return 2
    os.makedirs(out, exist_ok=True)
    out = os.path.realpath(out)
    lane1 = [r for r in LANE1 if only is None or r[0] in only]
    lane2 = [r for r in LANE2 if only is None or r[0] in only]
    home = os.path.realpath(os.path.expanduser("~"))
    cache = os.path.realpath(os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"))
    red_paths = [os.path.join(home, p) for p in RED_PATHS]
    def status():
        g = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True)
        return g.stdout if g.returncode == 0 else None  # None: git could not tell; never equal to a real answer
    before = status()

    value = secrets.token_hex(16)
    marker = os.path.join(out, ".marker")
    signal.signal(signal.SIGINT, stop)  # before the folder is made: a stop from here on removes it
    signal.signal(signal.SIGTERM, stop)
    t0 = time.time()
    td = tempfile.mkdtemp(prefix="devproc-release-checks-")
    try:
        open(marker, "w").close()
        time.sleep(1)  # a file written in the same second as the marker is still newer than it
        env = dict(os.environ, TMPDIR=td, **{TOKEN: value})
        run(*HISTORY, out, env)
        lanes = [threading.Thread(target=lane, args=(r, out, env)) for r in (lane1, lane2) if r]
        for t in lanes:
            t.start()
        while any(t.is_alive() for t in lanes):  # the main thread stays free for a stop signal
            for t in lanes:
                t.join(0.5)
            if STOPPED.is_set() and time.time() - STOPPED.at > 15:
                end_tokened(value)  # a runner that outlives TERM (it traps it, or waits on a child): KILL, by token
        left_procs = ["%d %s" % (p, cmdline(p)) for p in tokened_settled(value)]
        left = sorted(os.path.join(d, x) for d, ds, fs in os.walk(td) for x in ds + fs)
    finally:
        still = end_tokened(value)  # before the folder goes: nothing of ours may still write to it
        remove_tree(td)
    if STOPPED.is_set():
        print("release-checks: stopped; every runner's process group and every process with the run's token"
              " ended%s; %s removed" % (" except %s" % still if still else "", td), file=sys.stderr)
        return 2
    wall = time.time() - t0

    with open(os.path.join(out, "processes-left.txt"), "w") as f:
        f.write("".join(p + "\n" for p in left_procs))
    record("processes-left", 0 if not left_procs else 1, show=False)
    record("processes-ended", 0 if not still else 1, show=False)  # one that outlived KILL for 60 s
    if still:
        with open(os.path.join(out, "processes-left.txt"), "a") as f:
            f.write("".join("%d (outlived KILL)\n" % p for p in still))
    with open(os.path.join(out, "tmpdir-left.txt"), "w") as f:
        f.write("".join(p + "\n" for p in left))
    record("tmpdir-empty", 0 if not left else 1, show=False)
    record("tmpdir-removed", 1 if os.path.lexists(td) else 0, show=False)  # its paths are no hits below
    find = subprocess.run(["find", home, "/tmp", "-xdev", "-path", out, "-prune", "-o", "-newer", marker, "-print"],
                          capture_output=True, text=True, errors="backslashreplace",  # a name that is no UTF-8
                          env=dict(os.environ, LC_ALL="C"))
    with open(os.path.join(out, "isolation-find-errors.txt"), "w") as f:
        f.write(find.stderr)
    # an error on a start point itself means that half was not swept (errors on folders inside are listed only)
    unswept = [s for s in (home, "/tmp") if any(l.startswith("find: '%s'" % s) for l in find.stderr.splitlines())]
    record("isolation-swept", 0 if not unswept else 1, show=False)
    newer = sorted(set(find.stdout.splitlines()))
    hits = [p for p in newer if not p.startswith(td + "/") and p != td
            and not (p + "/").startswith(os.path.join(cache, "devproc-tests") + "/")
            and (HIT.search(p) or any(p == r or p.startswith(r + "/") for r in red_paths))]
    hits, twins = split_twins(hits, os.path.realpath(".git"))  # item 60
    with open(os.path.join(out, "isolation-twins.txt"), "w") as f:
        f.write("".join(p + "\n" for p in twins))
    with open(os.path.join(out, "isolation-all.txt"), "w") as f:
        f.write("".join(p + "\n" for p in newer))
    with open(os.path.join(out, "isolation-hits.txt"), "w") as f:
        f.write("".join(p + "\n" for p in hits))
    record("isolation", 0 if newer and not hits else 1, show=False)  # an empty list: the sweep saw nothing
    record("worktree-same", 0 if before is not None and status() == before else 1, show=False)
    os.unlink(marker)
    ran = {r[0] for r in RESULTS}
    for name, _ in [HISTORY] + lane1 + lane2:
        if name not in ran:
            record(name, "not-run", show=False)

    red = [r for r in RESULTS if r[1] != 0]
    lines = ["%s exit %s %d s cpu %d s" % r for r in RESULTS]
    lines.append("total %d s; %d check(s), %d red; isolation: %d file(s) newer than the marker (review"
                 " isolation-all.txt), %d hit(s), %d find error line(s)"
                 % (wall, len(RESULTS), len(red), len(newer), len(hits), len(find.stderr.splitlines())))
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(l for l in lines if " exit 0 " not in l or l.startswith("total")))
    if STOPPED.is_set():  # a stop during the sweep
        return 2
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
