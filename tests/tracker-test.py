#!/usr/bin/env python3
"""Test of plugin/scripts/tracker.py (P9: it must fail on tests/tracker-mutants.py's planted defects).

usage: tracker-test.py TRACKER_SCRIPT

Builds throwaway projects in a temp dir (a config.json, a git repo, fake read/post programs that
record their arguments), runs the script and compares exit codes and output. Exit 0 = every case
matched, 1 = a mismatch, 2 = usage. Nothing outside the temp dir is touched; no network.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
for k in [k for k in ENV if k.startswith(("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_KEY_",
                                          "GIT_CONFIG_VALUE_", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"))]:
    ENV.pop(k, None)
SESS = "Claude" + "-Session: https://claude" + ".ai/code/session_0" + "1AbCdEfGhIjKlMnOpQrStUvW"


def crash_said(name, r):
    """Item 45: tracker.py ended in a Traceback: say so on stderr, so tracker-mutants sees a crash wherever a case's
    line cuts the output (rule M-02)."""
    if "Traceback" in (r.stderr or ""):
        print("CRASH %s: a Traceback from tracker.py" % name, file=sys.stderr)


def project(tmp, name, tracker=None, raw=None):
    d = os.path.join(tmp, name)
    os.makedirs(os.path.join(d, ".claude", "devproc"))
    cfg = {"commands": {}} if tracker is None else {"commands": {}, "tracker": tracker}
    with open(os.path.join(d, ".claude", "devproc", "config.json"), "w") as f:
        f.write(raw if raw is not None else json.dumps(cfg))
    return d


def main(argv):
    if len(argv) != 1 or not os.path.isfile(argv[0]):
        print(__doc__)
        return 2
    script = os.path.abspath(argv[0])
    # a mutant copy sits in a temp dir without guard.py next to it: give it the real one
    real_guard = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin", "scripts", "guard.py")
    if not os.path.exists(os.path.join(os.path.dirname(script), "guard.py")):
        shutil.copy(real_guard, os.path.join(os.path.dirname(script), "guard.py"))
    tmp = tempfile.mkdtemp(prefix="devproc-tracker-test-")
    ENV["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")
    try:
        rec = os.path.join(tmp, "calls.jsonl")
        fake = os.path.join(tmp, "fake.py")
        with open(fake, "w") as f:
            f.write("import json, sys\nopen(%r, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                    "sys.exit(int(sys.argv[1]) if sys.argv[1].isdigit() else 0)\n" % rec)
        py = sys.executable
        gp = {"kind": "github-project", "readCommand": [py, fake, "0", "show", "{id}"],
              "postCommand": [py, fake, "0", "edit", "{id}", "--append-file", "{file}"],
              "doneCommand": [py, fake, "0", "done", "{id}", "--note-file", "{file}"]}
        P = project(tmp, "gp", gp)
        NODONE = project(tmp, "nodone", {k: v for k, v in gp.items() if k != "doneCommand"})
        NONE = project(tmp, "none", {"kind": "none"})
        UNSET = project(tmp, "unset")
        EMPTY = project(tmp, "empty", {"kind": ""})
        JIRA = project(tmp, "jira", {"kind": "jira"})
        LOOSE = project(tmp, "loose", {"kind": "github-project", "idPattern": "[-a-z0-9]+"})
        ANY = project(tmp, "any", {"kind": "github-project", "idPattern": ".+"})
        FAIL = project(tmp, "fail", {"kind": "github-project", "readCommand": [py, fake, "7", "{id}"]})
        GHI = project(tmp, "ghi", {"kind": "github-issues"})
        SUF = project(tmp, "suf", {"kind": "github-project", "refFormat": "[{id}]"})
        SUFL = project(tmp, "sufl", {"kind": "github-project", "refFormat": "[{id}]", "idPattern": "[-a-z0-9]+"})
        bads = {  # name: (tracker block, raw file text, the message that must name the problem)
            "bad-comma": ({"kind": "jira", "refFormat": "item {id}, x"}, None, "cannot hold a comma"),
            "bad-none-extra": ({"kind": "none", "readCommand": ["x", "{id}"]}, None, "kind none takes no other key"),
            "bad-json": (None, "{nope", "not valid JSON"),
            "bad-kind": ({"kind": "trello"}, None, "kind must be one of"),
            "bad-key": ({"kind": "jira", "doneIsOwnerOnly": False}, None, "unknown key(s) doneIsOwnerOnly"),
            "bad-regex": ({"kind": "jira", "idPattern": "("}, None, "not a valid regex"),
            "bad-ref2": ({"kind": "jira", "refFormat": "{id} {id}"}, None, "refFormat must hold {id} exactly once"),
            "bad-refx": ({"kind": "jira", "refFormat": "{key}"}, None, "refFormat must hold {id} exactly once"),
            "bad-subj": ({"kind": "jira", "commitSubject": "(item)"}, None, "commitSubject must hold {ref}"),
            "bad-shell": ({"kind": "jira", "readCommand": "gh-board show {id}"}, None, "list of non-empty strings"),
            "bad-noid": ({"kind": "jira", "readCommand": ["gh-board", "list"]}, None, "readCommand must use {id}"),
            "bad-nofile": ({"kind": "jira", "postCommand": ["x", "{id}"]}, None, "postCommand must use {file}"),
            "bad-done-nofile": ({"kind": "jira", "doneCommand": ["x", "{id}"]}, None, "doneCommand must use {file}"),
            "bad-done-shell": ({"kind": "jira", "doneCommand": "gh-board done {id}"}, None,
                               "doneCommand must be a list of non-empty strings"),
            "bad-prog": ({"kind": "jira", "readCommand": ["{id}", "x"]}, None, "cannot be a placeholder"),
            "bad-extra": ({"kind": "jira", "readCommand": ["x", "{id}", "{file}"]}, None, "unknown placeholder(s) file"),
        }
        bad_dirs = {k: (project(tmp, k, tr, raw), msg) for k, (tr, raw, msg) in bads.items()}
        # a private-names list the scan cannot read: the scan reports "could NOT run"
        noread = os.path.join(tmp, "xdg-noread")
        os.makedirs(os.path.join(noread, "devproc"))
        pn = os.path.join(noread, "devproc", "private-names")
        open(pn, "w").close()
        os.chmod(pn, 0)
        note = os.path.join(tmp, "note.md")
        with open(note, "w") as f:
            f.write("verified: tests 12/12\n")
        with open(note, "rb") as f:
            note_sha = hashlib.sha256(f.read()).hexdigest()
        leak = os.path.join(tmp, "leak.md")
        with open(leak, "w") as f:
            f.write("done\n\n" + SESS + "\n")
        # verify: a repo with a TASK.md and commits
        G = P
        for a in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(["git", "-C", G] + a, env=ENV, check=True, capture_output=True)
        base = subprocess.run(["git", "-C", G, "rev-parse", "HEAD"], env=ENV, capture_output=True,
                              text=True, check=True).stdout.strip()
        subprocess.run(["git", "-C", G, "commit", "-q", "--allow-empty", "-m", "fix parser (item 3)"], env=ENV, check=True)
        good_head = subprocess.run(["git", "-C", G, "rev-parse", "HEAD"], env=ENV, capture_output=True,
                                   text=True, check=True).stdout.strip()
        subprocess.run(["git", "-C", G, "commit", "-q", "--allow-empty", "-m", "tidy up"], env=ENV, check=True)

        def task(name, line):
            p = os.path.join(tmp, name)
            with open(p, "w") as f:
                f.write("# Task: x\n\n- Created: today\n%s- Status: open\n" % (line and line + "\n"))
            return p
        t34 = task("t34.md", "- Ticket: item 3, item 4")
        tnone = task("tnone.md", "- Ticket: none")
        traw = task("traw.md", "- Ticket: 3,4")
        tmix = task("tmix.md", "- Ticket: item 3, item x")
        tmiss = task("tmiss.md", "")
        tbold = task("tbold.md", "- Ticket: item 3")
        tdouble = task("tdouble.md", "- Ticket: item item 3")
        tdhash = task("tdhash.md", "- Ticket: ##3")

        def calls():
            if not os.path.exists(rec):
                return []
            out = [json.loads(x) for x in open(rec)]
            os.remove(rec)
            return out

        cases = [
            # (name, root, args, want exit, text that must be in stdout, recorded calls or None)
            ("check: github-project", P, ["check"], 0, "ids from field ID", None),
            ("check: none", NONE, ["check"], 0, "tracker: none", None),
            ("check: no block -> not set up", UNSET, ["check"], 3, "asks once", None),
            ("check: kind \"\" -> not set up", EMPTY, ["check"], 3, "asks once", None),
            ("check: jira defaults", JIRA, ["check"], 0, "ids from field key", None),
            ("defaults github-issues", P, ["defaults", "github-issues"], 0, '"refFormat": "#{id}"', None),
            ("defaults unknown kind", P, ["defaults", "trello"], 2, "", None),
            ("ref 3,4", P, ["ref", "3,4"], 0, "item 3, item 4", None),
            ("ref 3 4 (spaces)", P, ["ref", "3", "4"], 0, "item 3, item 4", None),
            ("ref duplicate dropped", P, ["ref", "3,3"], 0, "=item 3\n", None),
            ("loose pattern: whole id must match", LOOSE, ["ref", "3A"], 1, "not an id", None),
            ("loose pattern: option-like id refused", LOOSE, ["ref", "-rf"], 1, "not an id", None),
            ("loose pattern: plain id ok", LOOSE, ["ref", "ab-3"], 0, "=item ab-3\n", None),
            ("id with a placeholder refused", ANY, ["ref", "x{file}"], 1, "not an id", None),
            ("ref non-id refused", P, ["ref", "3,x"], 1, "not an id of ID", None),
            ("ref option-like id refused", JIRA, ["ref", "-rf"], 1, "not an id", None),
            ("ref partial match refused", P, ["ref", "3a"], 1, "not an id", None),
            ("ref jira key", JIRA, ["ref", "AB-12"], 0, "AB-12", None),
            ("ref jira lower refused", JIRA, ["ref", "ab-12"], 1, "not an id", None),
            ("subject 3,4", P, ["subject", "3,4"], 0, "(item 3, item 4)", None),
            # an id written the way the tracker names items is its bare id (item 32)
            ("ref \"item 9\"", P, ["ref", "item 9"], 0, "=item 9\n", None),
            ("ref item 9 as two words", P, ["ref", "item", "9"], 0, "=item 9\n", None),
            ("ref \"item 9, item 10\"", P, ["ref", "item 9, item 10"], 0, "=item 9, item 10\n", None),
            ("ref \"item 9 item 10\"", P, ["ref", "item 9 item 10"], 0, "=item 9, item 10\n", None),
            ("ref \"item 9,10\"", P, ["ref", "item 9,10"], 0, "=item 9, item 10\n", None),
            ("ref \"item  9\" (two spaces)", P, ["ref", "item  9"], 0, "=item 9\n", None),
            ("ref \"item x\" refused", P, ["ref", "item x"], 1, "not an id of ID (idPattern ^[0-9]+$): x", None),
            ("ref \"item\" alone refused", P, ["ref", "item"], 1, "not an id", None),
            ("ref \"item9\" refused", P, ["ref", "item9"], 1, "not an id", None),
            ("ref \"item -1\" refused", P, ["ref", "item -1"], 1, "not an id", None),
            ("ref another tracker's form refused", P, ["ref", "#9"], 1, "not an id", None),
            ("ref github-issues \"#9\"", GHI, ["ref", "#9"], 0, "=#9\n", None),
            ("ref github-issues 9", GHI, ["ref", "9"], 0, "=#9\n", None),
            ("ref github-issues \"item 9\" refused", GHI, ["ref", "item 9"], 1, "not an id", None),
            ("ref refFormat with a suffix", SUF, ["ref", "[9], 10"], 0, "=[9], [10]\n", None),
            ("ref suffix form around two ids refused", SUF, ["ref", "[9 10]"], 1, "not an id", None),
            ("ref suffix must end the word", SUFL, ["ref", "[9]x"], 1, "not an id", None),
            ("ref prefix inside a word is not stripped", LOOSE, ["ref", "xitem 9"], 0, "=item xitem, item 9\n", None),
            ("ref jira key unchanged", JIRA, ["ref", "AB-12, AB-13"], 0, "=AB-12, AB-13\n", None),
            ("subject \"item 32\"", P, ["subject", "item 32"], 0, "=(item 32)\n", None),
            ("read \"item 3\" runs with the bare id", P, ["read", "item 3"], 0, "", [["0", "show", "3"]]),
            ("ref on kind none", NONE, ["ref", "3"], 3, "tasks link no items", None),
            ("read runs the word list", P, ["read", "3"], 0, "", [["0", "show", "3"]]),
            ("read two ids refused", P, ["read", "3,4"], 2, "one id", []),
            ("read bad id: nothing run", P, ["read", "3;rm"], 1, "not an id", []),
            ("read: no readCommand", JIRA, ["read", "AB-1"], 3, "no readCommand", None),
            ("read: command fails -> 1", FAIL, ["read", "3"], 1, "exit 7", None),
            ("post runs after a clean scan", P, ["post", "5", note], 0, "",
             [["0", "edit", "5", "--append-file", "<copy of note.md>"]]),
            ("post: scan hit, nothing posted", P, ["post", "5", leak], 1, "not posted", []),
            ("post: scan could not run, nothing posted", P, ["post", "5", note], 2, "could NOT run", [], noread),
            ("post: missing file", P, ["post", "5", os.path.join(tmp, "nope")], 2, "not a file", []),
            ("post: no postCommand", JIRA, ["post", "AB-1", note], 3, "no postCommand", None),
            # item 35: --sha256, the file the owner's Post click named
            ("post --sha256 of the file posts", P, ["post", "5", note, "--sha256", note_sha], 0, "",
             [["0", "edit", "5", "--append-file", "<copy of note.md>"]]),
            ("post --sha256 of another file: nothing posted", P, ["post", "5", note, "--sha256", "0" * 64], 1,
             "changed since the owner's go", []),
            ("post --sha256 not hex: could not run", P, ["post", "5", note, "--sha256", "XYZ"], 2, "64 lowercase hex", []),
            ("post --sha256 without a value: could not run", P, ["post", "5", note, "--sha256"], 2, "post takes", []),
            # item 42 (D-01): --done runs doneCommand, the note and Done in one write; nothing else changes
            ("post --done runs doneCommand", P, ["post", "5", note, "--done"], 0, "",
             [["0", "done", "5", "--note-file", "<copy of note.md>"]]),
            ("post --sha256 --done runs doneCommand", P, ["post", "5", note, "--sha256", note_sha, "--done"], 0, "",
             [["0", "done", "5", "--note-file", "<copy of note.md>"]]),
            ("post --done: no doneCommand, nothing run", NODONE, ["post", "5", note, "--done"], 3, "no doneCommand", []),
            ("post --done: scan hit, nothing run", P, ["post", "5", leak, "--done"], 1, "not posted", []),
            ("post --done of another file: nothing run", P, ["post", "5", note, "--sha256", "0" * 64, "--done"], 1,
             "changed since the owner's go", []),
            ("verify: Ticket line ok", P, ["verify", t34], 0, "Ticket: item 3, item 4", None),
            ("verify: Ticket none", P, ["verify", tnone], 0, "Ticket: none", None),
            ("verify: raw ids refused", P, ["verify", traw], 1, "not in refFormat", None),
            ("verify: bad id in line", P, ["verify", tmix], 1, "not an id", None),
            ("verify: \"item item 3\" refused", P, ["verify", tdouble], 1, "twice: item 3", None),
            ("verify: \"##3\" refused (github-issues)", GHI, ["verify", tdhash], 1, "twice: #3", None),
            ("verify: \"item 3\" still read", P, ["verify", tbold], 0, "Ticket: item 3", None),
            ("verify: no Ticket line", P, ["verify", tmiss], 1, "no \"- Ticket:\" line", None),
            ("verify: one item, a subject without it", P, ["verify", tbold, base], 1, "name no item", None),
            ("verify: a subject without the ref", P, ["verify", t34, base], 1, "1 of 2 commit(s)", None),
            ("verify: kind none", NONE, ["verify", tmiss], 0, "kind none", None),
            ("no command -> usage", P, [], 2, "usage", None),
            ("unknown command", P, ["close"], 2, "unknown command", None),
        ]
        for k, (d, msg) in bad_dirs.items():
            cases.append(("check: %s -> could not run" % k, d, ["check"], 2, msg, None))
        bad = 0
        for case in cases:
            name, root, args, want, must, want_calls = case[:6]
            env = dict(ENV, XDG_CONFIG_HOME=case[6]) if len(case) > 6 else ENV
            calls()
            r = subprocess.run([sys.executable, "-I", script, "--root", root] + args, capture_output=True,
                               text=True, env=env, cwd=tmp, stdin=subprocess.DEVNULL, timeout=60)
            crash_said(name, r)
            got_calls = calls()
            # post sends a private copy of the scanned file: same name, another folder
            got_calls = [[("<copy of %s>" % os.path.basename(w)) if os.path.isabs(w) and w != os.path.abspath(note)
                          and os.path.basename(w) == os.path.basename(note) else w for w in c] for c in got_calls]
            ok = r.returncode == want and (r.stdout == must[1:] if must.startswith("=") else must in r.stdout)
            if want_calls is not None:
                ok = ok and got_calls == want_calls
            if "Session" in r.stdout:
                ok = False
            bad += not ok
            print("%s  %-40s want=exit%d got=exit%d %s" % ("ok " if ok else "BAD", name, want, r.returncode,
                  "" if ok else (r.stdout + r.stderr).replace("\n", " | ")[:200] + " calls=%s" % got_calls))
        # the last commit is "tidy up" without a ref: a range ending at the good commit passes
        r = subprocess.run(["git", "-C", G, "checkout", "-q", good_head], env=ENV, capture_output=True)
        r = subprocess.run([sys.executable, "-I", script, "--root", G, "verify", tbold, base], capture_output=True,
                           text=True, env=ENV, cwd=tmp, timeout=60)
        crash_said("verify: every subject names an item", r)
        ok = r.returncode == 0 and "1 commit(s)" in r.stdout
        bad += not ok
        print("%s  %-40s want=exit0 got=exit%d" % ("ok " if ok else "BAD", "verify: every subject names an item",
                                                  r.returncode))
        # more verify cases, each on its own small repo
        def repo(name, steps):
            d = project(tmp, name, {"kind": "github-project"})
            shas = {}
            for s in steps:
                if s[0] == "c":
                    subprocess.run(["git", "-C", d, "commit", "-q", "--allow-empty", "-m", s[1]], env=ENV, check=True)
                    shas[s[1]] = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], env=ENV, capture_output=True,
                                                text=True, check=True).stdout.strip()
                else:
                    subprocess.run(["git", "-C", d] + list(s[1:]), env=ENV, check=True, capture_output=True)
            return d, shas
        R1, s1 = repo("r1", [("g", "init", "-q", "-b", "main"), ("c", "base"), ("c", "fix (item 33)")])
        R2, s2 = repo("r2", [("g", "init", "-q", "-b", "main"), ("c", "base"), ("g", "checkout", "-q", "-b", "side"),
                             ("c", "other work"), ("g", "checkout", "-q", "main"), ("c", "fix (item 3)"),
                             ("g", "merge", "-q", "--no-ff", "-m", "merge side (item 3)", "side")])
        R3, s3 = repo("r3", [("g", "init", "-q", "-b", "main"), ("c", "base"), ("g", "checkout", "-q", "-b", "side"),
                             ("c", "elsewhere"), ("g", "checkout", "-q", "main"), ("c", "fix (item 3)")])
        more = [
            ("verify: item 33 is not item 3", R1, ["verify", tbold, s1["base"]], 1, "1 of 1 commit(s)"),
            ("verify: issue #3 is not #34", None, None, None, None),
            ("verify: merged-in commits not counted", R2, ["verify", tbold, s2["base"]], 0, "1 commit(s)"),
            ("verify: BASE not an ancestor", R3, ["verify", tbold, s3["elsewhere"]], 2, "not an ancestor"),
            ("verify: option-like BASE refused", R3, ["verify", tbold, "--output=x"], 2, "is not a commit"),
            ("verify: unknown BASE", R3, ["verify", tbold, "nope"], 2, "is not a commit"),
            ("verify: no commits since BASE", R3, ["verify", tbold, s3["fix (item 3)"]], 0, "nothing to check"),
            ("verify: empty Ticket line", R3, ["verify", task("tempty.md", "- Ticket:")], 1, "empty or unfilled"),
            ("verify: unfilled Ticket line", R3, ["verify", task("tfill.md", "- Ticket: {{TICKET}}")], 1, "empty or unfilled"),
        ]
        I = project(tmp, "issues", {"kind": "github-issues"})
        for a in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(["git", "-C", I] + a, env=ENV, check=True, capture_output=True)
        ibase = subprocess.run(["git", "-C", I, "rev-parse", "HEAD"], env=ENV, capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", I, "commit", "-q", "--allow-empty", "-m", "fix (#34)"], env=ENV, check=True)
        more[1] = ("verify: issue #3 is not #34", I, ["verify", task("ti.md", "- Ticket: #3"), ibase], 1, "1 of 1 commit(s)")
        for name, root, args, want, must in more:
            r = subprocess.run([sys.executable, "-I", script, "--root", root] + args, capture_output=True, text=True,
                               env=ENV, cwd=tmp, stdin=subprocess.DEVNULL, timeout=60)
            crash_said(name, r)
            ok = r.returncode == want and must in r.stdout and not os.path.exists(os.path.join(R3, "x..HEAD"))
            bad += not ok
            print("%s  %-40s want=exit%d got=exit%d %s" % ("ok " if ok else "BAD", name, want, r.returncode,
                  "" if ok else r.stdout.replace("\n", " | ")[:200]))
        total = len(cases) + 1 + len(more)
        print("tracker-test: %d/%d passed" % (total - bad, total))
        return 1 if bad else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
