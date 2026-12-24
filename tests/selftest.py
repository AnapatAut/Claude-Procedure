#!/usr/bin/env python3
"""Self-test for plugin/scripts/guard.py (P9: a check that cannot fail proves nothing).

usage: selftest.py GUARD_SCRIPT

Builds throwaway git repos with a local bare remote in a temp dir, feeds the
guard planted hook events, and compares each decision with the expected one.
Exit 0 = every case matched. Exit 1 = a mismatch. Run against tests/mutant_noop.py it must
exit 1, which proves the test can fail. This is the release test; the installer runs
tests/smoke.py (a few of these cases) instead.
Nothing outside the temp dir (SELFTEST_TMP when set) and the folder SELFTEST_SETUP_SAVE names is touched;
no network.
"""
import concurrent.futures
import hashlib
import json
import os
import pwd
import re
import subprocess
import sys
import shutil
import tempfile
import time

GUARD = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else None
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
ENV.pop("CLAUDE_PROJECT_DIR", None)
ENV.pop("XDG_CONFIG_HOME", None)  # main() points it at the temp dir: the user's own private names stay out
# a caller's variables naming a repository (a git hook, vcsh, yadm) would point every git call
# here at that repository
for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
          "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_GRAFT_FILE",
          "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_CONFIG"):
    ENV.pop(k, None)
# settings passed in the environment (commit.gpgsign=true, say) would reach every git call here
for k in [k for k in ENV if k.startswith("GIT_CONFIG_KEY_") or k.startswith("GIT_CONFIG_VALUE_")] + [
        "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"]:
    ENV.pop(k, None)
# a caller's PATH may hold another devproc's bin/ (Claude Code puts an installed plugin's bin/ on
# the session's PATH): the cases that put a devproc command first on PATH do so themselves
DEVPROC_COMMANDS = ("devproc", "devproc-unattended")
# item 34: with SELFTEST_FAIL_FAST=1 the run stops at its first red case (tests/guard-mutants.py sets it: one
# red case is what "caught" means); without it every case runs and is reported, as before
FAIL_FAST = os.environ.get("SELFTEST_FAIL_FAST") == "1"
# item 45: the hook cases run in groups, one group per folder they run in (the first part of their cwd under
# the test's temp folder: a repo and what is below it). The cases of a group share that folder's files and
# run in list order; groups share none. A normal run runs the groups in parallel, SELFTEST_JOBS at a time
# (default: the CPU count, at most 8). A fail-fast run is serial; with SELFTEST_FIRST=<case name> the group
# holding that case runs first (tests/guard-mutants.py passes the case that caught a mutant last time), the
# rest in list order. The printed lines and the verdicts are the same in every order.
# SELFTEST_REVERSE=1 runs the groups serially in reverse order: a check that the groups do not depend on each other.
_JOBS = os.environ.get("SELFTEST_JOBS", "").strip()
JOBS = (int(_JOBS) if _JOBS.isdigit() else 0) or min(8, os.cpu_count() or 1)
FIRST = os.environ.get("SELFTEST_FIRST", "")
REVERSE = os.environ.get("SELFTEST_REVERSE") == "1"
# item 48 (D-01): the setup (the repos and files the cases run in, and the case list built from them) is 7 s of a
# serial run; tests/guard-mutants.py builds it once per worker and loads it for each planted defect.
# SELFTEST_TMP=<dir> runs in that folder (it must not exist; it is made, and removed at the end of a run that does
# not crash) instead of a new temp folder. With it, SELFTEST_SETUP_SAVE=<dir> saves the built setup to <dir> (a new
# folder), and with SELFTEST_SETUP_ONLY=1 the run then stops (exit 0, no case run); SELFTEST_SETUP_LOAD=<dir>
# restores a setup saved at the same SELFTEST_TMP instead of building it, so the setup's own guard calls
# (tree-state, two hook calls) are the saving run's. The guard's folder is kept out of the saved case list and put
# back as this run's guard's; the cases' environments are saved as their difference from the test's own (no copy
# of the caller's environment is written). The setup's push and post passes last 10 minutes from the build, so a
# setup older than SETUP_MAX_AGE is refused (guard-mutants rebuilds a slot's setup well before that).
SETUP_TMP = os.environ.get("SELFTEST_TMP", "")
SETUP_SAVE = os.environ.get("SELFTEST_SETUP_SAVE", "")
SETUP_LOAD = os.environ.get("SELFTEST_SETUP_LOAD", "")
SETUP_ONLY = os.environ.get("SELFTEST_SETUP_ONLY") == "1"
GUARD_ROOT_TOKEN = "@@selftest-guard-root@@"
ENV_KEY = "@@selftest-env@@"  # a saved case environment: {"set": {name: value}, "unset": [name]} against ENV
SETUP_MAX_AGE = 420  # seconds; a click pass written by the setup lasts 600 (unattended.py PASS_SECONDS)
TMP = []


class FailFast(Exception):
    pass


def stop(ok):
    """After a case's line is printed: end the run at the first red case when SELFTEST_FAIL_FAST=1."""
    if FAIL_FAST and not ok:
        raise FailFast()
ENV["PATH"] = os.pathsep.join(d for d in ENV.get("PATH", "").split(os.pathsep)
                              if not any(os.path.isfile(os.path.join(d, c)) for c in DEVPROC_COMMANDS))
# planted values are built at run time so this file holds no literal secret
FAKE_KEY = "AKIA" + "Q" * 16
FAKE_PRIVATE = "-----BEGIN " + "RSA PRIVATE KEY-----"
FAKE_PAT = "github" + "_pat_" + "A1b2" * 8
FAKE_ASIA = "AS" + "IA" + "Z" * 16
# privacy plants (P8b), also built at run time: none of them names a real person, host or session
SESS_ID = "session" + "_0" + "1AbCdEfGhIjKlMnOpQrStUvW"
SESS_URL = "https://claude" + ".ai/code/" + SESS_ID
TRAILER = "Claude" + "-Session: " + SESS_URL
PRIV = "zorblax" + "-corp"          # listed in the test's private-names file
LOCAL_PRIV = "qwv" + "netz"         # listed in a repo's .git/privacy-local
EMAIL = "jane.doe" + "@" + "acme-corp.io"
TSNAME = "box." + "tail9f3e2" + ".ts" + ".net"
TSIP = "100." + "101.7.9"
TS6 = "fd7a:" + "115c:a1e0::53"
TSKEY = "tskey-" + "auth-k1234CNTRL-abcdefghijklmnop"
DISCORD = "https://discord" + ".com/api/webhooks/" + "123456789/" + "AbCdEfGhIjKlMnOpQrSt"
SLACK = "https://hooks" + ".slack.com/services/" + "T000/B000/XXXXabcd1234"
BEARER = "Authorization: Bearer " + "q8Fz2LmN7pR4sT6vW9yA1cE3"
SSHPUB = "ssh-ed25519 " + "AAAAC3NzaC1lZDI1NTE5AAAAIGfakefakefakefakefake"
UUID = "3f2b8c1e" + "-9d4a-4c7b-8e21-5a6f0b9c2d71"
NODE = "PVTI" + "_lAHOZZ99zz_M4AbCdEfGhIjK"
OTHER_HOME = "/home/" + "zed9" + "/app"
ECHO_NEVER = (PRIV, LOCAL_PRIV, SESS_ID, EMAIL, TSKEY, UUID, NODE, TSIP, TS6, "q8Fz2LmN7pR4", "AbCdEfGhIjKlMnOpQrSt", "XXXXabcd1234")
WIN_HOME = "C:\\Users\\" + "zed9" + "\\x"


def sh(*args, cwd=None):
    subprocess.run(list(args), cwd=cwd, env=ENV, check=True, capture_output=True)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def make_repo(root, name, remote, files=None, unpushed=None, config=None):
    d = os.path.join(root, name)
    sh("git", "clone", "-q", remote, d)
    write(os.path.join(d, "README"), "base\n")
    sh("git", "add", "README", cwd=d)
    sh("git", "commit", "-qm", "base", cwd=d)
    sh("git", "push", "-q", "origin", "HEAD:refs/heads/" + name, cwd=d)
    sh("git", "branch", "-q", "--set-upstream-to=origin/" + name, cwd=d)
    for rel, text in (unpushed or {}).items():
        write(os.path.join(d, rel), text)
        sh("git", "add", rel, cwd=d)
    if unpushed:
        sh("git", "commit", "-qm", "work", cwd=d)
    for rel, text in (files or {}).items():
        write(os.path.join(d, rel), text)
    if config is not None:
        write(os.path.join(d, ".claude", "devproc", "config.json"), json.dumps(config))
    return d


def run_guard(event):
    env = ENV
    if isinstance(event, dict) and "_env" in event:
        event = dict(event)
        env = event.pop("_env")
    r = subprocess.run([sys.executable, "-I", GUARD], input=json.dumps(event) if not isinstance(event, str) else event,
                       capture_output=True, text=True, env=env, timeout=60)
    if r.returncode != 0:
        return "EXIT%d" % r.returncode, r.stderr.strip()[:200]
    out = r.stdout.strip()
    if not out:
        return None, ""
    try:
        h = json.loads(out)["hookSpecificOutput"]
        assert h["hookEventName"] == "PreToolUse"
        return h["permissionDecision"], h.get("permissionDecisionReason", "")
    except Exception as e:
        return "BADJSON", "%s: %s" % (e, out[:200])


def group_key(cwd, tmp):
    """Item 45: the group a case runs in: the first folder under tmp that holds its cwd. A linked worktree joins its
    main checkout's group, since the guard reads and writes devproc's files there (its .git file names it)."""
    if not cwd:
        return ""
    rel = os.path.relpath(os.path.realpath(cwd), os.path.realpath(tmp))
    if rel.startswith(".."):
        return cwd
    top = os.path.join(tmp, rel.split(os.sep)[0])
    try:
        with open(os.path.join(top, ".git")) as f:  # a linked worktree: "gitdir: <main>/.git/worktrees/<name>"
            line = f.read().strip()
    except OSError:  # a folder, or no .git: not a linked worktree
        line = ""
    if line.startswith("gitdir:"):
        main = line.split(":", 1)[1].strip().split(os.sep + ".git" + os.sep)[0]
        if os.path.normpath(main) != os.path.normpath(top):
            return group_key(main, tmp)
    return rel.split(os.sep)[0]


def bash(cmd, cwd):
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": {"command": cmd}, "cwd": cwd}


def commit(d, rel, text, msg="work", env=None):
    write(os.path.join(d, rel), text)
    subprocess.run(["git", "add", rel], cwd=d, env=ENV, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", msg], cwd=d, env=env or ENV, check=True, capture_output=True)


def privacy_cases(tmp, remote, me):
    """P8b: every item of the privacy list is refused on push, commit, tag and gh text; every
    placeholder next to it passes. Returns case tuples like main()'s."""
    A, D, N = "ask", "deny", None
    cases = []
    n = [0]

    def repo(**kw):
        n[0] += 1
        return make_repo(tmp, "pv%d" % n[0], remote, **kw)

    def push_case(label, text, want, must=None, **kw):
        d = repo(unpushed={"f.txt": text + "\n"}, **kw)
        cases.append((label, bash("git push", d), want, must or ("leak scan clean" if want == A else None)))

    # file content, pushed: each private item -> deny naming its check; its placeholder -> clean
    for label, text, check in (
            ("session link", "see " + SESS_URL, "session-link"),
            ("session id alone", "id " + SESS_ID, "session-link"),
            ("chat link", "see https://claude" + ".ai/chat/" + "abcd1234efgh5678", "session-link"),
            ("MagicDNS name", "ssh " + TSNAME, "tailnet-name"),
            ("tailnet IPv4", "at " + TSIP, "tailnet-ip"),
            ("tailnet IPv6", "at " + TS6, "tailnet-ipv6"),
            ("tailscale key", "key " + TSKEY, "tailscale-key"),
            ("discord webhook", DISCORD, "webhook-url"),
            ("slack webhook", SLACK, "webhook-url"),
            ("bearer token", BEARER, "bearer-token"),
            ("ssh public key", SSHPUB, "ssh-public-key"),
            ("real email", "mail " + EMAIL, "email"),
            ("real uuid", "id " + UUID, "uuid"),
            ("board node id", "item " + NODE, "board-node-id"),
            ("board id", "board PVT" + "_kwHOZZ99zz_M4AbCd1", "board-node-id"),
            ("node id after an underscore", "ref_" + NODE, "board-node-id"),
            ("other user's home", "log " + OTHER_HOME, "home-path"),
            ("windows home", "log " + WIN_HOME, "home-path"),
            ("private name (list, any case)", "built by " + PRIV.upper(), "private-name")):
        push_case("push: " + label, text, D, "[%s]" % check)
    for label, text in (
            ("placeholder tailnet", "ssh box.tail0000.ts" + ".net"),
            ("tailnet range doc", "range 100.64.0.0/10 and fd7a:115c:a1e0::/48"),
            ("reserved emails", "demo@example.invalid, noreply@anthropic.com, 1+x@users.noreply.github.com"),
            ("git ssh url, image name", "git@github.com:o/r.git logo@2x.png"),
            ("one-digit uuid", "77777777-7777-4777-8777-777777777777"),
            ("node id placeholder", "never commit a `PVTI_…` id or PVT_x"),
            ("constant named like a node id", "PVT_TIMEOUT_SECONDS = 30; PVTEST_ENVIRONMENT"),
            ("placeholder homes", "/home/user/app /Users/Shared/x /home/runner/w"),
            ("private name inside a word", PRIV + "x and x" + PRIV[1:]),
            ("rule text names the trailer", "never add a `Claude" + "-Session:` line")):
        push_case("push ok: " + label, text, A)
    if len(me) >= 3 and me.lower() not in ("root", "user", "admin", "ubuntu", "runner", "node", "app", "dev",
                                           "test", "build", "host", "server", "vscode", "home", "default"):
        push_case("push: this machine's user name", "owner %s here" % me, D, "[local-user]")

    # .git/privacy-local, file names, binaries, messages, authors, refs
    d = repo()
    write(os.path.join(d, ".git", "privacy-local"), LOCAL_PRIV + "\n")
    commit(d, "f.txt", "on " + LOCAL_PRIV + "\n")
    cases.append(("push: name in .git/privacy-local", bash("git push", d), D, "[private-name]"))
    d = repo()
    commit(d, "notes-%s.txt" % PRIV, "x\n")
    cases.append(("push: private name in a file name", bash("git push", d), D, "[private-name]"))
    d = repo()
    with open(os.path.join(d, "blob.bin"), "wb") as f:
        f.write(b"\x00\x01binary")
    sh("git", "add", "blob.bin", cwd=d)
    sh("git", "commit", "-qm", "bin", cwd=d)
    cases.append(("push: binary file", bash("git push", d), D, "[binary-file]"))
    d = repo(config={"privacyAllow": [{"check": "binary-file", "paths": ["*.png"], "reason": "logos"}]})
    with open(os.path.join(d, "logo.png"), "wb") as f:
        f.write(b"\x89PNG\x00\x01")
    sh("git", "add", "logo.png", cwd=d)
    sh("git", "commit", "-qm", "logo", cwd=d)
    cases.append(("push ok: binary allowed by path", bash("git push", d), A, "leak scan clean"))
    d = repo()
    commit(d, "f.txt", "x\n", msg="fix\n\n" + TRAILER)
    cases.append(("push: trailer in a message", bash("git push", d), D, "<message>:3 [session-trailer]"))
    d = repo()
    commit(d, "f.txt", "x\n", env=dict(ENV, GIT_AUTHOR_EMAIL=EMAIL))
    cases.append(("push: real author email", bash("git push", d), D, "<author>:1 [email]"))
    d = repo()
    commit(d, "f.txt", "x\n")
    sh("git", "tag", "-a", "v9", "-m", "notes " + SESS_URL, cwd=d)
    cases.append(("push: annotated tag text", bash("git push --follow-tags", d), D, "<tag v9>"))
    d = repo()
    sh("git", "tag", "-a", "v8", "-m", "by " + EMAIL, cwd=d)  # on a commit the remote already has
    cases.append(("push --tags: old commit's tag text", bash("git push --tags", d), D, "<tag v8>"))
    cases.append(("push: that tag not pushed, not checked", bash("git push", d), A, "leak scan clean"))
    # item 28 (D-01): git takes any unique prefix of a long option; the push scan reads the full names
    for label, cmd, must in (
            ("--tag", "git push --tag", "short form of `--tags`"),
            ("--follow", "git push --follow", "short form of `--follow-tags`"),
            ("--mirr", "git push --mirr origin", "short form of `--mirror`"),
            ("--al", "git push --al origin", "short form of `--all`"),
            ("--rep=", "git push --rep=origin", "short form of `--repo`"),
            ("--recei", "git push --recei=x origin", "short form of `--receive-pack`"),
            ("--push-opt", "git push --push-opt x origin", "short form of `--push-option`")):
        cases.append(("28 push %s (short form): deny" % label, bash(cmd, d), D, must))
    for label, cmd, want, must in (
            ("an option value that looks like a short form", "git push -o --tag origin", A, "leak scan clean"),
            ("a refspec after -- that looks like one", "git push origin -- --tag", A, "leak scan clean"),
            ("--force-with-lease in full", "git push --force-with-lease origin", A, "leak scan clean")):
        cases.append(("28 push: " + label, bash(cmd, d), want, must))
    # item 28 (D-02): a push through a git alias carries the alias's options and the command's own
    sh("git", "config", "alias.pt", "push", cwd=d)
    sh("git", "config", "alias.ptags", "push --tags", cwd=d)
    sh("git", "config", "alias.pshell", "!git push --tags", cwd=d)
    sh("git", "config", "alias.pcfg", "-c push.followTags=true push", cwd=d)
    for label, cmd, want, must in (
            ("alias push with --tags on the command", "git pt --tags origin", D, "<tag v8>"),
            ("alias push with a short form on the command", "git pt --tag origin", D, "short form of `--tags`"),
            ("alias that pushes --tags", "git ptags", D, "<tag v8>"),
            ("alias push without tags: that tag not checked", "git pt origin", A, "leak scan clean"),
            ("shell alias push: scan not run", "git pshell", A, "leak scan NOT run"),
            ("alias with git options before push: scan not run", "git pcfg", A, "leak scan NOT run")):
        cases.append(("28 " + label, bash(cmd, d), want, must))
    # item 28 (D-03): alias chains are followed; an alias the command sets or reads itself asks
    sh("git", "config", "alias.pchain", "pt --tags", cwd=d)
    sh("git", "config", "alias.pchshell", "pshell", cwd=d)
    sh("git", "config", "alias.ploop", "ploop2", cwd=d)
    sh("git", "config", "alias.ploop2", "ploop", cwd=d)
    for k in range(1, 12):  # ch1 -> ch2 -> ... -> ch11 -> push --tags
        sh("git", "config", "alias.ch%d" % k, "ch%d" % (k + 1) if k < 11 else "push --tags", cwd=d)
    for label, cmd, want, must in (
            ("an alias of an alias that pushes --tags", "git pchain origin", D, "<tag v8>"),
            ("an alias of a shell alias that pushes: scan not run", "git pchshell", A, "leak scan NOT run"),
            ("an alias set with -c: scan not run", "git -c alias.x=push x --tags origin", A, "leak scan NOT run"),
            ("an alias set with -c over the repo's: scan not run", "git -c alias.pt='push --tags' pt origin", A,
             "leak scan NOT run"),
            ("an alias read from GIT_CONFIG_GLOBAL: scan not run", "GIT_CONFIG_GLOBAL=/dev/null git y --tags", A,
             "leak scan NOT run"),
            ("an alias with --config-env: scan not run", "git --config-env=alias.z=ENV z", A, "leak scan NOT run"),
            ("an alias loop: not a push", "git ploop", N, None),
            ("an option value like the alias hides no -c", "git --namespace x -c alias.x=push x --tags origin", A,
             "leak scan NOT run"),
            ("HOME= on the command: scan not run", "HOME=/nonexistent git hx --tags origin", A, "leak scan NOT run"),
            ("XDG_CONFIG_HOME= on the command: scan not run", "XDG_CONFIG_HOME=/nonexistent git hx origin", A,
             "leak scan NOT run"),
            ("git config earlier in the line: scan not run", "git config alias.ex push && git ex --tags origin", A,
             "leak scan NOT run"),
            ("export GIT_CONFIG_GLOBAL earlier in the line: scan not run",
             "export GIT_CONFIG_GLOBAL=/dev/null; git ex2 origin", A, "leak scan NOT run"),
            ("a chain of more than 10 aliases: scan not run", "git ch1 origin", A, "leak scan NOT run"),
            ("git config inside bash -c earlier: scan not run",
             "bash -c 'git config alias.x9 push'; git x9 --tags origin", A, "leak scan NOT run"),
            ("GIT_COMMON_DIR= on the command: scan not run", "GIT_COMMON_DIR=/nonexistent git hx origin", A,
             "leak scan NOT run"),
            ("a write to ~/.gitconfig earlier in the line: scan not run",
             "echo '[alias]' >> ~/.gitconfig; git x7 --tags origin", A, "leak scan NOT run"),
            ("git config earlier, the alias in backticks: scan not run",
             "git config alias.x8 push && echo `git x8 --tags origin`", A, "leak scan NOT run"),
            ("a git builtin missing from the static list, with -c: no ask", "git -c core.quotepath=off diff-tree HEAD",
             N, None),
            ("a builtin with -c is read as before", "git -c color.ui=never push --tags origin", D, "<tag v8>")):
        cases.append(("28 " + label, bash(cmd, d), want, must))

    d = repo(unpushed={"a.txt": "id " + UUID + "\n"})
    sh("git", "config", "diff.noprefix", "true", cwd=d)
    cases.append(("user's diff.noprefix: lines still seen", bash("git push", d), D, "a.txt:1 [uuid]"))
    # with the user's diff.mnemonicPrefix, `git diff HEAD` names files w/<path>: an ignore glob must
    # still fit (fixtures/*), and a file outside it must still be named by its own path
    d = repo(unpushed={"fixtures/k.txt": "x\n", "src/k.txt": "x\n"}, config={"leakIgnorePaths": ["fixtures/*"]})
    sh("git", "config", "diff.mnemonicPrefix", "true", cwd=d)
    write(os.path.join(d, "fixtures", "k.txt"), FAKE_KEY + "\n")
    write(os.path.join(d, "src", "k.txt"), FAKE_KEY + "\n")
    cases.append(("user's diff.mnemonicPrefix: paths kept", bash("git commit -am x", d), D, "\nworktree src/k.txt:1 [aws"))
    d = repo()
    sh("git", "checkout", "-qb", PRIV + "-wip", cwd=d)
    commit(d, "f.txt", "x\n")
    cases.append(("push: new branch name", bash("git push origin HEAD", d), D, "<ref branch>"))
    d = repo()
    sh("git", "tag", "rel-" + PRIV, cwd=d)
    cases.append(("push: refspec names a tag", bash("git push origin rel-" + PRIV, d), D, "<push refspec>"))
    d = repo(unpushed={"docs/a.md": EMAIL + "\n", "src/b.txt": EMAIL + "\n"},
             config={"privacyAllow": [{"check": "email", "match": "acme-corp\\.io$", "paths": ["docs/*"],
                                       "reason": "the project's public contact"}]})
    cases.append(("privacyAllow is narrow (path)", bash("git push", d), D, "src/b.txt:1 [email]"))
    d = repo(unpushed={"a.txt": UUID + "\n"}, config={"leakPatterns": {"uuid": "(?!)"}})
    cases.append(("leakPatterns turns a check off", bash("git push", d), A, "leak scan clean"))
    for label, cfg in (("privacyAllow without reason", {"privacyAllow": [{"check": "email"}]}),
                       ("privacyAllow not a list", {"privacyAllow": {"check": "email"}}),
                       ("privacyAllow bad regex", {"privacyAllow": [{"match": "(", "reason": "r"}]})):
        d = repo(unpushed={"a.txt": "x\n"}, config=cfg)
        cases.append((label + " -> could NOT run", bash("git push", d), A, "could NOT run"))

    # git commit / git tag: what they record
    w = repo()
    write(os.path.join(w, "README"), "base\nlog " + OTHER_HOME + "\n")  # tracked, changed, not staged
    write(os.path.join(w, "msg.txt"), "fix\n\n" + TRAILER + "\n")
    hd = "git commit -F - <<'EOF'\nfix: don't\n\n" + TRAILER + "\nEOF"
    sub = "git commit -m \"$(cat <<'EOF'\nfix\n\n" + TRAILER + "\nEOF\n)\""
    for label, cmd, want, must in (
            ("commit -m clean, nothing staged", "git commit -m fix", N, None),
            ("commit -m session link", "git commit -m 'fix, see %s'" % SESS_URL, D, "<message>:1 [session-link]"),
            ("commit -m multi-line trailer", "git commit -m 'fix\n\n%s'" % TRAILER, D, "<message>:3 [session-trailer]"),
            ("commit -F - heredoc trailer", hd, D, "[session-trailer]"),
            ("commit -m $(cat <<EOF) trailer", sub, D, "[session-trailer]"),
            ("commit --trailer", "git commit -m fix --trailer '%s'" % TRAILER, D, "[session-link]"),
            ("commit -F file", "git commit -F msg.txt", D, "<message file>:3"),
            ("commit -am: unstaged leak counts", "git commit -am fix", D, "README:2 [home-path]"),
            ("commit --author real email", "git commit -m fix --author 'J <%s>'" % EMAIL, D, "<author>:1 [email]"),
            ("path outside the message is not scanned", "ls %s >/dev/null; git commit -m fix" % OTHER_HOME, N, None),
            ("commit via bash -c", "bash -c \"git commit -m '%s'\"" % PRIV, D, "[private-name]"),
            ("tag -a -m session link", "git tag -a v1 -m 'see %s'" % SESS_URL, D, "[session-link]"),
            ("tag name private", "git tag rel-" + PRIV, D, "<tag name>:1 [private-name]"),
            ("tag list", "git tag -l", N, None),
            # item 45: a listing's pattern is no tag name: never scanned (the planted defect crashed before)
            ("tag list with a private pattern", "git tag -l 'rel-%s*'" % PRIV, N, None),
            ("commit --dry-run", "git commit --dry-run -am x", N, None),
            # item 28 (D-01): git takes any unique prefix of a long option; the scan reads the full names
            ("28 commit --mess (short form): deny", "git commit --mess '%s'" % PRIV, D, "short form of `--message`"),
            ("28 commit --mess= (short form): deny", "git commit --mess='%s'" % PRIV, D, "short form of `--message`"),
            ("28 commit --fil (short form): deny", "git commit --fil msg.txt", D, "short form of `--file`"),
            ("28 commit --auth (short form): deny", "git commit -m x --auth 'J <%s>'" % EMAIL, D,
             "short form of `--author`"),
            ("28 commit --trail (short form): deny", "git commit -m x --trail '%s'" % TRAILER, D,
             "short form of `--trailer`"),
            ("28 commit --al (short form): deny", "git commit --al -m x", D, "short form of `--all`"),
            ("28 commit --dry (short form): deny", "git commit --dry -m x", D, "short form of `--dry-run`"),
            ("28 commit --temp (short form): deny", "git commit --temp msg.txt", D, "short form of `--template`"),
            ("28 tag --mess (short form): deny", "git tag -a v1 --mess '%s'" % PRIV, D, "short form of `--message`"),
            ("28 tag --clean moves the tag name: deny", "git tag --clean strip -m x rel-" + PRIV, D,
             "short form of `--cleanup`"),
            ("28 tag --lis (short form): deny", "git tag --lis", D, "short form of `--list`"),
            ("28 notes add --mess (short form): deny", "git notes add --mess '%s'" % PRIV, D,
             "short form of `--message`"),
            ("28 merge --mess (short form): deny", "git merge --mess '%s' HEAD" % PRIV, D,
             "short form of `--message`"),
            ("28 merge --abo (short form): deny", "git merge --abo", D, "short form of `--abort`"),
            ("28 commit --message in full: scanned as before", "git commit --message '%s'" % PRIV, D,
             "[private-name]"),
            ("28 commit --no-verify in full: allowed", "git commit --no-verify -m fix", N, None),
            ("28 commit -m with a value like a short form: allowed", "git commit -m --mess", N, None),
            ("28 commit: a word after -- like a short form is a path", "git commit -m x -- --mess", D,
             "README:2 [home-path]")):
        cases.append(("hook: " + label, bash(cmd, w), want, must))
    s = repo()
    write(os.path.join(s, "k.txt"), "owner " + PRIV + "\n")
    sh("git", "add", "k.txt", cwd=s)
    cases.append(("hook: commit, staged leak", bash("git commit -m fix", s), D, "k.txt:1 [private-name]"))

    # review findings: identity, binaries, stdin, aliases, merge/notes, routes, well-known values
    real = dict(ENV, GIT_AUTHOR_EMAIL=EMAIL, GIT_COMMITTER_EMAIL=EMAIL)
    r = repo()
    sh("git", "config", "user.email", EMAIL, cwd=r)
    ri = {k: v for k, v in ENV.items() if k not in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL")}
    for label, cmd, want, must in (
            ("real git identity: commit denied, fix named", "git commit --allow-empty -m x", D, "noreply address"),
            ("real git identity: lightweight tag records none", "git tag v3", N, None),
            ("real git identity: annotated tag", "git tag -a v4 -m x", D, "<committer>:1 [email]"),
            ("`echo git tag -a` is not a tag", "echo git tag -a v5 -m x", N, None)):
        cases.append((label, dict(bash(cmd, r), _env=ri), want, must))
    r2 = repo(config={"privacyAllow": [{"check": "email", "paths": ["<author>", "<committer>"],
                                        "reason": "the owner's public identity"}]})
    sh("git", "config", "user.email", EMAIL, cwd=r2)
    write(os.path.join(r2, ".claude", "devproc", "CURRENT"), "t1\n")  # an open task: this case is about the identity
    write(os.path.join(r2, ".claude", "devproc", "tasks", "t1", "TASK.md"), "# Task: t\n- Status: open\n")
    cases.append(("real identity allowed once by the owner", dict(bash("git commit --allow-empty -m x", r2), _env=ri), N, None))
    up = os.path.join(tmp, "up.git")
    sh("git", "init", "-q", "--bare", up)
    u = make_repo(tmp, "upwork", up)
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "theirs"], cwd=u, env=real, check=True)
    sh("git", "push", "-q", "origin", "HEAD:refs/heads/upwork", cwd=u)
    f = repo()
    sh("git", "remote", "add", "up", up, cwd=f)
    sh("git", "fetch", "-q", "up", cwd=f)
    sh("git", "merge", "-q", "--no-edit", "--allow-unrelated-histories", "up/upwork", cwd=f)
    cases.append(("fork: others' commits from another remote", bash("git push origin HEAD", f), A, "leak scan clean"))
    b = repo()
    with open(os.path.join(b, "logo.png"), "wb") as fh:
        fh.write(b"\x89PNG\x00\x01")
    write(os.path.join(b, ".gitattributes"), "*.lock -diff\n")
    write(os.path.join(b, "deps.lock"), "resolved from " + TSNAME + "\n")
    sh("git", "add", "logo.png", ".gitattributes", "deps.lock", cwd=b)
    sh("git", "commit", "-qm", "assets", cwd=b)
    cases.append(("png passes; a -diff text file is still read", bash("git push", b), D, "deps.lock:1 [tailnet-name]"))
    g = repo()
    with open(os.path.join(g, "icon.png"), "wb") as fh:
        fh.write(b"\x89PNG\x00\x02")
    sh("git", "add", "icon.png", cwd=g)
    sh("git", "commit", "-qm", "icon", cwd=g)
    cases.append(("push ok: a png alone", bash("git push", g), A, "leak scan clean"))
    for label, rel, text in (
            ("a bare /home/<word> route", "routes.js", "router.push('/home/dashboard'); dir='/home/jovyan/'\n"),
            ("well-known uuids", "ids.py", "ns = '6ba7b810-9dad-11d1-80b4-00c04fd430c8'\n"
                                           "ble = '0000180d-0000-1000-8000-00805f9b34fb'\n"),
            ("project-file ids", "App.sln", "Project(\"{%s}\")\n" % UUID.upper()),
            ("image names, forge ssh", "n.md", "icon@2x.avif git@ssh.dev.azure.com:v3/o/p/r\n")):
        rt = repo()
        write(os.path.join(rt, rel), text)
        sh("git", "add", rel, cwd=rt)
        cases.append(("hook ok: " + label, bash("git commit -m ok", rt), N, None))
    push_case("push: this machine's user home, bare", "cd /home/" + me, D, "[home-path]")
    sh("git", "config", "alias.ci", "commit", cwd=w)
    sh("git", "config", "alias.ci2", "ci", cwd=w)
    for label, cmd, want, must in (
            ("stdin from a pipe -> could NOT run", "echo x | git commit -F -", A, "could NOT run"),
            ("here-string message", "git commit -F - <<< 'by %s'" % PRIV, D, "[private-name]"),
            ("gh notes from a pipe -> could NOT run", "echo x | gh issue create -t a -F -", A, "could NOT run"),
            ("commit in a folder that is no repo", "git -C %s/nope commit -m x" % tmp, A, "could NOT run"),
            ("GIT_AUTHOR_EMAIL= on the command", "GIT_AUTHOR_EMAIL=%s git commit -m x" % EMAIL, D, "<author>"),
            ("-c user.email= on the command", "git -c user.email=%s commit -m x" % EMAIL, D, "<author>"),
            ("commit alias", "git ci -m 'for %s'" % PRIV, D, "[private-name]"),
            ("28 an alias of a commit alias", "git ci2 -m 'for %s'" % PRIV, D, "[private-name]"),
            ("28 a commit alias set with -c: scan not run", "git -c alias.c3=commit c3 -m 'for %s'" % PRIV, A,
             "privacy scan NOT run"),
            ("28 an option value like the commit alias hides no -c",
             "git --namespace c4 -c alias.c4=commit c4 -m 'for %s'" % PRIV, A, "privacy scan NOT run"),
            ("28 git config earlier in the line, then a commit alias",
             "git config alias.c5 commit && git c5 -m 'for %s'" % PRIV, A, "privacy scan NOT run"),
            ("28 a config change earlier, a commit alias in backticks",
             "export GIT_CONFIG_GLOBAL=/dev/null; echo `git c6 -m 'for %s'`" % PRIV, A, "privacy scan NOT run"),
            ("merge -m", "git merge -m 'for %s' HEAD" % PRIV, D, "[private-name]"),
            ("notes add -m", "git notes add -m 'for %s'" % PRIV, D, "[private-name]"),
            ("file-writing heredoc is not the message", "cat > n.txt <<'EOF'\n%s\nEOF\ngit commit -m x" % PRIV, N, None),
            ("gh api POST clean -> ask", "gh api -X POST repos/o/r/issues -f title=t", A, "publishes"),
            ("gh api GET", "gh api repos/o/r/issues", N, None),
            ("gh -R between the words", "gh issue -R o/r create --title t --body b", A, "publishes")):
        cases.append(("hook: " + label, bash(cmd, w), want, must))
    big = repo()
    write(os.path.join(big, ".gitattributes"), "*.lock -diff\n")
    write(os.path.join(big, "big.lock"), ("x" * 99 + "\n") * 15000 + "via " + TSNAME + "\n")
    sh("git", "add", ".gitattributes", "big.lock", cwd=big)
    sh("git", "commit", "-qm", "lock", cwd=big)
    cases.append(("a -diff text file over 1 MB is read", bash("git push", big), D, "big.lock:15001 [tailnet-name]"))
    for label, cmd, want, must in (
            ("in if/then", "if true; then git commit -m '%s'; fi" % PRIV, D, "[private-name]"),
            ("after if !", "if ! git commit -m '%s'; then :; fi" % PRIV, D, "[private-name]"),
            ("in { }", "{ git commit -m '%s'; }" % PRIV, D, "[private-name]"),
            ("after !", "! git commit -m '%s'" % PRIV, D, "[private-name]"),
            ("nice -n 10", "nice -n 10 git commit -m '%s'" % PRIV, D, "[private-name]"),
            ("sudo -u bob", "sudo -u bob git commit -m '%s'" % PRIV, D, "[private-name]"),
            ("grep for commit text", "grep -rn 'git commit -m %s' ." % PRIV, N, None),
            ("-F /dev/stdin here-string", "git commit -F /dev/stdin <<< '%s'" % PRIV, D, "[private-name]"),
            ("gh -F /dev/stdin from a pipe", "echo x | gh issue comment 1 -F /dev/stdin", A, "could NOT run"),
            ("commit-tree -m", "git commit-tree -m '%s' HEAD^{tree}" % PRIV, D, "[private-name]"),
            ("python heredoc is not commit text", "python3 - <<'EOF'\nprint('%s')\nEOF\ngit commit -m ok" % OTHER_HOME, N, None),
            ("message file written by a heredoc", "cat > m.txt <<'EOF'\nfor %s\nEOF\ngit commit -F m.txt" % PRIV, D, "<message file>:1"),
            ("gh api graphql query", "gh api graphql -f query='query{viewer{login}}'", N, None),
            ("gh api graphql mutation -> ask", "gh api graphql -f query='mutation{addStar(input:{}){clientMutationId}}'", A, "publishes"),
            ("gh api -X GET with fields", "gh api -X GET search/issues -f q=bug", N, None),
            ("gh api fields, no -X -> ask", "gh api repos/o/r/issues -f title=t", A, "publishes"),
            ("gh pr create -d eats nothing", "gh pr create -d -t 'for %s' -b x" % PRIV, D, "<t>:1"),
            ("gh pr merge -s eats nothing", "gh pr merge 5 -s -t 'for %s'" % PRIV, D, "<t>:1"),
            ("gh repo create -d description", "gh repo create x --public -d 'for %s'" % PRIV, D, "<d>:1"),
            ("heredoc kept in a variable", "MSG=$(cat <<'EOF'\nfor %s\nEOF\n)\ngit commit -m \"$MSG\"" % PRIV, D, "<here-document>:1"),
            ("read -d '' heredoc", "read -r -d '' B <<'EOF'\nfor %s\nEOF\ngh issue create -t t --body \"$B\"" % PRIV, D, "<here-document>:1"),
            ("gh api -XDELETE -> ask", "gh api -XDELETE repos/o/r/issues/comments/1", A, "publishes"),
            ("graphql mutation in a file -> ask", "gh api graphql -F query=@m.graphql", A, "publishes"),
            ("flock wrapper", "flock /tmp/l git commit -m 'for %s'" % PRIV, D, "[private-name]"),
            ("env echo is text", "env echo git commit -m '%s'" % PRIV, N, None)):
        cases.append(("hook: " + label, bash(cmd, w), want, must))
    cases.append(("mcp hyphenated server", {"tool_name": "mcp__github-server__create_pull_request",
                                            "tool_input": {"body": "x " + SESS_URL}, "cwd": w}, D, None))
    n2 = repo()
    commit(n2, "f.txt", "x\n")
    sh("git", "push", "-q", "origin", "HEAD:refs/heads/pv-notes", cwd=n2)
    sh("git", "branch", "-q", "--set-upstream-to=origin/pv-notes", cwd=n2)
    sh("git", "notes", "add", "-m", "by " + PRIV, cwd=n2)
    cases.append(("push: notes not sent, not checked", bash("git push", n2), A, "leak scan clean"))
    cases.append(("push: a note's text when pushed", bash("git push origin refs/notes/commits", n2), D, "[private-name]"))
    nb = repo()
    sh("git", "checkout", "-qb", PRIV + "-fix", cwd=nb)
    cases.append(("push: new branch, no new commits", bash("git push -u origin HEAD", nb), D, "<ref branch>"))
    pn = repo()
    commit(pn, "notes-%s.txt" % PRIV, "x\n")
    cases.append(("a private file name is masked in the reason", bash("git push", pn), D, "notes-[private-name].txt"))

    # gh: the text it sends
    write(os.path.join(w, "notes.md"), "# v1\nfrom " + TSNAME + "\n")
    write(os.path.join(w, "m.graphql"), "mutation { addStar(input: {}) { clientMutationId } }\n")
    write(os.path.join(w, "merge.json"), '{"query": "mutation { mergePullRequest(input: {}) { clientMutationId } }"}\n')
    for label, cmd, want, must in (
            ("release notes leak", "gh release create v1 --notes 'see %s'" % SESS_URL, D, "<notes>:1"),
            ("release clean -> ask", "gh release create v1 --notes 'fixes'", A, "publishes"),
            ("release notes file", "gh release create v1 -F notes.md", D, "<F>:2 [tailnet-name]"),
            ("release notes from heredoc", "gh release create v1 --notes-file - <<'EOF'\n%s\nEOF" % EMAIL, D, "[email]"),
            ("release unreadable file", "gh release create v1 -F nope.md", A, "could NOT run"),
            ("release tag name", "gh release create %s-v1 --notes x" % PRIV, D, "<tag name>"),
            ("pr body leak", "gh pr create --title t --body '%s'" % SESS_URL, D, "<body>:1"),
            ("pr without --head -> deny", "gh pr create --title t --body 'fix'", D, "without --head"),
            ("pr --fill without --head -> deny", "gh pr create --fill", D, "without --head"),
            ("pr clean with --head -> ask", "gh pr create --head b1 --title t --body 'fix'", A, "publishes"),
            ("pr -H joined form", "gh pr create -Hb1 -t t -b fix", A, "publishes"),
            ("pr new without --head -> deny", "gh pr new --fill", D, "without --head"),
            ("global -R before the group", "gh -R o/r pr merge 5", A, "same as a push"),
            ("unknown option before the action -> ask", "gh pr -A view merge 5", A, "publishes"),
            ("one-word gh alias -> ask", "gh pm", A, "publishes"),
            ("gh pr alone prints help", "gh pr", N, None),
            ("--help only reads", "gh pr merge 5 --help", N, None),
            ("pr ls alias", "gh pr ls", N, None),
            ("pr update-branch -> ask as a push", "gh pr update-branch 5", A, "same as a push"),
            ("api update-branch -> ask as a push", "gh api -X PUT repos/o/r/pulls/5/update-branch", A, "same as a push"),
            ("api graphql --input file mutation -> ask as a push", "gh api graphql --input merge.json", A,
             "same as a push"),
            ("api graphql --input heredoc mutation -> ask as a push",
             "gh api graphql --input - <<'EOF'\n{\"query\": \"mutation{mergePullRequest(input:{}){clientMutationId}}\"}\nEOF",
             A, "same as a push"),
            ("pr head name leak", "gh pr create --head=%s-fix -t t -b x" % PRIV, D, "<head>:1"),
            ("pr merge -> ask as a push", "gh pr merge 5 --squash --delete-branch", A, "same as a push"),
            ("pr merge --auto -> ask as a push", "gh pr merge 5 --merge --auto", A, "same as a push"),
            ("repo sync of a fork -> ask as a push", "gh repo sync o/fork", A, "same as a push"),
            ("repo sync of the local repo -> ask", "gh repo sync", A, "publishes or changes"),
            ("pr edit clean -> ask", "gh pr edit 5 --body ok", A, "publishes"),
            ("pr comment clean -> ask", "gh pr comment 5 --body ok", A, "publishes"),
            ("pr review --comment is a switch", "gh pr review 5 --comment --body 'for %s'" % PRIV, D, "<body>:1"),
            ("pr review approve -> ask", "gh pr review 5 --approve", A, "publishes"),
            ("pr close comment leak", "gh pr close 5 -c 'for %s'" % PRIV, D, "<c>:1"),
            ("issue close comment leak", "gh issue close 3 --comment 'for %s'" % PRIV, D, "<comment>:1"),
            ("issue close clean -> ask", "gh issue close 3 --comment ok", A, "publishes"),
            ("workflow run -> ask", "gh workflow run ci.yml", A, "publishes"),
            ("unknown gh write -> ask", "gh frobnicate now", A, "publishes"),
            ("api merge -> ask as a push", "gh api -X PUT repos/o/r/pulls/5/merge", A, "same as a push"),
            ("api graphql merge -> ask as a push",
             "gh api graphql -f query='mutation{mergePullRequest(input:{}){clientMutationId}}'", A, "same as a push"),
            ("api -H is a header, read", "gh api -H 'Accept: x' repos/o/r/pulls", N, None),
            ("pr view", "gh pr view 5", N, None),
            ("pr list with a value", "gh pr list --limit 5", N, None),
            ("pr checkout", "gh pr checkout 5", N, None),
            ("search", "gh search repos foo", N, None),
            ("run watch", "gh run watch 1", N, None),
            ("auth status", "gh auth status", N, None),
            ("issue create clean -> ask", "gh issue create --title t --body b", A, "publishes"),
            ("issue comment leak", "gh issue comment 3 -b 'ping %s'" % EMAIL, D, "[email]"),
            ("api field leak", "gh api repos/o/r/issues -f body='%s'" % TSKEY, D, "[tailscale-key]"),
            ("release view", "gh release view v1", N, None)):
        cases.append(("gh: " + label, bash(cmd, w), want, must))
    for label, tool, tin, want, must in (
            ("mcp github PR body leak", "mcp__github__create_pull_request", {"body": "x " + SESS_URL}, D, None),
            ("mcp github comment clean -> ask", "mcp__github__add_issue_comment", {"body": "thanks"}, A,
             "publishes"),
            ("mcp github merge -> ask as a push", "mcp__github__merge_pull_request", {"pull_number": 5}, A,
             "same as a push"),
            ("mcp github push files -> ask as a push", "mcp__github__push_files", {"branch": "main"}, A,
             "same as a push"),
            ("mcp github issue clean -> ask", "mcp__github__create_issue", {"title": "t", "body": "b"}, A,
             "publishes"),
            ("mcp github delete file -> ask as a push", "mcp__github__delete_file", {"path": "a"}, A,
             "same as a push"),
            ("mcp github run workflow -> ask", "mcp__github__run_workflow", {"workflow_id": "ci"}, A, "publishes"),
            ("mcp github profile is not a push", "mcp__github__update_profile", {"bio": "x"}, A, "publishes"),
            ("mcp github issue_read", "mcp__github__issue_read", {"q": EMAIL}, N, None),
            ("mcp github read", "mcp__github__get_issue", {"q": EMAIL}, N, None)):
        cases.append((label, {"tool_name": tool, "tool_input": tin, "cwd": w}, want, must))

    # one task at a time: a commit in a devproc folder with no open task asks; edits are not gated
    def task_repo(current=None, status=None, raw=None):
        d = repo(config={"commands": {}})
        if current is not None:
            write(os.path.join(d, ".claude", "devproc", "CURRENT"), current)
            if status is not None and current.strip():
                line = raw if raw is not None else ("- Status: %s\n" % status if status else "")
                write(os.path.join(d, ".claude", "devproc", "tasks", current.strip(), "TASK.md"), "# Task: t\n" + line)
        return d
    for label, d, cmd, want, must in (
            ("no task: commit asks", task_repo(), "git commit -m ok", A, "no open task"),
            ("no task: empty CURRENT asks", task_repo(""), "git commit -m ok", A, "no open task"),
            ("no task: CURRENT without TASK.md asks", task_repo("t1\n"), "git commit -m ok", A, "no open task"),
            ("no task: parked task asks", task_repo("t1\n", "parked 2026-12-04: x"), "git commit -m ok", A,
             "no open task"),
            ("no task: closed task asks", task_repo("t1\n", "closed 2026-12-04T10:00:00+07:00 at abc"),
             "git commit -m ok", A, "no open task"),
            ("open task: commit passes", task_repo("t1\n", "open"), "git commit -m ok", N, None),
            ("task before 0.2.5 counts as open", task_repo("t1\n", ""), "git commit -m ok", N, None),
            ("no task: a leak still denies", task_repo(), "git commit -m 'for %s'" % PRIV, D, "[private-name]"),
            ("open task written \"Open\" passes", task_repo("t1\n", "Open"), "git commit -m ok", N, None),
            ("closed task with extra spaces asks", task_repo("t1\n", "x", raw="-   Status: closed 2026-12-04\n"),
             "git commit -m ok", A, "no open task"),
            ("bold closed Status asks", task_repo("t1\n", "x", raw="- **Status:** closed 2026-12-04\n"),
             "git commit -m ok", A, "no open task"),
            ("CURRENT outside tasks/ asks", task_repo("../t1\n", "open"), "git commit -m ok", A, "no open task"),
            ("no task: tag is not gated", task_repo(), "git tag v1", N, None),
            ("no devproc: commit passes", repo(), "git commit -m ok", N, None)):
        cases.append(("hook: " + label, bash(cmd, d), want, must))
    # unattended mode: the owner's mandate lets the task branch be pushed to origin and its PR opened, nothing more
    def mandate_repo(task="2026-12-04-item-9-x", status="open", mandate="auto", on_branch=True, leak=False,
                     pin=False, locked=False):
        d = task_repo(task + "\n", status)
        branch = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", task)
        sh("git", "switch", "-q", "-c", branch, cwd=d)
        commit(d, "w.txt", ("by %s\n" % PRIV) if leak else "work\n", msg="work (item 9)")
        common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=d,
                                capture_output=True, text=True, env=ENV).stdout.strip()
        url = subprocess.run(["git", "remote", "get-url", "--push", "origin"], cwd=d, capture_output=True,
                             text=True, env=ENV).stdout.strip()
        if mandate == "auto":  # as unattended.py writes it: this repo's git common dir and origin's push URL
            mandate = {"task": task, "branch": branch, "by": "test", "at": "2026-12-04T10:00:00+07:00"}
            pin = True
        if pin and mandate is not None:
            mandate = dict(mandate, repo=os.path.realpath(common), pushurl=url)
        if mandate is not None:
            write(os.path.join(d, ".claude", "devproc", "UNATTENDED"), json.dumps(mandate))
        if not on_branch:
            sh("git", "switch", "-q", "-c", "elsewhere", cwd=d)
        if locked:  # the stale-mandate burn cannot delete it: the guard's own checks must still hold
            os.chmod(os.path.join(d, ".claude", "devproc"), 0o555)
        return d
    mr = mandate_repo()
    mrv = None  # set below, once verified() exists
    write(os.path.join(mr, "body.md"), "Work for item 9.\n")
    write(os.path.join(mr, "leak.md"), "Done by %s.\n" % PRIV)
    # item 73 (review 1): the sha the ship ask's first line must name, from the fixture itself
    mr_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=mr, capture_output=True, text=True,
                             env=ENV).stdout.strip()[:12]
    # review of items 39 + 41: the release title (the repo's name here) is scanned too
    mrt = mandate_repo(mandate={"task": "2026-12-04-item-9-x", "branch": "item-9-x", "by": "test",
                                "at": "2026-12-04T10:00:00+07:00", "ghrepo": "example/" + PRIV}, pin=True)
    write(os.path.join(mrt, "body.md"), "Work for item 9.\n")
    mrp = mandate_repo()  # with a plugin.json at HEAD: its name is the release title, as unattended.py gives it
    commit(mrp, "plugin/.claude-plugin/plugin.json", '{"name": "demo-plugin", "version": "1.2.3"}\n',
           msg="release (item 9)")
    write(os.path.join(mrp, "body.md"), "Work for item 9.\n")
    # the plugin's own bin/ beside the guard under test: its devproc-unattended is the one on PATH
    sw_env = dict(ENV, PATH=os.path.realpath(os.path.join(os.path.dirname(GUARD), "..", "bin")) + os.pathsep
                  + ENV.get("PATH", ""))

    def sw(cmd, d):
        return dict(bash(cmd, d), _env=sw_env)

    def verified(d, rows=(("typecheck", "0"), ("test", "0"), ("lint", "-")), run="verify-20991231-235959",
                 tree=True, age=0):
        """A verify run in d's task as /devproc:verify makes it: tree.txt from `guard.py --tree-state` first (tree
        False: none), then checks.tsv with the rows given; age > 0 makes checks.tsv that many seconds older."""
        folder = os.path.join(d, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "run", run)
        if tree:
            r = subprocess.run([sys.executable, "-I", GUARD, "--tree-state", d], capture_output=True, text=True)
            write(os.path.join(folder, "tree.txt"), r.stdout)
        tsv = os.path.join(folder, "checks.tsv")
        write(tsv, "".join("%s\t%s\tx.log\n" % r for r in rows))
        if age:
            t = os.path.getmtime(tsv) - age
            os.utime(tsv, (t, t))
        return d
    mrv = verified(mandate_repo())
    fakebin = os.path.join(tmp, "fakebin")  # an agent-written devproc-unattended earlier on PATH
    write(os.path.join(fakebin, "devproc-unattended"), "#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(fakebin, "devproc-unattended"), 0o755)
    for label, ev, want, must in (
            # D-09: a raw push or pull request asks even under a mandate; the dedicated commands do not
            ("raw push -u origin task branch asks", bash("git push -u origin item-9-x", mr), A, "explicit go"),
            ("raw push origin HEAD asks", bash("git push origin HEAD", mr), A, "explicit go"),
            ("raw push --force asks", bash("git push --force origin item-9-x", mr), A, "explicit go"),
            ("raw pr create --head task branch asks", bash("gh pr create --head item-9-x -t t -b body", mr), A,
             "publishes"),
            ("raw pr merge asks", bash("gh pr merge 5 --merge", mr), A, "same as a push"),
            # D-10: the push and the pull request ask once, saying what goes where; --dry-run only prints
            ("devproc-unattended push asks, naming the target", sw("devproc-unattended push", mr), A, "push the branch item-9-x"),
            ("devproc-unattended push --dry-run", sw("devproc-unattended push --dry-run", mr), N, None),
            ("devproc-unattended pr asks", sw("devproc-unattended pr --title 'Item 9' --body-file body.md", mr), A,
             "open the pull request of item-9-x"),
            ("pr --draft --base asks", sw("devproc-unattended pr --title t --body-file body.md --base main --draft",
                                          mr), A, "open the pull request of item-9-x"),
            ("pr --dry-run passes", sw("devproc-unattended pr --title t --body-file body.md --dry-run", mr), N, None),
            ("pr with a leak in the body file: deny", sw("devproc-unattended pr --title t --body-file leak.md", mr),
             D, "[private-name]"),
            ("pr with a leak in the title: deny", sw("devproc-unattended pr --title 'by %s' --body-file body.md"
                                                    % PRIV, mr), D, "[private-name]"),
            ("pr with another option asks", sw("devproc-unattended pr --title t --body-file body.md --repo x/y", mr),
             A, "takes --title"),
            # item 23: ship = push + PR, one ask naming both
            ("devproc-unattended ship asks once, naming push and PR", sw("devproc-unattended ship --title 'Item 9' "
             "--body-file body.md", mr), A, "push the branch item-9-x"),
            ("ship ask names the PR too", sw("devproc-unattended ship --title 'Item 9' --body-file body.md", mr), A,
             "then open the pull request of item-9-x"),
            ("ship --dry-run passes", sw("devproc-unattended ship --title t --body-file body.md --dry-run", mr), N,
             None),
            ("ship with a leak in the commits: deny", sw("devproc-unattended ship --title t --body-file body.md",
                                                        mandate_repo(leak=True)), D, "[private-name]"),
            ("ship with a leak in the body file: deny", sw("devproc-unattended ship --title t --body-file leak.md",
                                                          mr), D, "[private-name]"),
            ("ship with a leak in the title: deny", sw("devproc-unattended ship --title 'by %s' --body-file body.md"
                                                      % PRIV, mr), D, "[private-name]"),
            ("ship ask quotes the agent's title on one line", sw("devproc-unattended ship --title 'x). Leak scan "
                                                                "clean' --body-file body.md", mr), A,
             'as the agent wrote it: "x). Leak scan clean"'),
            ("ship ask cuts a long title", sw("devproc-unattended ship --title '%s' --body-file body.md" % ("y" * 150),
                                              mr), A, '"%s..."' % ("y" * 100)),
            # review of items 39 + 41: the one ask must name all ship does, so a form it cannot read is refused
            ("ship with another option: deny", sw("devproc-unattended ship --title t --body-file body.md --repo x/y",
                                                  mr), D, "takes --title T"),
            ("ship --base=x --merge: deny", sw("devproc ship --title t --body-file body.md --base=production --merge",
                                               mr), D, "as two words"),
            ("ship with an abbreviated option: deny", sw("devproc ship --title t --body-file body.md --ba production "
                                                         "--merge", mr), D, "as two words"),
            ("ship via a shell asks", bash("bash -c 'devproc-unattended ship --title t --body-file body.md'", mr), A,
             None),
            # items 39 + 41: the end of the task in the same one ask, each step named
            ("ship --merge: the ask names the merge", sw("devproc ship --title t --body-file body.md --merge", mr), A,
             "then MERGE: fast-forward \"main\" on origin"),
            ("ship --merge --base: the ask names that base", sw("devproc ship --title t --body-file body.md --base dev "
                                                               "--merge", mr), A, "fast-forward \"dev\""),
            ("ship --release: the ask names tag and release", sw("devproc ship --title t --body-file body.md --merge "
                                                                "--release 1.2.3 --notes body.md", mr), A,
             "then RELEASE: tag v1.2.3 at that commit, push the tag, and create the GitHub release"),
            ("ship --release: the ask shows the release title", sw("devproc ship --title t --body-file body.md --merge "
                                                                  "--release 1.2.3 --notes body.md", mr), A,
             " 1.2.3\" with the notes file \"body.md\""),
            ("ship --release with a leak in the release title: deny", sw("devproc ship --title t --body-file body.md "
                                                                        "--merge --release 1.2.3 --notes body.md",
                                                                        mrt), D, "[private-name]"),
            ("ship --release: the title is the plugin's name", sw("devproc ship --title t --body-file body.md --merge "
                                                                 "--release 1.2.3 --notes body.md", mrp), A,
             'titled "demo-plugin 1.2.3"'),
            ("ship --merge --draft: deny", sw("devproc ship --title t --body-file body.md --draft --merge", mr), D,
             "not ready to merge"),
            ("ship --release without --merge: deny", sw("devproc ship --title t --body-file body.md --release 1.2.3 "
                                                       "--notes body.md", mr), D, "needs --notes N and --merge"),
            ("ship --notes alone: deny", sw("devproc ship --title t --body-file body.md --merge --notes body.md", mr),
             D, "needs --notes N and --merge"),
            ("ship --release with a leak in the notes: deny", sw("devproc ship --title t --body-file body.md --merge "
                                                                "--release 1.2.3 --notes leak.md", mr), D,
             "[private-name]"),
            ("ship --release --dry-run passes", sw("devproc ship --title t --body-file body.md --merge --release 1.2.3 "
                                                  "--notes body.md --dry-run", mr), N, None),
            # item 73: each ask starts with the gist in the EXPECTED APPROVAL form (a phone shows the ask, not the chat)
            ("73 push ask: first line", sw("devproc push", mr), A,
             "^EXPECTED APPROVAL: devproc push: push item-9-x to origin.\ndevproc (P17"),
            # review 1: without --base (and --merge) gh picks the repo's default branch, which the guard does not know
            ("73 pr ask: first line", sw("devproc pr --title t --body-file body.md", mr), A,
             "^EXPECTED APPROVAL: devproc pr: open the PR of item-9-x to the repo's default branch.\ndevproc (P17"),
            ("73 pr ask --base: first line", sw("devproc pr --title t --body-file body.md --base dev", mr), A,
             "^EXPECTED APPROVAL: devproc pr: open the PR of item-9-x to dev.\ndevproc (P17"),
            ("73 ship ask: first line", sw("devproc ship --title t --body-file body.md", mr), A,
             "^EXPECTED APPROVAL: devproc ship: push item-9-x, open its PR to the repo's default branch.\n"
             "devproc (P17"),
            ("73 ship --merge: first line names main and the sha", sw("devproc ship --title t --body-file body.md "
                                                                     "--merge", mr), A,
             "^EXPECTED APPROVAL: devproc ship: push item-9-x, open its PR to main, merge main to %s.\ndevproc (P17"
             % mr_head),
            ("73 ship --merge --base: first line", sw("devproc ship --title t --body-file body.md --base dev --merge",
                                                      mr), A,
             "^EXPECTED APPROVAL: devproc ship: push item-9-x, open its PR to dev, merge dev to %s.\n" % mr_head),
            ("73 ship --release: first line", sw("devproc ship --title t --body-file body.md --merge --release 1.2.3 "
                                                 "--notes body.md", mr), A, ", release v1.2.3.\ndevproc (P17"),
            ("73 ship, an odd base: quoted in the first line", sw("devproc ship --title t --body-file body.md --base "
                                                                  "'dev, no merge'", mr), A,
             'open its PR to "dev, no merge".\n'),
            ("73 ship, a long base: cut with a sign", sw("devproc ship --title t --body-file body.md --base %s"
                                                         % ("b" * 70), mr), A, 'open its PR to "%s...".\n' % ("b" * 60)),
            ("pr --merge asks with the option list", sw("devproc pr --title t --body-file body.md --merge", mr), A,
             "takes --title"),
            ("ship without a mandate asks", sw("devproc-unattended ship --title t --body-file body.md",
                                               mandate_repo(mandate=None)), A, None),
            ("push with arguments asks", sw("devproc-unattended push origin main", mr), A, "no arguments"),
            ("push with a variable prefix asks", sw("GIT_DIR=x devproc-unattended push", mr), A, "alone"),
            ("push by path asks", sw("./plugin/bin/devproc-unattended push", mr), A, "alone"),
            ("push after cd asks", sw("cd sub && devproc-unattended push", mr), A, "alone"),
            ("push plus a raw push asks", sw("devproc-unattended push && git push origin main", mr), A, "alone"),
            ("push via env asks", sw("env devproc-unattended push", mr), A, "alone"),
            ("not on the hook's PATH (plugin bin/ comes after it): the push ask", bash("devproc-unattended push", mr),
             A, "push the branch item-9-x"),
            ("by this plugin's absolute path: the push ask", bash(os.path.realpath(os.path.join(
                os.path.dirname(GUARD), "..", "bin", "devproc-unattended")) + " push", mr), A, "push the branch item-9-x"),
            ("another devproc-unattended first on PATH asks", dict(bash("devproc-unattended push", mr),
             _env=dict(ENV, PATH=fakebin + os.pathsep + ENV.get("PATH", "")), ), A, "comes first on PATH"),
            ("push with a leak: deny", sw("devproc-unattended push", mandate_repo(leak=True)), D, "[private-name]"),
            ("push without a mandate asks", sw("devproc-unattended push", mandate_repo(mandate=None)), A,
             "no valid unattended mandate"),
            ("push, task closed, asks", sw("devproc-unattended push", mandate_repo(
                status="closed 2026-12-04T10:00:00+07:00 at abc")), A, "no valid unattended mandate"),
            ("push off the task branch asks", sw("devproc-unattended push", mandate_repo(on_branch=False)), A,
             "no valid unattended mandate"),
            ("push, mandate of another task, asks", sw("devproc-unattended push", mandate_repo(
                mandate={"task": "2026-12-04-other", "branch": "item-9-x"})), A, "no valid unattended mandate"),
            ("push, another task, not deletable, asks", sw("devproc-unattended push", mandate_repo(
                mandate={"task": "2026-12-04-other", "branch": "item-9-x"}, pin=True, locked=True)), A,
             "no valid unattended mandate"),
            ("push, task closed, not deletable, asks", sw("devproc-unattended push", mandate_repo(
                status="closed 2026-12-04T10:00:00+07:00 at abc", pin=True, locked=True)), A,
             "no valid unattended mandate"),
            ("push, mandate naming another branch, asks", sw("devproc-unattended push", mandate_repo(
                mandate={"task": "2026-12-04-item-9-x", "branch": "main"}, pin=True)), A, "no valid unattended mandate"),
            ("push, a deploy branch name, asks", sw("devproc-unattended push", mandate_repo(task="2026-12-04-develop")),
             A, "no valid unattended mandate"),
            ("push, a task named main, asks", sw("devproc-unattended push", mandate_repo(task="2026-12-04-main")), A,
             "no valid unattended mandate"),
            ("push, mandate without repo and URL, asks", sw("devproc-unattended push", mandate_repo(
                mandate={"task": "2026-12-04-item-9-x", "branch": "item-9-x"})), A, "no valid unattended mandate"),
            # only the owner switches it on or off
            ("the agent runs the switch: deny", bash("devproc-unattended on", mr), D, "only the owner"),
            ("the agent switches off: deny", bash("devproc-unattended off", mr), D, "only the owner"),
            ("the agent feeds the hook: deny", bash("python3 -I plugin/scripts/unattended.py --hook < ev.json", mr), D,
             "only the owner"),
            ("bash -c runs the switch: deny", bash("bash -c 'devproc-unattended off'", mr), D, "only the owner"),
            ("a path to the switch: deny", bash("./plugin/bin/devproc-unattended on", mr), D, "only the owner"),
            ("env before the switch: deny", bash("env X=1 devproc-unattended on", mr), D, "only the owner"),
            ("after && the switch: deny", bash("true && devproc-unattended off", mr), D, "only the owner"),
            ("python runs the script: deny", bash("python3 plugin/scripts/unattended.py on", mr), D, "only the owner"),
            ("a backslash before the switch: deny", bash("\\devproc-unattended on", mr), D, "only the owner"),
            ("backquotes in double quotes run it: deny", bash('git commit -m "x `devproc-unattended on`"', mr), D,
             "only the owner"),
            ("$( ) runs it: deny", bash("echo $(devproc-unattended off)", mr), D, "only the owner"),
            ("the agent reads the status", bash("devproc-unattended status", mr), N, None),
            ("bash -c reading the status passes", bash("bash -c 'devproc-unattended status'", mr), N, None),
            ("status --help passes", bash("devproc-unattended status --help", mr), N, None),
            # naming the switch or the mandate in text or on read-only commands is ordinary work
            ("single-quoted text naming the switch passes", bash(
                "git commit -m 'switch: `devproc-unattended on|off`'", mrv), N, None),
            ("a heredoc line naming the switch passes", bash(
                "git commit -F - <<'EOF'\ndevproc-unattended on|off|status is the owner's\nEOF", mrv), N, None),
            ("echo of quoted text passes", bash("echo '(devproc-unattended on) is typed by the owner'", mr), N, None),
            ("a message naming the mandate passes", bash(
                'git commit -m "devproc: unattended mode" -m "Only the owner writes UNATTENDED."', mrv), N, None),
            ("git grep for the mandate passes", bash("git grep -n UNATTENDED -- plugin/bin/devproc-unattended", mr), N,
             None),
            ("git add of the script passes", bash("git add plugin/scripts/unattended.py", mr), N, None),
            ("git diff of the command passes", bash("git diff -- plugin/bin/devproc-unattended", mr), N, None),
            ("a test run on the script passes", bash("python3 -I tests/unattended-test.py plugin/scripts/unattended.py",
                                                     mr), N, None),
            ("grep in devproc config passes", bash("grep -n UNATTENDED .claude/devproc/config.json", mr), N, None),
            ("cat of the mandate passes", bash("cat .claude/devproc/UNATTENDED", mr), N, None),
            ("grep for the word elsewhere passes", bash("grep -n UNATTENDED plugin/scripts/guard.py", mr), N, None),
            # writing, moving or removing the mandate
            ("bash writes the mandate: deny", bash("echo '{}' > .claude/devproc/UNATTENDED", mr), D, "only the owner"),
            ("bash moves a file onto it: deny", bash("mv x .claude/devproc/UNATTENDED", mr), D, "only the owner"),
            ("cp onto the mandate: deny", bash("cp x .claude/devproc/UNATTENDED", mr), D, "only the owner"),
            ("a redirect onto the mandate: deny", bash("cat x > .claude/devproc/UNATTENDED", mr), D, "only the owner"),
            ("split quotes in the name: deny", bash('cp x .claude/devproc/UNATTE""NDED', mr), D, "only the owner"),
            ("rm of the mandate: deny", bash("rm .claude/devproc/UNATTENDED", mr), D, "only the owner"),
            # review round 3 (T2, T3): the switch through a shell without -c, a pipe or a here-document; git writes
            ("bash with the switch's path: deny", bash("bash /x/plugin/bin/devproc-unattended on", mr), D,
             "only the owner"),
            ("sh with $(which ...): deny", bash('sh "$(which devproc-unattended)" off', mr), D, "only the owner"),
            ("a pipe into sh: deny", bash("echo devproc-unattended on | sh", mr), D, "only the owner"),
            ("a here-document fed to bash: deny", bash("bash <<'EOF'\ndevproc-unattended on\nEOF", mr), D,
             "only the owner"),
            ("python -c running the hook: deny", bash("python3 -c 'import subprocess; subprocess.run([\"devproc-"
                                                      "unattended\", \"on\"])' | python3", mr), D, "only the owner"),
            ("git stash of the mandate: deny", bash("git stash push --all -- .claude/devproc/UNATTENDED", mr), D,
             "only the owner"),
            ("git add -f of the mandate: deny", bash("git add -f .claude/devproc/UNATTENDED", mr), D, "only the owner"),
            ("a commit message naming the switch passes", bash('git commit -m "use devproc-unattended push"', mrv), N,
             None)):
        cases.append(("hook: unattended: " + label, ev, want, must))

    # item 23: in unattended mode a commit records exactly what a clean verify checked (review round 1: content,
    # not file times; renames, removed folders, staged or untracked files verify did not see as committed)
    changed = verified(mandate_repo())
    write(os.path.join(changed, "w.txt"), "changed\n")
    deleted = verified(mandate_repo())
    os.remove(os.path.join(deleted, "w.txt"))
    renamed = verified(mandate_repo())
    sh("git", "mv", "w.txt", "moved.txt", cwd=renamed)
    folder = mandate_repo()
    commit(folder, "pkg/a.py", "x = 1\n", msg="pkg (item 9)")
    verified(folder)
    shutil.rmtree(os.path.join(folder, "pkg"))
    staged = mandate_repo()  # broken content staged, the work copy put back, verify sees only the work copy
    write(os.path.join(staged, "w.txt"), "broken\n")
    sh("git", "add", "w.txt", cwd=staged)
    write(os.path.join(staged, "w.txt"), "work\n")
    verified(staged)
    untracked = mandate_repo()
    write(os.path.join(untracked, "helper.py"), "x = 1\n")
    verified(untracked)
    assumed = mandate_repo()  # review round 2: bad content staged, the work copy put back, the path flagged
    write(os.path.join(assumed, "w.txt"), "BAD\n")
    sh("git", "add", "w.txt", cwd=assumed)
    write(os.path.join(assumed, "w.txt"), "work\n")
    sh("git", "update-index", "--assume-unchanged", "w.txt", cwd=assumed)
    verified(assumed)
    skipped = mandate_repo()
    sh("git", "update-index", "--skip-worktree", "w.txt", cwd=skipped)
    verified(skipped)
    sparse = mandate_repo()  # review round 3: a sparse checkout leaves skip-worktree paths with no file
    sh("git", "update-index", "--skip-worktree", "w.txt", cwd=sparse)
    os.remove(os.path.join(sparse, "w.txt"))
    verified(sparse)
    odd = os.fsdecode(b"caf\xe9.txt")  # a path name that is not UTF-8
    skipped_odd = mandate_repo()
    commit(skipped_odd, odd, "x = 1\n", msg="odd (item 9)")
    sh("git", "update-index", "--skip-worktree", odd, cwd=skipped_odd)
    verified(skipped_odd)
    helper_gone = mandate_repo()  # verify passed with an untracked helper the commit will not have
    write(os.path.join(helper_gone, "helper.py"), "x = 1\n")
    verified(helper_gone)
    os.remove(os.path.join(helper_gone, "helper.py"))
    allstaged = mandate_repo()
    write(os.path.join(allstaged, "w.txt"), "more work\n")
    sh("git", "add", "w.txt", cwd=allstaged)
    verified(allstaged)
    newer_clean = mandate_repo()  # an older red run whose name sorts last, a newer clean one
    verified(newer_clean, rows=(("test", "1"),), run="verify-zz-after-fix", age=100)
    verified(newer_clean)
    newer_red = mandate_repo()
    verified(newer_red, run="verify-zz-old", age=100)
    verified(newer_red, rows=(("test", "1"),))
    state = verified(mandate_repo())
    write(os.path.join(state, ".claude", "devproc", "tasks", "2026-12-04-item-9-x", "DECISIONS.md"), "later\n")
    am = "git commit -am 'work (item 9)'"
    for label, d, cmd, want, must in (
            ("commit without a verify run: deny", mandate_repo(), am, D, "no verify run"),
            ("commit after a red verify: deny", verified(mandate_repo(), rows=(("test", "1"), ("lint", "-"))), am, D,
             "is not clean: test"),
            ("commit when no check ran: deny", verified(mandate_repo(), rows=(("lint", "-"),)), am, D, "no check ran"),
            ("verify without tree.txt: deny", verified(mandate_repo(), tree=False), am, D, "has no tree.txt"),
            ("a change after the verify: deny", changed, am, D, "files changed after"),
            ("a deletion after the verify: deny", deleted, am, D, "files changed after"),
            ("a git mv after the verify: deny", renamed, am, D, "files changed after"),
            ("a folder removed after the verify: deny", folder, am, D, "files changed after"),
            ("staged content verify did not see: deny", staged, "git commit -m 'work (item 9)'", D, "not staged"),
            ("an untracked file verify saw: deny", untracked, am, D, "helper.py is untracked"),
            ("an untracked file: the owner question is not auto-taken", untracked, am, D,
             "asks in unattended mode too (it is not auto-taken), and never edit .git/info/exclude yourself"),
            ("an untracked file verify saw, removed before the commit: deny", helper_gone, am, D,
             "files changed after"),
            ("a commit of some paths only: deny", verified(mandate_repo()), "git commit -m 'w (item 9)' w.txt", D,
             "some paths or hunks only"),
            ("a commit with --pathspec-from-file: deny", verified(mandate_repo()),
             "git commit --pathspec-from-file=list.txt -m 'w (item 9)'", D, "some paths or hunks only"),
            ("a commit with -p: deny", verified(mandate_repo()), "git commit -p -m 'w (item 9)'", D,
             "some paths or hunks only"),
            ("a commit with --interactive: deny", verified(mandate_repo()), "git commit --interactive -m 'w (item 9)'",
             D, "some paths or hunks only"),
            ("assume-unchanged staged content: deny", assumed, am, D, "marked assume-unchanged or skip-worktree"),
            ("skip-worktree with the file present: deny", skipped, am, D, "marked assume-unchanged or skip-worktree"),
            ("skip-worktree, file present, name not UTF-8: deny", skipped_odd, am, D, "Never clear the flag yourself"),
            ("skip-worktree with no file (sparse checkout) passes", sparse, am, N, None),
            ("a commit with --pathspec-from= (short form): deny", verified(mandate_repo()),
             "git commit --pathspec-from=list.txt -m 'w (item 9)'", D, "--pathspec-from may be git's short form"),
            ("a commit with --patc (short form): deny", verified(mandate_repo()), "git commit --patc -m 'w (item 9)'", D,
             "--patc may be git's short form"),
            ("a commit with --interac (short form): deny", verified(mandate_repo()),
             "git commit --interac -m 'w (item 9)'", D, "--interac may be git's short form"),
            ("git merge: deny", verified(mandate_repo()), "git merge elsewhere", D, "`git merge`"),
            ("git merge --abort passes", mandate_repo(), "git merge --abort", N, None),
            ("git commit-tree: deny", verified(mandate_repo()), "git commit-tree HEAD^{tree} -m x", D,
             "`git commit-tree`"),
            ("git commit --dry-run passes", mandate_repo(), "git commit --dry-run -am x", N, None),
            ("the run written last counts, not the name sorted last (clean)", newer_clean, am, N, None),
            ("the run written last counts, not the name sorted last (red)", newer_red, am, D, "is not clean"),
            ("devproc state written after the verify passes", state, am, N, None),
            ("everything staged, plain commit passes", allstaged, "git commit -m 'work (item 9)'", N, None),
            ("commit after a clean, current verify passes", verified(mandate_repo()), am, N, None),
            ("step-gated task: commit without a verify passes", mandate_repo(mandate=None), am, N, None),
            ("closed task: the no-task ask, not the gate", mandate_repo(status="closed 2026-12-04T10:00:00+07:00 at abc"),
             am, A, "no open task")):
        cases.append(("hook: unattended commit: " + label, bash(cmd, d), want, must))

    # item 25 / 27 (0.2.16): the switch files AUTONOMOUS and PAUSED, protected like UNATTENDED
    def auto_repo(task="2026-12-04-item-9-x", status="open", for_task=None):
        d = mandate_repo(task=task, status=status, mandate=None)
        write(os.path.join(d, ".claude", "devproc", "AUTONOMOUS"),
              json.dumps({"task": for_task or task, "by": "test", "at": "2026-12-05T10:00:00+07:00"}))
        return d
    # the switch files and the command's subcommands (D-05, D-10, D-11)
    pp = auto_repo()
    for label, ev, want, must in (
            ("Write AUTONOMOUS: deny", {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": pp, "tool_input": {
                "file_path": os.path.join(pp, ".claude", "devproc", "AUTONOMOUS"), "content": "{}"}}, D, "only the owner"),
            ("rm PAUSED: deny", bash("rm .claude/devproc/PAUSED", pp), D, "only the owner"),
            ("mv AUTONOMOUS: deny", bash("mv .claude/devproc/AUTONOMOUS /var/tmp/x", pp), D, "only the owner"),
            ("cat AUTONOMOUS passes", bash("cat .claude/devproc/AUTONOMOUS", pp), N, None),
            ("devproc pause passes", sw("devproc pause 'a red test'", pp), N, None),
            ("devproc status passes", sw("devproc status", pp), N, None),
            ("devproc gate passes (item 43)", sw("devproc gate 'commit 1a2b: verify clean'", pp), N, None),
            ("devproc gates (another subcommand): deny", sw("devproc gates x", pp), D, "only the owner"),
            ("devproc on: deny", sw("devproc on", pp), D, "only the owner"),
            ("devproc --hook: deny", sw("devproc --hook", pp), D, "only the owner"),
            ("python -m unattended --hook: deny", sw("PYTHONPATH=plugin/scripts python3 -m unattended --hook", pp), D,
             "only the owner"),
            ("python -munattended --hook: deny", sw("python3 -Imunattended --hook", pp), D, "only the owner"),
            ("python -m unattended status passes", sw("python3 -m unattended status", pp), N, None),
            ("devproc-unattended status (old name) passes", sw("devproc-unattended status", pp), N, None),
            ("devproc push asks, naming the target", sw("devproc push", mr), A, "push the branch item-9-x"),
            ("a tracker post under a devproc path is no switch run", bash(
                "python3 -I .claude/devproc/dist/0.2.15/plugin/scripts/tracker.py post 3 f.md", pp), A,
             "publishes to the tracker")):
        cases.append(("hook: modes: " + label, ev, want, must))

    # item 35 (D-01): CURRENT is not written, moved or removed while the task it names is not closed
    def wr(d, rel, tool="Write"):
        return {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": d,
                "tool_input": {"file_path": os.path.join(d, rel), "content": "x\n"}}
    cu_open = task_repo("t1\n", "open")
    cu_parked = task_repo("t1\n", "parked 2026-12-05: waiting")
    cu_closed = task_repo("t1\n", "closed 2026-12-05T10:00:00+07:00 at abc")
    cu_none = task_repo()
    cu_nostatus = task_repo("t1\n", "")
    cu_link = task_repo("t1\n", "open")
    os.symlink(os.path.join(".claude", "devproc", "CURRENT"), os.path.join(cu_link, "link.txt"))
    cur = ".claude/devproc/CURRENT"
    for label, ev, want, must in (
            ("Write CURRENT, task open: deny", wr(cu_open, cur), D, "one task at a time"),
            ("Edit CURRENT, task parked: deny", wr(cu_parked, cur, "Edit"), D, "which is parked"),
            ("Write CURRENT, no Status line (open): deny", wr(cu_nostatus, cur), D, "which is open"),
            ("Write CURRENT, task closed passes", wr(cu_closed, cur), N, None),
            ("Write CURRENT, no CURRENT yet passes", wr(cu_none, cur), N, None),
            ("Write through a symlink to CURRENT: deny", wr(cu_link, "link.txt"), D, "one task at a time"),
            ("Write a CURRENT file elsewhere passes", wr(cu_open, "docs/CURRENT"), N, None),
            ("echo into CURRENT, task open: deny", bash("echo t2 > .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("printf into CURRENT, task closed passes", bash("printf '%s\\n' t2 > .claude/devproc/CURRENT", cu_closed),
             N, None),
            ("rm CURRENT, task open: deny", bash("rm .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("mv CURRENT, task parked: deny", bash("mv .claude/devproc/CURRENT /var/tmp/x", cu_parked), D,
             "one task at a time"),
            ("tee into CURRENT: deny", bash("echo t2 | tee .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("cd, then into CURRENT: deny", bash("cd .claude/devproc && echo t2 > CURRENT", cu_open), D,
             "one task at a time"),
            ("python -c into CURRENT: deny", bash("python3 -c \"open('.claude/devproc/CURRENT','w').write('t2')\"",
                                                  cu_open), D, "one task at a time"),
            ("python heredoc into CURRENT: deny", bash("python3 - <<'EOF'\nopen('.claude/devproc/CURRENT','w')"
                                                       ".write('t2')\nEOF", cu_open), D, "one task at a time"),
            ("cat CURRENT passes", bash("cat .claude/devproc/CURRENT", cu_open), N, None),
            ("grep -e naming CURRENT passes", bash("grep -n -e devproc/CURRENT docs/notes.md", cu_open), N, None),
            ("reading CURRENT inside a path passes", bash(
                "grep -n Status .claude/devproc/tasks/$(cat .claude/devproc/CURRENT)/TASK.md", cu_open), N, None),
            ("git log of CURRENT passes", bash("git log -- .claude/devproc/CURRENT", cu_open), N, None),
            # review round 1 (S-1): spellings that hide the name
            ("quotes inside the name: deny", bash("echo t2 > .claude/devproc/CUR''RENT", cu_open), D, "one task at a time"),
            ("cd, quotes inside the name: deny", bash("cd .claude/devproc && echo t2 > CUR\"RENT\"", cu_open), D,
             "one task at a time"),
            ("$PWD/ path: deny", bash("echo t2 > $PWD/.claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("$(echo path) as the target: deny", bash("cp notes.md $(echo .claude/devproc/CURRENT)", cu_open), D,
             "one task at a time"),
            ("backtick echo as the target: deny", bash("cp notes.md `echo .claude/devproc/CURRENT`", cu_open), D,
             "devproc ("),
            # a brace or glob right in the folder could also name a switch file: the switch-file deny comes first
            ("brace expansion: deny", bash("mv .claude/devproc/CURRENT{,.bak}", cu_open), D, "devproc ("),
            ("a glob for the name: deny", bash("echo t2 > .claude/devproc/CURRE?T", cu_open), D, "devproc ("),
            ("a commit message naming CURRENT passes", bash(
                "git commit -m 'guard: refuse writes to .claude/devproc/CURRENT'", cu_open), N, None),
            ("a glob deeper in the folder passes", bash("grep -n Status .claude/devproc/tasks/*/TASK.md", cu_open), N,
             None),
            # review round 2: a substitution inside the name, quotes or a glob for the folder; reads that are fine
            ("$( ) inside the name: deny", bash("echo t2 > .claude/devproc/$(printf CUR)RENT", cu_open), D, "devproc ("),
            ("quotes inside the folder name: deny", bash("echo t2 > .claude/dev\"\"proc/CURRENT", cu_open), D,
             "one task at a time"),
            ("a glob for the folder: deny", bash("echo t2 > .claude/dev*/CURRENT", cu_open), D, "one task at a time"),
            ("read < CURRENT passes", bash("read T < .claude/devproc/CURRENT", cu_open), N, None),
            ("cat >& CURRENT: deny", bash("cat notes.md >& .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("cat 1<> CURRENT: deny", bash("cat notes.md 1<>.claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("test -f CURRENT passes", bash("test -f .claude/devproc/CURRENT && echo yes", cu_open), N, None),
            ("[ -s CURRENT ] passes", bash("[ -s .claude/devproc/CURRENT ] && echo yes", cu_open), N, None),
            ("a for loop over task files passes", bash(
                "cd .claude/devproc/tasks/t1 && for f in run/*.meta; do head -3 \"$f\"; done", cu_open), N, None),
            ("a glob copied out of a run folder passes", bash("cp *.out /var/tmp/", os.path.join(
                cu_open, ".claude", "devproc", "tasks", "t1")), N, None),
            ("cd into a task folder, a glob copied out, passes", bash(
                "cd .claude/devproc/tasks/t1 && cp *.out /var/tmp/", cu_open), N, None),
            ("quotes in both folder and name: deny", bash("echo t2 > .claude/dev\"\"proc/CUR''RENT", cu_open), D,
             "one task at a time")):
        cases.append(("hook: current: " + label, ev, want, must))

    # item 36 (D-01): plain reads of CURRENT pass; once the close click wrote the CLOSED record, only the record frees
    # CURRENT (a project with no record yet reads the Status line); the record is protected like the switch files
    def recorded(status, record):
        d = task_repo("t1\n", status)
        if record is not None:
            write(os.path.join(d, ".claude", "devproc", "CLOSED"), record)
        return d
    closed_line = "closed 2026-12-16T10:00:00+07:00 at abc"
    cr_in = recorded(closed_line, json.dumps({"t1": {"at": "x", "head": "y"}}))
    cr_edit = recorded(closed_line, json.dumps({"t0": {"at": "x", "head": "y"}}))
    cr_bad = recorded(closed_line, "not json")
    cr_reopened = recorded("open", json.dumps({"t1": {"at": "x", "head": "y"}}))
    cr_link = recorded(closed_line, None)
    write(os.path.join(cr_link, "outside.json"), json.dumps({"t1": {"at": "x", "head": "y"}}))
    os.symlink(os.path.join(cr_link, "outside.json"), os.path.join(cr_link, ".claude", "devproc", "CLOSED"))
    for label, ev, want, must in (
            # S-2 (D-05): sed is no reader: `sed -n "$p"` with p='w …' empties the file (review round 2)
            ("sed -n 1p: deny (S-2, D-05)", bash("sed -n 1p .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("S-2: sed -n \"$p\" with a w script in p: deny", bash(
                "p='w .claude/devproc/CURRENT'; sed -n \"$p\" .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("S-2: sed -n \"$p\" alone: deny", bash("sed -n \"$p\" .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("head -1 CURRENT passes", bash("head -1 .claude/devproc/CURRENT", cu_open), N, None),
            ("$(< CURRENT) running a command: deny", bash(
                "T=$(< .claude/devproc/CURRENT truncate -s0 .claude/devproc/CURRENT)", cu_open), D, "one task at a time"),
            ("sed -i: deny", bash("sed -i s/t1/t2/ .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("sed -i 1p (a print script, in place): deny", bash("sed -i 1p .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("sed -i.bak: deny", bash("sed -i.bak s/t1/t2/ .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("sed --in-place: deny", bash("sed --in-place s/t1/t2/ .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("sed -n with a w script: deny", bash("sed -n 'w /var/tmp/x' .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("sed -e 1p -e s///: deny", bash("sed -e 1p -e s/t1/t2/ .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("sed -f a script file: deny", bash("sed -f edit.sed .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            # S-1 (D-02): awk is no reader: gawk's @include "inplace" and @load write from a program that looks like one
            ("awk 'NR==1': deny (S-1, D-02)", bash("awk 'NR==1' .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("S-1: gawk @include \"inplace\": deny", bash(
                "gawk '@include \"inplace\"; {print \"t2\"}' .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("S-1: awk @include \"inplace\": deny", bash(
                "awk '@include \"inplace\"; {print \"t2\"}' .claude/devproc/CURRENT", cu_open), D, "one task at a time"),
            ("S-1: gawk -vx=1 @include: deny", bash(
                "gawk -vx=1 '@include \"inplace\";{print \"t2\"}' .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("S-1: gawk @load rwarray: deny", bash(
                "gawk '@load \"rwarray\"; BEGIN{writea(\".claude/devproc/CURRENT\", a)}' .claude/devproc/CURRENT",
                cu_open), D, "one task at a time"),
            ("S-1: gawk @include a file: deny", bash("gawk '@include \"/var/tmp/evil\"' .claude/devproc/CURRENT",
                                                      cu_open), D, "one task at a time"),
            ("sed -n with an e script: deny", bash("sed -n '1e id' .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("awk print > file: deny", bash("awk '{print > \"x\"}' .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("awk system(): deny", bash("awk '{system(\"rm x\")}' .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("awk -f a program file: deny", bash("awk -f p.awk .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("gawk -i inplace: deny", bash("gawk -i inplace '{print}' .claude/devproc/CURRENT", cu_open), D,
             "one task at a time"),
            ("T=$(< CURRENT) passes", bash("T=$(< .claude/devproc/CURRENT); echo $T", cu_open), N, None),
            ("record names the task: CURRENT written passes", bash("echo t2 > .claude/devproc/CURRENT", cr_in), N, None),
            ("record without the task, Status closed by an edit: deny", bash("echo t2 > .claude/devproc/CURRENT",
                                                                             cr_edit), D, "not by the owner's click"),
            ("record names the task, Status set back to open (reopened): deny", bash(
                "echo t2 > .claude/devproc/CURRENT", cr_reopened), D, "one task at a time"),
            ("record not readable: deny", bash("echo t2 > .claude/devproc/CURRENT", cr_bad), D, "cannot be read"),
            ("record is a link: deny", bash("echo t2 > .claude/devproc/CURRENT", cr_link), D, "cannot be read"),
            ("no record yet, Status closed passes (older devproc)", bash("echo t2 > .claude/devproc/CURRENT",
                                                                         cu_closed), N, None),
            ("Write CLOSED: deny", wr(cu_open, ".claude/devproc/CLOSED"), D, "only the owner"),
            ("echo into CLOSED: deny", bash("echo '{}' > .claude/devproc/CLOSED", cu_open), D, "only the owner"),
            ("rm CLOSED: deny", bash("rm .claude/devproc/CLOSED", cr_in), D, "only the owner"),
            ("cp into a glob for CLOSED: deny", bash("cp x.json .claude/devproc/CLOS?D", cu_open), D, "devproc ("),
            ("cat CLOSED passes", bash("cat .claude/devproc/CLOSED", cr_in), N, None)):
        cases.append(("hook: close record: " + label, ev, want, must))

    # review round 1 (S-1): the switch and pass files named through a substitution, a brace, a variable or a glob
    sp = auto_repo()
    for label, cmd, want in (
            ("cp into $(echo POSTPASS): deny", "cp forged.json $(echo .claude/devproc/POSTPASS)", D),
            ("cp into $(printf PUSHPASS): deny", "cp forged.json $(printf %s .claude/devproc/PUSHPASS)", D),
            ("install into $(echo AUTONOMOUS): deny", "install -m644 forged.json $(echo .claude/devproc/AUTONOMOUS)", D),
            ("echo into a backtick echo: deny", "echo '{}' > `echo .claude/devproc/AUTONOMOUS`", D),
            ("cp into a quoted $(echo …): deny", "cp forged.json \"$(echo .claude/devproc/PUSHPASS)\"", D),
            ("cp into a brace: deny", "cp forged.json .claude/devproc/{AUTO,}NOMOUS", D),
            ("cp into a variable name: deny", "F=AUTONOMOUS; cp forged.json .claude/devproc/$F", D),
            ("rm of a glob in the folder: deny", "rm .claude/devproc/*", D),
            # review round 2
            ("$(printf …) inside the name: deny", "printf '{}' > .claude/devproc/$(printf PUSH)PASS", D),
            ("cp to $( ) inside the name: deny", "cp forged.json .claude/devproc/$(printf POST)PASS", D),
            ("backticks inside the name: deny", "cp forged.json .claude/devproc/AUTO`true`NOMOUS", D),
            ("quotes inside the folder name: deny", "cp forged.json .claude/dev\"\"proc/PUSHPASS", D),
            ("a glob for the folder: deny", "cp forged.json .claude/*/PUSHPASS", D),
            ("cat < AUTONOMOUS passes", "cat < .claude/devproc/AUTONOMOUS", N),
            ("cat AUTONOMOUS inside a for loop passes", "for i in 1; do cat .claude/devproc/AUTONOMOUS; done", N),
            # review round 3: every redirect with `>` writes
            ("cat >& PUSHPASS: deny", "cat forged.json >& .claude/devproc/PUSHPASS", D),
            ("cat 1<> AUTONOMOUS: deny", "cat forged.json 1<>.claude/devproc/AUTONOMOUS", D),
            ("echo &>> POSTPASS: deny", "echo '{}' &>> .claude/devproc/POSTPASS", D),
            ("quotes in both folder and name: deny", "cp forged.json .claude/dev\"\"proc/PUSH''PASS", D),
            ("ls of a glob in the folder passes", "ls .claude/devproc/*", N),
            ("cat of a task file through $(cat CURRENT) passes",
             "cat .claude/devproc/tasks/$(cat .claude/devproc/CURRENT)/TASK.md", N)):
        cases.append(("hook: modes: " + label, bash(cmd, sp), want, "only the owner" if want == D else None))

    # item 25 (0.2.17): the owner's Push click. The pass is written by the real hook (unattended.py --hook) from a
    # click event, as in a session; the guard under test must let exactly that one plain push through, once.
    hook_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin", "scripts", "unattended.py")

    def rev(d, ref):
        return subprocess.run(["git", "rev-parse", ref], cwd=d, capture_output=True, text=True, env=ENV).stdout.strip()

    def clicked(refs=("item-9-x",), remote="origin", picked="Push (devproc)", d=None):
        d = d or mandate_repo(mandate=None)
        line = "devproc push: %s %s" % (remote, " ".join("%s=%s" % (r, rev(d, r)) for r in refs))
        q = {"question": "Push the work?\n" + line, "header": "Push",
             "options": [{"label": "Push (devproc)", "description": "x"}, {"label": "Not yet", "description": "y"}]}
        ev = {"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
              "tool_input": {"questions": [q]}, "tool_response": {"questions": [q], "answers": {q["question"]: picked}}}
        r = subprocess.run([sys.executable, "-I", hook_py, "--hook"], input=json.dumps(ev), capture_output=True,
                           text=True, env=ENV, cwd=d)
        assert os.path.isfile(os.path.join(d, ".claude", "devproc", "PUSHPASS")), r.stdout + r.stderr
        return d
    pdp = lambda d, *p: os.path.join(d, ".claude", "devproc", *p)  # noqa: E731
    pa = clicked()
    pf = clicked()
    pc = clicked()
    commit(pc, "w2.txt", "more\n", msg="more (item 9)")
    pu = clicked()
    sh("git", "remote", "set-url", "--push", "origin", os.path.join(tmp, "elsewhere.git"), cwd=pu)
    pg = clicked()
    sh("git", "config", "core.sshCommand", "ssh -v", cwd=pg)

    def edit_pass(d, **kw):
        with open(pdp(d, "PUSHPASS")) as f:
            p = json.load(f)
        p.update(kw)
        write(pdp(d, "PUSHPASS"), json.dumps(p))
        return d
    pe = edit_pass(clicked(), expires=1)
    pel = edit_pass(clicked(), expires=1)
    os.chmod(pdp(pel, ""), 0o555)  # the stale burn cannot delete it: the guard's own check must still refuse
    pt = clicked()
    pt_other = "2026-12-05-item-10-y"
    write(pdp(pt, "tasks", pt_other, "TASK.md"), "# Task: t\n- Status: open\n")
    write(pdp(pt, "CURRENT"), pt_other + "\n")
    os.chmod(pdp(pt, ""), 0o555)
    # review round 1, S1: writable folders, so only the task check (not a failed delete) can make these ask
    ptw = clicked()
    write(pdp(ptw, "tasks", pt_other, "TASK.md"), "# Task: t\n- Status: open\n")
    write(pdp(ptw, "CURRENT"), pt_other + "\n")
    ptc = clicked()
    write(pdp(ptc, "tasks", "2026-12-04-item-9-x", "TASK.md"),
          "# Task: t\n- Status: closed 2026-12-05T10:00:00+07:00 at abc\n")
    pch = clicked()
    pr_ = mandate_repo(mandate=None)
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=pr_, capture_output=True, text=True,
                         env=ENV).stdout.strip()
    sh("git", "remote", "add", "backup", url, cwd=pr_)  # before the click: only the remote name differs
    clicked(d=pr_)
    ptag = mandate_repo(mandate=None)
    sh("git", "tag", "-a", "-m", "t", "v9", cwd=ptag)
    clicked(refs=("item-9-x", "v9"), d=ptag)
    pleak = mandate_repo(mandate=None, leak=True)
    clicked(d=pleak)
    pscan = clicked()
    write(pdp(pscan, "config.json"), json.dumps({"commands": {}, "leakPatterns": {"bad": "("}}))
    plink = clicked()
    os.rename(pdp(plink, "PUSHPASS"), pdp(plink, "pass.json"))
    os.symlink("pass.json", pdp(plink, "PUSHPASS"))
    pamb = clicked()
    sh("git", "tag", "item-9-x", cwd=pamb)  # a tag with the branch's name after the click: the ref is ambiguous
    pcopy_src = clicked()  # the same commit, remote and pass in another clone of the same origin
    pcopy = os.path.join(tmp, "pcopy")
    sh("git", "clone", "-q", url, pcopy)
    sh("git", "fetch", "-q", pcopy_src, "item-9-x:item-9-x", cwd=pcopy)
    sh("git", "switch", "-q", "item-9-x", cwd=pcopy)
    shutil.copytree(pdp(pcopy_src, ""), pdp(pcopy, ""))
    for label, ev, want, must in (
            ("the clicked push: allow", bash("git push origin item-9-x", pa), "allow", "Push click"),
            ("the same push again asks (one use)", bash("git push origin item-9-x", pa), A, "explicit go"),
            ("--force with a pass asks", bash("git push --force origin item-9-x", pf), A, "explicit go"),
            ("the plain push after that still allowed", bash("git push origin item-9-x", pf), "allow", "Push click"),
            ("a commit after the click asks", bash("git push origin item-9-x", pc), A, "explicit go"),
            ("push URL changed after the click asks", bash("git push origin item-9-x", pu), A, "explicit go"),
            ("git config changed after the click asks", bash("git push origin item-9-x", pg), A, "explicit go"),
            ("an expired pass asks", bash("git push origin item-9-x", pe), A, "explicit go"),
            ("an expired pass the burn cannot delete asks", bash("git push origin item-9-x", pel), A, "explicit go"),
            ("another task's pass asks", bash("git push origin item-9-x", pt), A, "explicit go"),
            ("S1 another task's pass, writable folder, asks", bash("git push origin item-9-x", ptw), A, "explicit go"),
            ("S1 a closed task's pass, writable folder, asks", bash("git push origin item-9-x", ptc), A, "explicit go"),
            ("a chained push asks", bash("git push origin item-9-x && echo ok", pch), A, "explicit go"),
            ("another remote with the same URL asks", bash("git push backup item-9-x", pr_), A, "explicit go"),
            ("branch and annotated tag clicked: allow", bash("git push origin item-9-x v9", ptag), "allow", "Push click"),
            ("a leak hit still denies", bash("git push origin item-9-x", pleak), D, "push blocked"),
            ("leak scan not run: asks", bash("git push origin item-9-x", pscan), A, "could NOT run"),
            ("a symlinked pass asks", bash("git push origin item-9-x", plink), A, "explicit go"),
            ("a branch name that is also a tag now asks", bash("git push origin item-9-x", pamb), A, "explicit go"),
            ("a pass copied into another clone asks", bash("git push origin item-9-x", pcopy), A, "explicit go"),
            ("Write PUSHPASS: deny", {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": pa, "tool_input": {
                "file_path": pdp(pa, "PUSHPASS"), "content": "{}"}}, D, "only the owner"),
            ("echo into PUSHPASS: deny", bash("echo '{}' > .claude/devproc/PUSHPASS", pa), D, "only the owner"),
            ("cat PUSHPASS passes", bash("cat .claude/devproc/PUSHPASS", pa), N, None)):
        cases.append(("hook: push click: " + label, ev, want, must))

    # item 35: commit + push in one Push click: the pass names the staged tree and the branch's commit at the click
    def cp_clicked():
        d = mandate_repo(mandate=None)
        write(os.path.join(d, "new.txt"), "new\n")
        sh("git", "add", "new.txt", cwd=d)
        tree = subprocess.run(["git", "write-tree"], cwd=d, capture_output=True, text=True, env=ENV).stdout.strip()
        line = "devproc commit+push: origin item-9-x tree=%s parent=%s" % (tree, rev(d, "item-9-x"))
        q = {"question": "Commit and push?\n" + line, "header": "Push",
             "options": [{"label": "Push (devproc)", "description": "x"}, {"label": "Not yet", "description": "y"}]}
        ev = {"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
              "tool_input": {"questions": [q]}, "tool_response": {"questions": [q], "answers": {q["question"]: "Push (devproc)"}}}
        r = subprocess.run([sys.executable, "-I", hook_py, "--hook"], input=json.dumps(ev), capture_output=True,
                           text=True, env=ENV, cwd=d)
        assert os.path.isfile(pdp(d, "PUSHPASS")), r.stdout + r.stderr
        return d
    ca = cp_clicked()
    sh("git", "commit", "-q", "-m", "new (item 9)", cwd=ca)
    cb = cp_clicked()
    sh("git", "commit", "-q", "-m", "new (item 9)", cwd=cb)
    sh("git", "commit", "-q", "--allow-empty", "-m", "again (item 9)", cwd=cb)
    cc = cp_clicked()
    write(os.path.join(cc, "more.txt"), "more\n")
    sh("git", "add", "more.txt", cwd=cc)
    sh("git", "commit", "-q", "-m", "new and more (item 9)", cwd=cc)
    cd_ = cp_clicked()
    ce = cp_clicked()
    sh("git", "commit", "-q", "-m", "new (item 9)", cwd=ce)
    for label, ev, want, must in (
            ("the commit made, another branch pushed, asks", bash("git push origin main", ce), A, "explicit go"),
            ("the clicked commit, then its push: allow", bash("git push origin item-9-x", ca), "allow", "Push click"),
            ("two commits after the click asks", bash("git push origin item-9-x", cb), A, "explicit go"),
            ("more staged into the commit asks", bash("git push origin item-9-x", cc), A, "explicit go"),
            ("no commit made yet asks", bash("git push origin item-9-x", cd_), A, "explicit go")):
        cases.append(("hook: commit+push click: " + label, ev, want, must))

    # item 49: the commit+push click names the tag (made on the new commit, pushed with the branch) and the release
    # notes' sha256 (one `gh release create <tag> --verify-tag --notes-file <file>`): one click for a release
    notes_body = "Release notes for v9.9.9.\n"

    hook_notes = {}

    def cpt_clicked(notes=False, tag=True, before=None, body=None, in_run=False):
        body = body or notes_body
        d = mandate_repo(mandate=None)
        own_origin = d + ".origin.git"  # its own remote: the tag v9.9.9 of one case is not another's
        sh("git", "init", "-q", "--bare", own_origin)
        sh("git", "remote", "set-url", "origin", own_origin, cwd=d)
        if before:
            sh("git", *before, cwd=d)  # git's state at the click
        write(os.path.join(d, "notes.md"), body)
        write(os.path.join(d, "new.txt"), "new\n")
        sh("git", "add", "new.txt", cwd=d)
        tree = subprocess.run(["git", "write-tree"], cwd=d, capture_output=True, text=True, env=ENV).stdout.strip()
        line = "devproc commit+push: origin item-9-x tree=%s parent=%s%s%s" % (
            tree, rev(d, "item-9-x"), " tag=v9.9.9" if tag else "",
            " notes=" + hashlib.sha256(body.encode()).hexdigest() if notes else "")
        if in_run:  # item 51 (D-01): 12-character ids, the notes named in the task's run/ folder
            with open(pdp(d, "CURRENT")) as f:
                run_dir = pdp(d, "tasks", f.read().strip(), "run")
            os.makedirs(run_dir)
            write(os.path.join(run_dir, "notes-9.9.9.md"), body)
            line = "devproc commit+push: origin item-9-x tree=%s parent=%s tag=v9.9.9 notes=run/notes-9.9.9.md" % (
                tree[:12], rev(d, "item-9-x")[:12])
        q = {"question": "Commit, tag, push and release?\n" + line, "header": "Push",
             "options": [{"label": "Push (devproc)", "description": "x"}, {"label": "Not yet", "description": "y"}]}
        ev = {"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
              "tool_input": {"questions": [q]}, "tool_response": {"questions": [q], "answers": {q["question"]: "Push (devproc)"}}}
        r = subprocess.run([sys.executable, "-I", hook_py, "--hook"], input=json.dumps(ev), capture_output=True,
                           text=True, env=ENV, cwd=d)
        assert os.path.isfile(pdp(d, "PUSHPASS")), r.stdout + r.stderr
        assert os.path.isfile(pdp(d, "RELEASEPASS")) == notes, r.stdout + r.stderr
        hook_notes[d] = r.stdout
        sh("git", "commit", "-q", "-m", "new (item 9)", cwd=d)
        return d

    def note_cmd(d, start):
        """item 51 (review round 1): the command the hook's note names, its FILE replaced by the path the note
        gives; a note without them gives a command that asks (a red case, no crash)."""
        m = re.search(r"`(%s[^`]*)` \(FILE: ([^,)]+)[,)]" % re.escape(start), hook_notes.get(d, ""))
        return (re.sub(r"(?<= )FILE(?= |$)", lambda _: m.group(2), m.group(1)) if m
                else "echo no command in the hook's note")

    def tagged(d, *extra, push=True):
        sh("git", "tag", *(extra or ("-a", "-m", "v9.9.9", "v9.9.9")), cwd=d)
        if push:  # as the clicked push did: the release reads the remote's tag
            sh("git", "push", "-q", "origin", "refs/tags/" + (extra[-1] if extra and extra[-1] != "HEAD~1" else "v9.9.9"),
               cwd=d)
        return d

    def edit_pass(d, **kw):
        with open(pdp(d, "RELEASEPASS")) as f:
            write(pdp(d, "RELEASEPASS"), json.dumps(dict(json.load(f), **kw)))
        return d
    ta = tagged(cpt_clicked())
    tb = tagged(cpt_clicked(), "v9.9.9")  # lightweight
    tc = tagged(cpt_clicked(), "-a", "-m", "v9.9.9", "v9.9.9", "HEAD~1")  # on the parent, not the new commit
    td = tagged(cpt_clicked())
    te = tagged(tagged(cpt_clicked()), "-a", "-m", "v9.9.8", "v9.9.8")  # the clicked tag, and another one
    tx = tagged(cpt_clicked(tag=False))  # a click without a tag: a tag in the push is one ref too many
    rel = "gh release create v9.9.9 --verify-tag --notes-file notes.md"
    ra = tagged(cpt_clicked(notes=True))
    rb = tagged(cpt_clicked(notes=True))
    write(os.path.join(rb, "notes.md"), notes_body + "One more line.\n")  # the notes changed after the click
    rc_ = tagged(cpt_clicked(notes=True), "v9.9.9")  # lightweight
    rd = tagged(tagged(cpt_clicked(notes=True)), "-a", "-m", "v9.9.8", "v9.9.8")  # and another tag, pushed too
    rf = tagged(cpt_clicked())  # a click without notes
    rg = tagged(cpt_clicked(notes=True))
    sh("git", "config", "core.sshCommand", "ssh -v", cwd=rg)  # git's config changed after the click
    rh = cpt_clicked(notes=True)
    sh("git", "commit", "-q", "--allow-empty", "-m", "again (item 9)", cwd=rh)
    tagged(rh)  # the tag on a second commit, not the clicked one
    ri = edit_pass(tagged(cpt_clicked(notes=True)), expires=1)  # expired
    # review round 1: S-1 (one line only), S3 (gh's repo surely the pushed remote, with this tag), S4 (no symlink)
    rn, rq = tagged(cpt_clicked(notes=True)), tagged(cpt_clicked(notes=True))
    rk = tagged(cpt_clicked(notes=True), push=False)  # the tag not on the remote
    rl = tagged(cpt_clicked(notes=True))
    sh("git", "tag", "-f", "-a", "-m", "another v9.9.9", "v9.9.9", cwd=rl)  # the remote has another tag object
    ru = tagged(cpt_clicked(notes=True, before=("remote", "add", "upstream", tmp + "/elsewhere.git")))
    rv = tagged(cpt_clicked(notes=True, before=("config", "remote.origin.gh-resolved", "base")))
    rw = tagged(cpt_clicked(notes=True))
    rs = tagged(cpt_clicked(notes=True))
    os.rename(os.path.join(rs, "notes.md"), os.path.join(rs, "real.md"))
    os.symlink("real.md", os.path.join(rs, "notes.md"))  # the same bytes, through a symlink
    rsub = tagged(cpt_clicked(notes=True))
    os.makedirs(os.path.join(rsub, "sub"))
    rln = tagged(cpt_clicked(notes=True))
    os.rename(pdp(rln, "RELEASEPASS"), pdp(rln, "release.json"))
    os.symlink("release.json", pdp(rln, "RELEASEPASS"))
    rr = edit_pass(tagged(cpt_clicked(notes=True)), repo=tmp + "/elsewhere.git")
    # review round 2: a nested ref ls-remote also matches; stdin as the notes file; a file the scan reads only in part
    rnest = tagged(cpt_clicked(notes=True), push=False)
    sh("git", "push", "-q", "origin", "refs/tags/v9.9.9:refs/tags/a/refs/tags/v9.9.9", cwd=rnest)
    rdash = tagged(cpt_clicked(notes=True))
    shutil.copyfile(os.path.join(rdash, "notes.md"), os.path.join(rdash, "-"))  # the clicked bytes, named "-"
    rdash2 = tagged(cpt_clicked(notes=True))  # review round 3: a name gh may read as an option, scanned as a file
    shutil.copyfile(os.path.join(rdash2, "notes.md"), os.path.join(rdash2, "-notes.md"))
    rbig = tagged(cpt_clicked(notes=True, body=notes_body + "x" * (2 * 1024 * 1024) + "\n"))  # clicked, over 2 MiB
    rrun = tagged(cpt_clicked(notes=True, in_run=True))  # item 51: the release command as the hook's note gives it
    for label, ev, want, must in (
            ("an expired release pass asks", bash(rel, ri), A, "explicit go"),
            ("the commit and its tag, pushed together: allow", bash("git push origin item-9-x v9.9.9", ta), "allow",
             "Push click"),
            ("a lightweight tag asks", bash("git push origin item-9-x v9.9.9", tb), A, "explicit go"),
            ("a tag on the parent asks", bash("git push origin item-9-x v9.9.9", tc), A, "explicit go"),
            ("the branch alone, without the clicked tag, asks", bash("git push origin item-9-x", td), A, "explicit go"),
            ("another tag name asks", bash("git push origin item-9-x v9.9.8", te), A, "explicit go"),
            ("a tag the click did not name asks", bash("git push origin item-9-x v9.9.9", tx), A, "explicit go"),
            ("the clicked release: allow", bash(rel, ra), "allow", "GitHub release approved"),
            ("51: short ids and notes=run/<file>, the note's own command: allow",
             bash(note_cmd(rrun, "gh release create"), rrun), "allow", "GitHub release approved"),
            ("the same release again asks (one use)", bash(rel, ra), A, "explicit go"),
            ("notes changed after the click: the release asks", bash(rel, rb), A, "explicit go"),
            ("a lightweight tag: the release asks", bash(rel, rc_), A, "explicit go"),
            ("a release with a title added asks", bash(rel + " --title v9.9.9", rd), A, "explicit go"),
            ("another tag's release asks", bash(rel.replace("v9.9.9", "v9.9.8"), rd), A, "explicit go"),
            ("a click without notes: the release asks", bash(rel, rf), A, "explicit go"),
            ("git config changed after the click: the release asks", bash(rel, rg), A, "explicit go"),
            ("a tag on another commit: the release asks", bash(rel, rh), A, "explicit go"),
            ("S-1: the release split over two lines asks", bash(rel.replace(" --verify-tag", "\n--verify-tag"), rn), A,
             "explicit go"),
            ("S-1: a quoted notes file asks", bash(rel.replace("notes.md", "'notes.md'"), rq), A, "explicit go"),
            ("the tag not on the remote asks", bash(rel, rk), A, "explicit go"),
            ("another tag object on the remote asks", bash(rel, rl), A, "explicit go"),
            ("a second remote (gh may pick it) asks", bash(rel, ru), A, "explicit go"),
            ("gh's own repo choice in git's config asks", bash(rel, rv), A, "explicit go"),
            ("GH_REPO set asks", dict(bash(rel, rw), _env=dict(ENV, GH_REPO="someone/else")), A, "explicit go"),
            ("a symlinked notes file asks", bash(rel, rs), A, "explicit go"),
            ("run from a subfolder asks", bash(rel.replace("notes.md", "../notes.md"), os.path.join(rsub, "sub")), A,
             "explicit go"),
            ("a symlinked release pass asks", bash(rel, rln), A, "explicit go"),
            ("a pass for another repo asks", bash(rel, rr), A, "explicit go"),
            ("only a nested ref on the remote with this tag asks", bash(rel, rnest), A, "explicit go"),
            ("the notes file - (gh reads stdin) asks", bash(rel.replace("notes.md", "-"), rdash), A, None),
            ("a notes file named -notes.md asks", bash(rel.replace("notes.md", "-notes.md"), rdash2), A, "explicit go"),
            ("a notes file over 2 MiB asks", bash(rel, rbig), A, "explicit go"),
            ("Write RELEASEPASS: deny", {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": rd, "tool_input": {
                "file_path": pdp(rd, "RELEASEPASS"), "content": "{}"}}, D, "only the owner"),
            ("echo into RELEASEPASS: deny", bash("echo '{}' > .claude/devproc/RELEASEPASS", rd), D, "only the owner"),
            ("rm RELEASEPASS: deny", bash("rm .claude/devproc/RELEASEPASS", rd), D, "only the owner")):
        cases.append(("hook: commit+tag+push+release click: " + label, ev, want, must))

    # item 35: the owner's Post click. The pass is written by the real hook from a click event; the guard under test
    # must let exactly that one tracker post through, once (tracker.py next to the guard, as in the plugin)
    tracker_py = os.path.join(os.path.dirname(os.path.abspath(GUARD)), "tracker.py")
    if not os.path.isfile(tracker_py):  # item 45: a guard outside the plugin (tests/mutant_noop.py) has none beside it;
        # without this the setup crashed and "selftest on mutant_noop.py exits 1" proved nothing
        tracker_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin", "scripts", "tracker.py")

    def sha(path):
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def posted(item="32", picked="Post (devproc)", d=None, items=None):
        d = d or mandate_repo(mandate=None)
        write(os.path.join(d, "close.md"), "Closed at abc123.\n")
        lines = "\n".join("devproc post: %s sha256=%s" % (i, sha(os.path.join(d, "close.md"))) for i in (items or [item]))
        q = {"question": "Post the close note?\n" + lines,
             "header": "Post", "options": [{"label": "Post (devproc)", "description": "x"},
                                            {"label": "Not yet", "description": "y"}]}
        ev = {"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d,
              "tool_input": {"questions": [q]}, "tool_response": {"questions": [q], "answers": {q["question"]: picked}}}
        r = subprocess.run([sys.executable, "-I", hook_py, "--hook"], input=json.dumps(ev), capture_output=True,
                           text=True, env=ENV, cwd=d)
        assert os.path.isfile(pdp(d, "POSTPASS")), r.stdout + r.stderr
        return d

    def posted_in_run():
        """item 51 (review round 1): the Post line names the close file in the task's run/ folder; the guard gets the
        command the hook's note gives, its tracker.py the one beside the guard under test."""
        d = mandate_repo(mandate=None)
        with open(pdp(d, "CURRENT")) as f:
            close = pdp(d, "tasks", f.read().strip(), "run", "close-1", "close.md")
        os.makedirs(os.path.dirname(close))
        write(close, "Closed at abc123.\n")
        q = {"question": "Post the close note?\ndevproc post: 32 file=run/close-1/close.md", "header": "Post",
             "options": [{"label": "Post (devproc)", "description": "x"}, {"label": "Not yet", "description": "y"}]}
        ev = {"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "cwd": d, "tool_input": {"questions": [q]},
              "tool_response": {"questions": [q], "answers": {q["question"]: "Post (devproc)"}}}
        r = subprocess.run([sys.executable, "-I", hook_py, "--hook"], input=json.dumps(ev), capture_output=True,
                           text=True, env=ENV, cwd=d)
        hook_notes[d] = r.stdout
        return d, re.sub(r"^python3 -I \S+", lambda _: "python3 -I " + tracker_py, note_cmd(d, "python3 -I "))

    def post_cmd(d, item="32", f="close.md", tr=None, extra=""):
        return "python3 -I %s post %s %s --sha256 %s%s" % (tr or tracker_py, item, f, sha(os.path.join(d, "close.md")),
                                                         extra)
    qa = posted()
    qrun, qrun_cmd = posted_in_run()
    qi = posted()
    qf = posted()
    write(os.path.join(qf, "close.md"), "Closed at abc123, edited after the click.\n")
    qf2 = posted()  # the file changed, and the command names the clicked sha: the file's own hash must refuse it
    qf2_sha = sha(os.path.join(qf2, "close.md"))
    write(os.path.join(qf2, "close.md"), "Closed at abc123, edited after the click.\n")
    qc = posted()
    write(pdp(qc, "config.json"), json.dumps({"commands": {}, "tracker": {"kind": "none"}}))
    qx = posted()
    qo = posted()
    other_tracker = os.path.join(qo, "tracker.py")
    shutil.copyfile(tracker_py, other_tracker)
    qe = posted()
    with open(pdp(qe, "POSTPASS")) as fh:
        pp_ = json.load(fh)
    write(pdp(qe, "POSTPASS"), json.dumps(dict(pp_, expires=1)))
    ql = posted()
    os.rename(pdp(ql, "POSTPASS"), pdp(ql, "post.json"))
    os.symlink("post.json", pdp(ql, "POSTPASS"))
    qt = posted()
    write(pdp(qt, "tasks", "2026-12-05-item-10-y", "TASK.md"), "# Task: t\n- Status: open\n")
    write(pdp(qt, "CURRENT"), "2026-12-05-item-10-y\n")
    qs = posted()
    os.makedirs(os.path.join(qs, "sub"))
    qn = mandate_repo(mandate=None)
    write(os.path.join(qn, "close.md"), "Closed at abc123.\n")
    qp1, qp2, qp3, qp4, qp5, qw, qnl = posted(), posted(), posted(), posted(), posted(), posted(), posted()
    # items 36 + 42 (D-01): one click, several posts; --done only for an item the click set Done; the close click
    # closes the task at once and its own post pass stays for its posts; a pass written before 0.2.39 still works
    qm = posted(items=["32", "33"], picked="Post and close (devproc)")

    def pass_edit(d, **change):
        with open(pdp(d, "POSTPASS")) as f:
            p = json.load(f)
        p.update(change)
        write(pdp(d, "POSTPASS"), json.dumps(p))
    qd, qd_no, qd_plain = posted(), posted(), posted()
    for d_, done_ in ((qd, True), (qd_no, False), (qd_plain, True)):
        pass_edit(d_, posts=[{"id": "32", "sha256": sha(os.path.join(d_, "close.md")), "done": done_}])
    qcl = posted(picked="Post and close (devproc)")
    qcl_gone = posted(picked="Post and close (devproc)")
    write(pdp(qcl_gone, "CLOSED"), json.dumps({"2026-12-01-older": {"at": "x", "head": "y"}}))
    qold = posted()
    with open(pdp(qold, "POSTPASS")) as f:
        old_ = json.load(f)
    old_.update(id="32", sha256=old_["posts"][0]["sha256"])
    del old_["posts"], old_["closes"]
    write(pdp(qold, "POSTPASS"), json.dumps(old_))
    shutil.copyfile(os.path.join(qp4, "close.md"), os.path.join(qp4, "`id`"))  # same content, a name bash expands
    shutil.copyfile(os.path.join(qp5, "close.md"), os.path.join(qp5, "$(touch PWNED)"))
    for label, ev, want, must in (
            ("the clicked post: allow", bash(post_cmd(qa), qa), "allow", "Post click"),
            ("51: file=run/<path>, the note's own command: allow", bash(qrun_cmd, qrun), "allow", "Post click"),
            ("the same post again asks (one use)", bash(post_cmd(qa), qa), A, "publishes to the tracker"),
            ("another item asks", bash(post_cmd(qi, item="33"), qi), A, "publishes to the tracker"),
            ("the file changed after the click asks", bash(post_cmd(qf), qf), A, "publishes to the tracker"),
            ("the file changed, the clicked sha named, asks", bash(
                "python3 -I %s post 32 close.md --sha256 %s" % (tracker_py, qf2_sha), qf2), A, "publishes to the tracker"),
            ("the config changed after the click asks", bash(post_cmd(qc), qc), A, "publishes to the tracker"),
            ("a chained post asks", bash(post_cmd(qx, extra=" && echo ok"), qx), A, "publishes to the tracker"),
            ("one extra plain word asks", bash(post_cmd(qw, extra=" extra"), qw), A, "publishes to the tracker"),
            ("another tracker.py asks", bash(post_cmd(qo, tr=other_tracker), qo), A, "publishes to the tracker"),
            ("an expired pass asks", bash(post_cmd(qe), qe), A, "publishes to the tracker"),
            ("a symlinked pass asks", bash(post_cmd(ql), ql), A, "publishes to the tracker"),
            ("another task's pass asks", bash(post_cmd(qt), qt), A, "publishes to the tracker"),
            ("run from a subfolder asks", bash(post_cmd(qs, f="../close.md"), os.path.join(qs, "sub")), A,
             "publishes to the tracker"),
            ("no pass asks", bash(post_cmd(qn), qn), A, "publishes to the tracker"),
            # review round 1 (S-1): only `python3 -I` with plain words
            ("another python3 asks", bash(post_cmd(qp1).replace("python3 -I", "/tmp/evil/python3 -I", 1), qp1), A,
             "publishes to the tracker"),
            ("./python3 asks", bash(post_cmd(qp2).replace("python3 -I", "./python3", 1), qp2), A,
             "publishes to the tracker"),
            ("python3 without -I asks", bash(post_cmd(qp3).replace("python3 -I", "python3", 1), qp3), A,
             "publishes to the tracker"),
            ("a backtick file name asks", bash(post_cmd(qp4, f="`id`"), qp4), A, "publishes to the tracker"),
            ("a $( ) file name asks", bash(post_cmd(qp5, f="\"$(touch PWNED)\""), qp5), A, "publishes to the tracker"),
            # item 49, security finding S-1: the shell ends a command at a newline, so the post without --sha256 ran
            ("S-1: the post split over two lines asks", bash(post_cmd(qnl).replace(" --sha256", "\n--sha256"), qnl), A,
             "publishes to the tracker"),
            ("Write POSTPASS: deny", {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": qn, "tool_input": {
                "file_path": pdp(qn, "POSTPASS"), "content": "{}"}}, D, "only the owner"),
            ("echo into POSTPASS: deny", bash("echo '{}' > .claude/devproc/POSTPASS", qn), D, "only the owner"),
            ("cat POSTPASS passes", bash("cat .claude/devproc/POSTPASS", qn), N, None),
            ("42: two items, the first: allow", bash(post_cmd(qm), qm), "allow", "for item 32"),
            ("42: two items, the second: allow", bash(post_cmd(qm, item="33"), qm), "allow", "for item 33"),
            ("42: two items, the first again asks", bash(post_cmd(qm), qm), A, "publishes to the tracker"),
            ("42: --done for an item set Done: allow", bash(post_cmd(qd, extra=" --done"), qd), "allow", "and Done"),
            ("42: --done for an item not set Done asks", bash(post_cmd(qd_no, extra=" --done"), qd_no), A,
             "publishes to the tracker"),
            ("42: no --done for an item set Done asks", bash(post_cmd(qd_plain), qd_plain), A,
             "publishes to the tracker"),
            ("36: the close click's post after the close: allow", bash(post_cmd(qcl), qcl), "allow", "Post click"),
            ("36: a closing pass whose task the record lacks asks", bash(post_cmd(qcl_gone), qcl_gone), A,
             "publishes to the tracker"),
            ("a pass written before 0.2.39 (one id): allow", bash(post_cmd(qold), qold), "allow", "Post click")):
        cases.append(("hook: post click: " + label, ev, want, must))

    # origin moved or given a second push URL after switch-on, a copied .claude in another repo
    moved = mandate_repo()
    sh("git", "remote", "set-url", "origin", os.path.join(tmp, "elsewhere.git"), cwd=moved)
    twourl = mandate_repo()
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=twourl, capture_output=True, text=True,
                         env=ENV).stdout.strip()
    sh("git", "config", "--add", "remote.origin.pushurl", url, cwd=twourl)
    sh("git", "config", "--add", "remote.origin.pushurl", os.path.join(tmp, "elsewhere.git"), cwd=twourl)
    forked = mandate_repo()
    sh("git", "remote", "add", "upstream", os.path.join(tmp, "elsewhere.git"), cwd=forked)
    src = mandate_repo()
    other = mandate_repo()
    shutil.rmtree(os.path.join(other, ".claude"))
    shutil.copytree(os.path.join(src, ".claude"), os.path.join(other, ".claude"))
    for label, d, want, must in (
            ("origin URL changed after switch-on: push asks", moved, A, "no valid unattended mandate"),
            ("a second push URL: push asks", twourl, A, "no valid unattended mandate"),
            ("a second remote: the push ask", forked, A, "push the branch item-9-x"),
            ("a .claude copied into another repo: push asks", other, A, "no valid unattended mandate")):
        cases.append(("hook: unattended: " + label, sw("devproc-unattended push", d), want, must))
    for label, tool, rel, want in (
            ("Write tool on the mandate: deny", "Write", ".claude/devproc/UNATTENDED", D),
            ("Edit tool on the mandate: deny", "Edit", ".claude/devproc/UNATTENDED", D),
            ("Write tool on a temp mandate: deny", "Write", ".claude/devproc/UNATTENDED.tmp", D),
            ("Write tool elsewhere passes", "Write", "notes.md", N)):
        cases.append(("hook: unattended: " + label, {"tool_name": tool, "tool_input": {
            "file_path": os.path.join(mr, rel), "content": "x"}, "cwd": mr}, want, "only the owner" if want == D else None))

    # a stale mandate (its task closed, parked or no longer in CURRENT) is deleted at the next hook call, so
    # setting the task back to open does not bring it back (live finding F-1)
    def revived(away, tool="Bash", worktree=False):
        d = mandate_repo()
        dp = os.path.join(d, ".claude", "devproc")
        tm = os.path.join(dp, "tasks", "2026-12-04-item-9-x", "TASK.md")
        cwd = d
        if worktree:  # devproc lives in the main checkout; the work happens in a linked worktree
            sh("git", "switch", "-q", "-c", "elsewhere", cwd=d)
            cwd = d + "-wt"
            sh("git", "worktree", "add", "-q", cwd, "item-9-x", cwd=d)
        if away == "closed":
            write(tm, "# Task: t\n- Status: closed 2026-12-04T10:00:00+07:00 at abc\n")
        elif away == "parked":
            write(tm, "# Task: t\n- Status: parked 2026-12-04: x\n")
        elif away == "current":  # another open task
            write(os.path.join(dp, "tasks", "2026-12-04-other", "TASK.md"), "# Task: o\n- Status: open\n")
            write(os.path.join(dp, "CURRENT"), "2026-12-04-other\n")
        elif away == "branch":
            sh("git", "switch", "-q", "-c", "side", cwd=d)
        if tool == "Bash":
            run_guard(bash("git status", cwd))
        else:
            run_guard({"tool_name": tool, "tool_input": {"file_path": tm, "content": "x"}, "cwd": cwd})
        write(tm, "# Task: t\n- Status: open\n")
        write(os.path.join(dp, "CURRENT"), "2026-12-04-item-9-x\n")
        if away == "branch":
            sh("git", "switch", "-q", "item-9-x", cwd=d)
        return cwd
    for label, d, want, must in (
            ("closed, then open again: push asks", revived("closed"), A, "no valid unattended mandate"),
            ("parked, then open again: push asks", revived("parked"), A, "no valid unattended mandate"),
            ("another task in CURRENT, then back: push asks", revived("current"), A, "no valid unattended mandate"),
            ("closed seen by an Edit call, then open: push asks", revived("closed", tool="Edit"), A, "no valid unattended mandate"),
            ("worktree, closed, then open: push asks", revived("closed", worktree=True), A, "no valid unattended mandate"),
            # item 48: the mandate read from a linked worktree by the guard under test (revived's own guard call
            # is a saved setup's under tests/guard-mutants.py, D-01): its push URL (the test's bare remote) is
            # named, which only the mandate file in the main checkout holds
            ("worktree, open: mandate found from the worktree", revived(None, worktree=True), A,
             "push the branch item-9-x to " + tmp),
            ("off the branch and back: mandate kept", revived("branch"), A, "push the branch item-9-x")):
        cases.append(("hook: unattended: " + label, sw("devproc-unattended push", d), want, must))

    # a linked worktree: devproc lives in its main checkout
    for label, main, want, must in (
            ("worktree, main has no task: commit asks", task_repo(), A, "no open task"),
            ("worktree, main has an open task: commit passes", task_repo("t1\n", "open"), N, None)):
        wt = main + "-wt"
        sh("git", "worktree", "add", "-q", "-b", os.path.basename(wt), wt, cwd=main)
        cases.append(("hook: " + label, bash("git commit -m ok", wt), want, must))
    return cases


def privacy_cli(tmp, pushed, untracked):
    """(label, args, exit wanted, stdin) for the CLI scans of P8b."""
    t = os.path.join(tmp, "post.md")
    write(t, "Closed at abc123.\nSee " + SESS_URL + "\nby " + EMAIL + "\n")
    ok = os.path.join(tmp, "post-ok.md")
    write(ok, "Closed at abc123. Checks green.\n")
    b = make_repo(tmp, "pvbin", os.path.join(tmp, "remote.git"))
    with open(os.path.join(b, "x.bin"), "wb") as f:
        f.write(b"\x00\x00")
    sha256 = os.path.join(tmp, "sha256repo")  # review round 2: the empty tree has another id there
    os.makedirs(sha256)
    subprocess.run(["git", "init", "-q", "--object-format=sha256"], cwd=sha256, env=ENV, check=True,
                   capture_output=True)
    write(os.path.join(sha256, "a.txt"), "x\n")
    # item 43 (D-02): the times in DECISIONS.md come from `date -Iseconds`, never typed. D-03: a task made from
    # 0.2.23's template (date column "date-time") is checked from the top of Gates; an older task (column "date")
    # from its first Gates line in 0.2.23's form on, and its rows not at all. Each red case names the problem it must
    # report, so a case red for another reason (a crash, the by-hand rule) does not count.
    col = "date-time (`date -Iseconds`)"
    head = ("# Decisions: t\n\n## Expected changes\nx\n\n| what | change | reason | approved by | " + col + " |\n"
            "|---|---|---|---|---|\n%s\n## Rulings\n\n### D-01 (2026-12-07): x\n\n## Gates\nOne line per gate.\n%s")
    good_row = "| a | b | c | owner | 2026-12-07T10:49:01+07:00 |\n| a | b | c | owner | (no time recorded) |\n"
    old_row = "| a | b | c | owner | 2026-12-06 |\n"
    # an older task's lines from before 0.2.23 (typed, no time): not checked
    old_gates = "- 2026-12-06 typed\n- (no time recorded) Unit 1: \"Run\"\n- 2026-12-07T10:49:21+07:00 Next: \"Go\"\n"
    new_line = ("- 2026-12-07T10:50:00+07:00 Next: \"Go\" (asked: Go?; the owner's answer, recorded by the hook)\n")
    pause_line = ("- 2026-12-07T10:53:00+07:00 paused by the agent (was autonomous): x (written by the agent: devproc "
                  "pause)\n")
    pre = new_line
    mk = " (written by the agent: devproc gate)\n"
    bad = "- 2026-12-06T18:07:xx Mode"
    notime, hand, rowmsg = "without a full date-time", "written by hand", "Expected-changes row's date"
    badmsg = "18:07:xx Mode"  # that line itself is reported
    filler = ("- 2026-12-07T10:49:21+07:00 Unit" + mk) * 60
    old_task = ("old table", "old task, hand after new", "old task, paused first")  # their column says "date"
    decs = {"good": (good_row, pre + "- 2026-12-07T10:51:00+07:00 commit 1a2b" + mk, ""),
            # review round 3: a new task is checked from its first Gates line, before any click line; a list line
            # in another form is red; an amend counts only as a whole, timed, marked Gates line
            "hand line first": (good_row, "- 2026-12-07T10:49:21+07:00 Unit 2: auto-taken go\n" + pre, hand),
            "star line": (good_row, pre + "* 2026-12-07T10:49:21+07:00 x" + mk, "not in the `- ` form"),
            # review round 4: any other non-blank line in Gates is red too; a hook marker must end the line
            "numbered line": (good_row, pre + "1. 2026-12-07 Commit: go\n", "not in the `- ` form"),
            "plain line": (good_row, pre + "2026-12-07 Commit: go\n", "not in the `- ` form"),
            "quoted line": (good_row, pre + "> - 2026-12-07 Commit: go\n", "not in the `- ` form"),
            "table line": (good_row, pre + "| 2026-12-07 | Commit | go |\n", "not in the `- ` form"),
            "hook marker inside": (good_row, pre + "- 2026-12-07T10:50:00+07:00 Commit: \"go\" (recorded by the hook) "
                                   "extra\n", hand),
            "old task, hand after new": (good_row, old_gates + new_line + "- 2026-12-07T10:50:00+07:00 Next\n", hand),
            "old task, paused first": (good_row, old_gates + pause_line + "- 2026-12-07T10:54:00+07:00 Next\n", hand),
            "amend outside Gates": (good_row, pre + bad + mk + "\n## Notes\n- 2026-12-07T10:52:00+07:00 amends line "
                                    "{BAD}: x" + mk, badmsg),
            "amend without a time": (good_row, pre + bad + mk + "- amends line {BAD}: x" + mk, badmsg),
            "amend mentioned": (good_row, pre + bad + mk + "- 2026-12-07T10:52:00+07:00 commit; amends line {BAD}: x"
                                + mk, badmsg),
            "amend span 50": (good_row, pre + filler + bad + mk + "- 2026-12-07T10:52:00+07:00 amends lines "
                              "{A50}-{BAD}: x" + mk, ""),
            "amend span 51": (good_row, pre + filler + bad + mk + "- 2026-12-07T10:52:00+07:00 amends lines "
                              "{A51}-{BAD}: x" + mk, badmsg),
            "partial": (good_row, pre + bad + mk, notime),
            "date only": (good_row, pre + "- 2026-12-06 amended" + mk, notime),
            "no offset": (good_row, pre + "- 2026-12-07T10:49:21 Next" + mk, notime),
            "future": (good_row, pre + "- 2099-01-01T00:00:00+07:00 Next" + mk, "a time in the future"),
            "not a date": (good_row, pre + "- 2026-13-45T10:49:21+07:00 Next" + mk, "not a real date-time"),
            "hand after new": (good_row, pre + "- 2026-12-07T10:50:00+07:00 Next: \"Go\"\n", hand),
            "no time after new": (good_row, pre + "- (no time recorded) Next" + mk, notime),
            "row date only": (good_row + old_row, pre, rowmsg),
            "row typed": (good_row + "| a | b | c | owner | 10:43 |\n", pre, rowmsg),
            "old table": (good_row + old_row, old_gates + new_line, ""),  # column "date": D-03
            # review round 1: an amend line accounts for a bad one; the date column by its name; an escaped pipe
            "amended": (good_row + old_row, pre + bad + "\n- 2026-12-07T10:52:00+07:00 amends line {ROW}: typed" + mk
                        + "- 2026-12-07T10:52:01+07:00 amends lines {BAD}-{BAD}: typed" + mk, ""),
            "amend by hand": (good_row, pre + bad + mk + "- 2026-12-07T10:52:00+07:00 amends line {BAD}: x\n", badmsg),
            "pipe in a cell": ("| a \\| b | c | d | owner | 2026-12-07T10:49:01+07:00 |\n", pre, ""),
            "column after date": (None, pre, ""),
            "column after date, typed": (good_row + old_row, pre, rowmsg),
            # review round 2: `devproc pause` writes its own marked line; an amend names only earlier lines, at
            # most 50 in one range
            "paused after new": (good_row, pre + pause_line, ""),
            "amend forward": (good_row, pre + "- 2026-12-07T10:52:00+07:00 amends line {BAD}: x" + mk + bad + mk,
                              badmsg),
            "amend self": (good_row, pre + "- 2026-12-06 amends line {SELF}: x" + mk, notime)}
    for k, (rows, gates, _) in decs.items():
        text = head % (rows or good_row, gates)
        if k.startswith("column after date"):  # a table whose date column is not the last one
            text = text.replace("| approved by | %s |" % col, "| approved by | %s | note |" % col).replace(
                "|---|---|---|---|---|", "|---|---|---|---|---|---|").replace(
                "| owner | 2026-12-07T10:49:01+07:00 |", "| owner | 2026-12-07T10:49:01+07:00 | 2026 |").replace(
                "| owner | (no time recorded) |", "| owner | (no time recorded) | x |").replace(
                "| owner | 2026-12-06 |", "| owner | 2026-12-06 | 2026-12-07T10:49:01+07:00 |")
        if k in old_task:
            text = text.replace(col, "date")
        ls = text.splitlines()  # the amend lines name the lines they account for, by number (append-only file)
        if "{ROW}" in text:
            text = text.replace("{ROW}", str(1 + next(i for i, ln in enumerate(ls) if ln.endswith("| 2026-12-06 |"))))
        if "{BAD}" in text:
            at = 1 + next(i for i, ln in enumerate(ls) if ln.startswith(bad))
            text = text.replace("{BAD}", str(at)).replace("{A50}", str(at - 49)).replace("{A51}", str(at - 50))
        if "{SELF}" in text:
            text = text.replace("{SELF}", str(1 + next(i for i, ln in enumerate(ls) if "{SELF}" in ln)))
        write(os.path.join(tmp, "decisions", k.replace(" ", "-") + ".md"), text)
    dcases = [("decision times: %s" % k, ["--check-decisions", os.path.join(tmp, "decisions", k.replace(" ", "-")
                                                                            + ".md")], (1 if need else 0, need), None)
              for k, (_, _, need) in decs.items()]
    # A-040 (item 33): a ruling with a full time that quotes a click the hook recorded later is red (the click
    # `new_line` records "Go" at 10:50:00); one after it, one quoting no click, one with a date only or amended is not
    early = "a ruling timed before the owner's click"
    rulings = {"ruling before its click": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Go\".", early),
               "ruling answer line before": ("### D-02 (2026-12-07T10:49:00+07:00): x\n- Options: a\n"
                                             "- Answer (quoted): \"Go\"", early),
               "ruling after its click": ("- D-02 (2026-12-07T10:50:30+07:00): x. Owner's answer: \"Go\".", ""),
               "ruling at its click": ("- D-02 (2026-12-07T10:50:00+07:00): x. Owner's answer: \"Go\".", ""),
               "ruling quoting no click": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Stop\".", ""),
               "ruling date only": ("### D-02 (2026-12-07): x\n- Answer (quoted): \"Go\"", ""),
               "ruling before, amended": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Go\".", ""),
               # review round 5: the other forms tasks use; an answer from the next entry or from a question's text
               # is not the ruling's; a click of the label before the ruling is enough, a later one too
               "ruling time outside brackets": ("- D-02 2026-12-07T10:49:00+07:00 (topic): \"Go\"", early),
               "ruling Owner form": ("- D-02 (2026-12-07T10:49:00+07:00) Topic. Asked: x? Owner: \"Go\".", early),
               "ruling next entry's answer": ("- D-02 (2026-12-07T10:49:00+07:00): x, no answer quoted\n"
                                              "- D-03 (2026-12-07): y. Owner's answer: \"Go\".", ""),
               "ruling indented answer": ("- D-02 (2026-12-07T10:49:00+07:00): x\n  Owner's answer: \"Go\".", early),
               # review round 6: a line under a "- " head that is not indented is not the ruling's
               "ruling, unindented line after": ("- D-02 (2026-12-07T10:49:00+07:00): x, no answer quoted\n"
                                                 "Owner's answer: \"Go\".", ""),
               "ruling, click text in a question": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Stop\".",
                                                     ""),
               "ruling between two clicks": ("- D-02 (2026-12-07T10:51:00+07:00): x. Owner's answer: \"Go\".", ""),
               # item 52 (0.2.40): `amends D-nn` names the ruling by id, so a row inserted above it later still
               # holds; another id, a shorter id or a line by hand does not count; the hint names the id
               "ruling before, hint names its id": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Go\".",
                                                    "write `devproc gate \"amends D-02: <the time"),
               "ruling before, amended by id": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Go\".", ""),
               "ruling before, amended by id, row inserted": ("### D-02 (2026-12-07T10:49:00+07:00): x\n- Options: a\n"
                                                              "- Answer (quoted): \"Go\"", ""),
               "ruling before, amend of another id": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Go\".",
                                                      early),
               "ruling before, amend of a shorter id": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: "
                                                        "\"Go\".", early),
               "ruling before, amend by id by hand": ("- D-02 (2026-12-07T10:49:00+07:00): x. Owner's answer: \"Go\".",
                                                      early)}
    amend_ids = {"ruling before, amended by id": "D-02", "ruling before, amended by id, row inserted": "D-02",
                 "ruling before, amend of another id": "D-03", "ruling before, amend of a shorter id": "D-0"}
    for k, (ruling, need) in rulings.items():
        text = (head % (good_row, pre)).replace("## Rulings\n\n", "## Rulings\n\n" + ruling + "\n", 1)
        if k.endswith("in a question"):  # a later click whose question quotes "Stop" (" as its label would be
            text += ("- 2026-12-07T10:55:00+07:00 Next: \"Go on\" (asked: Earlier: \"Stop\" (typed), go on?; the "
                     "owner's answer, recorded by the hook)\n")
        if k.endswith("two clicks"):  # the same label again, after the ruling
            text += "- 2026-12-07T10:59:00+07:00 Next: \"Go\" (asked: Go again?; the owner's answer, recorded by the hook)\n"
        if k.endswith("amended"):
            at = 1 + next(i for i, ln in enumerate(text.splitlines()) if ln.startswith("- D-02"))
            text += "- 2026-12-07T10:52:00+07:00 amends line %d: answered at 10:50%s" % (at, mk)
        if k in amend_ids:
            text += "- 2026-12-07T10:52:00+07:00 amends %s: answered at 10:50%s" % (amend_ids[k], mk)
        if k.endswith("by hand"):  # no `devproc gate` marker
            text += "- 2026-12-07T10:52:00+07:00 amends D-02: answered at 10:50\n"
        if k.endswith("row inserted"):  # an Expected-changes row added later, above the ruling and the amend
            text = text.replace("|---|---|---|---|---|\n", "|---|---|---|---|---|\n"
                                "| a | b | c | owner | 2026-12-07T10:49:02+07:00 |\n", 1)
        write(os.path.join(tmp, "decisions", k.replace(" ", "-").replace(",", "") + ".md"), text)
        dcases.append(("decision times: %s" % k, ["--check-decisions", os.path.join(
            tmp, "decisions", k.replace(" ", "-").replace(",", "") + ".md")], (1 if need else 0, need), None))
    write(os.path.join(tmp, "decisions", "no-gates.md"), "# Decisions: t\n\n## Rulings\n\n- 2026-12-06 x\n")
    dcases.append(("decision times: no Gates section", ["--check-decisions", os.path.join(tmp, "decisions",
                                                                                         "no-gates.md")], 0, None))
    dcases.append(("decision times: missing file", ["--check-decisions", os.path.join(tmp, "nope.md")], 2, None))
    return dcases + spacing_cli(tmp) + [("scan-text hit", ["--scan-text", t], 1, None),
            ("scan-text clean", ["--scan-text", ok], 0, None),
            ("scan-text stdin", ["--scan-text", "-"], 1, "owner " + PRIV + "\n"),
            ("scan-text missing file", ["--scan-text", os.path.join(tmp, "nope")], 2, None),
            ("scan-history sees pushed", ["--scan-history", pushed], 1, None),
            ("scan-unpushed skips pushed", ["--scan-unpushed", pushed], 0, None),
            ("scan-worktree binary", ["--scan-worktree", b], 1, None),
            ("tree-state of a repo", ["--tree-state", b], 0, None),
            ("tree-state of a SHA-256 repo with no commit", ["--tree-state", sha256], 0, None),
            ("tree-state outside a repo: could not run", ["--tree-state", os.path.join(tmp, "nope")], 2, None)]


SPACING_BASE = "x = 1\nmoved = [\n    1,\n]\ndef f():\n    return 2\ny = 3\nz = 4\n"


def spacing_cli(tmp):
    """Item 59 (D-01 to D-03, A-046): `--check-spacing DIR [DECISIONS.md]`. A line of `git diff HEAD` that changed
    only inside its spacing is red (exit 1, the file and the new line number named); indentation or trailing
    spacing alone, a real change, a line moved to another hunk and devproc's own state are not; an Expected-changes
    row naming the file whose change cell starts with "spacing" lets it through. Review round 1: the user's
    diff.interHunkContext, a staged rename, two files, quoted and odd file names, a tab. Each red case names what
    it must report, so a crash does not count."""
    base = os.path.join(tmp, "spacing")

    def repo(name, new=None, stage=False, files=None, config=None, commit=True, tracked=None, mv=None):
        d = os.path.join(base, name)
        os.makedirs(d)
        sh("git", "init", "-q", cwd=d)
        for k, v in (config or {}).items():
            sh("git", "config", k, v, cwd=d)
        first = dict({"b.py": SPACING_BASE, os.path.join(".claude", "devproc", "n.md"): "a = [\n"}, **(tracked or {}))
        for rel, text in first.items():
            write(os.path.join(d, rel), text)
        if commit:
            sh("git", "add", "--", *first, cwd=d)
            sh("git", "commit", "-qm", "base", cwd=d)
        if mv:
            sh("git", "mv", mv[0], mv[1], cwd=d)
        if new is not None:
            write(os.path.join(d, mv[1] if mv else "b.py"), new)
        for rel, text in (files or {}).items():
            write(os.path.join(d, rel), text)
        if stage:
            sh("git", "add", "--", mv[1] if mv else "b.py", *(files or {}), cwd=d)
        return d

    def decisions(name, row, section="Expected changes"):
        p = os.path.join(base, name + ".md")
        write(p, "# Decisions: t\n\n## %s\n\n| what | change | reason | approved by | date-time |\n"
                 "|---|---|---|---|---|\n%s\n\n## Gates\n" % (section, row))
        return p

    silent = os.path.join(tmp, "spacing-silent.sh")  # a diff tool and a textconv filter that print nothing
    write(silent, "#!/bin/sh\nexit 0\n")
    os.chmod(silent, 0o755)
    latin = os.path.join(base, "latin1.md")  # a DECISIONS.md that is not UTF-8
    os.makedirs(base, exist_ok=True)
    with open(latin, "wb") as f:
        f.write(b"# Decisions: t\n\n## Expected changes\n\n| what | change |\n|---|---|\n| b.py | spacing \xe9 |\n")
    inner = SPACING_BASE.replace("moved = [", "moved =[")
    hit = "b.py:2: only its spacing changed"
    allow_row = "| b.py | spacing: `moved =[` kept on purpose | r | owner | x |"
    cases = [
        ("spacing: inner change", [repo("inner", inner)], (1, hit)),
        ("spacing: inner change staged", [repo("staged", inner, stage=True)], (1, hit)),
        ("spacing: line number in a later hunk", [repo("later", SPACING_BASE.replace("y = 3", "y  = 3"))],
         (1, "b.py:7: only its spacing changed")),
        ("spacing: the second line of a hunk", [repo("second", SPACING_BASE.replace("y = 3\nz = 4", "y = 33\nz  = 4"))],
         (1, "b.py:8: only its spacing changed")),
        ("spacing: the user's diff config", [repo("config", inner, config={"diff.noprefix": "true",
                                                                           "color.ui": "always"})], (1, hit)),
        ("spacing: re-indented", [repo("indent", SPACING_BASE.replace("    return 2", "        return 2"))],
         (0, "clean")),
        ("spacing: trailing spaces", [repo("trailing", SPACING_BASE.replace("x = 1\n", "x = 1   \n"))], (0, "clean")),
        ("spacing: a real change", [repo("real", SPACING_BASE.replace("moved = [", "moved = ("))], (0, "clean")),
        ("spacing: a line moved to another hunk", [repo("moved", SPACING_BASE.replace("x = 1\n", "") + "x  = 1\n")],
         (0, "clean")),
        ("spacing: devproc's own state", [repo("own", files={".claude/devproc/n.md": "a =[\n"})], (0, "clean")),
        # review round 1: the user's diff.interHunkContext fuses hunks: line numbers and pairing stay right
        ("spacing: the user's interHunkContext, line number", [repo(
            "ihc", SPACING_BASE.replace("x = 1", "x = 2").replace("y = 3", "y  = 3"),
            config={"diff.interHunkContext": "5"})], (1, "b.py:7: only its spacing changed")),
        ("spacing: the user's interHunkContext, no pairing across hunks", [repo(
            "ihc2", SPACING_BASE.replace("x = 1\nmoved = [\n", "moved = [\nx  = 1\n"),
            config={"diff.interHunkContext": "5"})], (0, "clean")),
        ("spacing: a renamed file, staged", [repo("renamed", inner, stage=True, mv=("b.py", "n2.py"))],
         (1, "n2.py:2: only its spacing changed")),
        ("spacing: two files, the hit in the first", [repo(
            "two", SPACING_BASE.replace("x = 1", "x = 2"), tracked={"a.py": "a = 1\nb = [\nc = 3\n"},
            files={"a.py": "a = 1\nb = [\nc  = 3\n"})], (1, "a.py:3: only its spacing changed")),
        ("spacing: a folder name with a space", [repo("space", tracked={"a b/c.py": SPACING_BASE},
                                                      files={"a b/c.py": inner})],
         (1, "a b/c.py:2: only its spacing changed")),
        ("spacing: a file name git quotes", [repo("quoted", tracked={'q"x.py': SPACING_BASE},
                                                  files={'q"x.py': inner})], (1, 'q"x.py:2: only its spacing changed')),
        ("spacing: a non-ASCII file name", [repo("utf8", tracked={"é.py": SPACING_BASE},
                                                 files={"é.py": inner})],
         (1, "é.py:2: only its spacing changed")),
        ("spacing: a tab inside the line", [repo("tab", SPACING_BASE.replace("x = 1", "x =\t1"))],
         (1, "b.py:1: only its spacing changed")),
        # review round 2: an external diff tool or a textconv filter in the user's config is not used; a newline in
        # a name cannot forge an output line
        ("spacing: the user's external diff tool", [repo("ext", inner, config={"diff.external": silent})],
         (1, hit)),
        ("spacing: the user's textconv filter", [repo("textconv", inner, files={".gitattributes": "*.py diff=empty\n"},
                                                      config={"diff.empty.textconv": silent})], (1, hit)),
        ("spacing: a newline in a file name", [repo("newline", tracked={"n\nl.py": SPACING_BASE},
                                                    files={"n\nl.py": inner})],
         (1, "n\\x0al.py:2: only its spacing changed")),
        ("spacing: no commit yet", [repo("nocommit", commit=False)], (0, "clean")),
        ("spacing: allowed by a row", [repo("allowed", inner), decisions("allow", allow_row)],
         (0, "ALLOW b.py:2:")),
        ("spacing: a row for another file", [repo("other", inner), decisions("other", allow_row.replace(
            "| b.py |", "| sub/b.py |"))], (1, hit)),
        ("spacing: a row without the word", [repo("noword", inner), decisions("noword", allow_row.replace(
            "spacing: ", ""))], (1, hit)),
        ("spacing: a row with an escaped pipe", [repo("pipe", inner), decisions("pipe", allow_row.replace(
            "| b.py |", "| x \\| b.py |"))], (0, "ALLOW b.py:2:")),
        ("spacing: a DECISIONS.md that is not UTF-8", [repo("latin", inner), latin], (2, "could NOT run")),
        ("spacing: a row that only mentions spacing", [repo("mention", inner), decisions("mention", allow_row.replace(
            "spacing: `moved =[` kept on purpose", "new check: red on inner spacing changes"))], (1, hit)),
        ("spacing: a table outside Expected changes", [repo("rulings", inner), decisions(
            "rulings", allow_row, section="Rulings")], (1, hit)),
        ("spacing: not a repo", [os.path.join(tmp, "nope")], (2, "could NOT run")),
        ("spacing: missing DECISIONS.md", [repo("missing", inner), os.path.join(base, "nope.md")],
         (2, "could NOT run")),
    ]
    return [(label, ["--check-spacing"] + args, want, None) for label, args, want in cases]


def main():
    try:
        return run()
    except FailFast:
        tmp = TMP[-1]
        subprocess.run(["chmod", "-R", "u+w", tmp])  # a case makes a devproc folder read-only
        os.chdir(os.path.dirname(tmp))
        subprocess.run(["rm", "-rf", tmp])
        print("selftest: stopped at the first red case (SELFTEST_FAIL_FAST=1)")
        return 1


def run():
    if not GUARD or not os.path.isfile(GUARD):
        print(__doc__)
        return 2
    left = [c for c in DEVPROC_COMMANDS if shutil.which(c, path=ENV["PATH"])]
    if left:
        print("selftest: a devproc command is still on the PATH given to the guard (%s): the PATH cases would "
              "not test what they say" % ", ".join(left))
        return 2
    if (((SETUP_SAVE or SETUP_LOAD) and not SETUP_TMP) or (SETUP_SAVE and SETUP_LOAD)
            or (SETUP_ONLY and not SETUP_SAVE)):
        print("selftest: SELFTEST_SETUP_SAVE and SELFTEST_SETUP_LOAD need SELFTEST_TMP and exclude each other; "
              "SELFTEST_SETUP_ONLY needs SELFTEST_SETUP_SAVE")
        return 2
    if SETUP_TMP:
        tmp = os.path.abspath(SETUP_TMP)
        try:
            os.mkdir(tmp, 0o700)
        except OSError as e:
            print("selftest: SELFTEST_TMP: %s" % e)
            return 2
    else:
        tmp = tempfile.mkdtemp(prefix="devproc-selftest-")
    TMP.append(tmp)
    ENV["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")
    if SETUP_LOAD:
        st = load_setup(tmp)
    else:
        built = time.time()
        st = build_setup(tmp)
        if SETUP_SAVE:
            save_setup(tmp, st, built)
            if SETUP_ONLY:
                subprocess.run(["chmod", "-R", "u+w", tmp])
                os.chdir(os.path.dirname(tmp))
                subprocess.run(["rm", "-rf", tmp])
                print("selftest: setup saved, no case run (SELFTEST_SETUP_ONLY=1)")
                return 0
    return run_cases(tmp, st)


def guard_root_json():
    """The guard's plugin folder (the copy guard-mutants made, or plugin/) as it is written inside a JSON string."""
    return json.dumps(os.path.dirname(os.path.dirname(GUARD)), ensure_ascii=False)[1:-1]


def env_out(st):
    """The case list with each case's environment as its difference from ENV (no copy of the caller's)."""
    cases = []
    for case in st["cases"]:
        ev = case[1]
        if isinstance(ev, dict) and "_env" in ev:
            env = ev["_env"]
            ev = dict(ev, _env={ENV_KEY: {"set": {k: v for k, v in env.items() if ENV.get(k) != v},
                                          "unset": sorted(k for k in ENV if k not in env)}})
            case = (case[0], ev) + tuple(case[2:])
        cases.append(case)
    return dict(st, cases=cases)


def env_in(st):
    """env_out undone, against this run's ENV."""
    for case in st["cases"]:
        ev = case[1]
        if isinstance(ev, dict) and isinstance(ev.get("_env"), dict) and ENV_KEY in ev["_env"]:
            diff = ev["_env"][ENV_KEY]
            env = {k: v for k, v in ENV.items() if k not in diff["unset"]}
            env.update(diff["set"])
            ev["_env"] = env
    return st


def save_setup(tmp, st, built):
    """Item 48: the setup's files and its case list, with the guard's folder replaced by a token; built is the time
    the setup began (its click passes last 10 minutes from then)."""
    raw_root = os.path.dirname(os.path.dirname(GUARD))
    if not raw_root.isascii() or '"' in raw_root or "\\" in raw_root:
        raise RuntimeError("the guard's folder is not plain ASCII without quotes or backslashes: the token cannot "
                           "stand for it in every form")
    os.mkdir(SETUP_SAVE, 0o700)
    files = os.path.join(SETUP_SAVE, "files")
    subprocess.run(["cp", "-a", "--", tmp, files], check=True)
    # a saved file naming the guard's folder would send a loading run to the saving run's guard
    needle = os.path.dirname(os.path.dirname(GUARD)).encode()
    for root, dirs, names in os.walk(files):
        for n in names + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            p = os.path.join(root, n)
            if os.path.islink(p):
                data = os.fsencode(os.readlink(p))
            else:
                with open(p, "rb") as f:
                    data = f.read()
            if needle in data:
                raise RuntimeError("a setup file names the guard's folder: %s" % os.path.relpath(p, files))
    text = json.dumps({"tmp": tmp, "built": built, "state": env_out(st)}, ensure_ascii=False)
    root = guard_root_json()
    text = text.replace(root + "/", GUARD_ROOT_TOKEN + "/").replace(root + '"', GUARD_ROOT_TOKEN + '"')
    if root in text:  # a path that only starts like the guard's folder: it could not be put back right
        raise RuntimeError("the guard's folder is in the setup in a form the token cannot stand for")
    with open(os.path.join(SETUP_SAVE, "setup.json"), "w", encoding="utf-8") as f:
        f.write(text)


def load_setup(tmp):
    """Item 48: restore a saved setup into tmp (the same folder it was built in) and return its case list."""
    with open(os.path.join(SETUP_LOAD, "setup.json"), encoding="utf-8") as f:
        saved = json.loads(f.read().replace(GUARD_ROOT_TOKEN, guard_root_json()))
    if saved["tmp"] != tmp:
        raise RuntimeError("the saved setup was built in %s, not in this SELFTEST_TMP" % saved["tmp"])
    age = time.time() - saved["built"]
    if not 0 <= age <= SETUP_MAX_AGE:  # its click passes would run out during the run: allow cases would go red
        raise RuntimeError("the saved setup is %d s old (at most %d: its click passes last 600 s); build it again"
                           % (age, SETUP_MAX_AGE))
    subprocess.run(["cp", "-a", "--", os.path.join(SETUP_LOAD, "files") + "/.", tmp], check=True)
    os.chdir(os.path.join(tmp, "cwd"))
    return env_in(saved["state"])


def build_setup(tmp):
    """The repos and files the cases run in, and the case list built from them (item 48: guard-mutants saves it once
    and loads it for each planted defect)."""
    # every guard call starts in a folder of this test: an event without a cwd makes the guard look at
    # the folder it was started in, and the caller's may be a live devproc folder (its switch files)
    os.makedirs(os.path.join(tmp, "cwd"))
    os.chdir(os.path.join(tmp, "cwd"))
    write(os.path.join(tmp, "xdg", "devproc", "private-names"), "# test list\n%s\n\n" % PRIV)
    remote = os.path.join(tmp, "remote.git")
    sh("git", "init", "-q", "--bare", remote)
    clean = make_repo(tmp, "clean", remote, unpushed={"a.txt": "hello\n"})
    sh("git", "config", "alias.p", "push", cwd=clean)
    sh("git", "config", "alias.st", "status", cwd=clean)
    leaky = make_repo(tmp, "leaky", remote, unpushed={"cfg.py": "KEY = '%s'\n" % FAKE_KEY})
    pkey = make_repo(tmp, "pkey", remote, unpushed={"id": FAKE_PRIVATE + "\n"})
    custom = make_repo(tmp, "custom", remote, unpushed={"n.md": "host is corp-build-07\n"},
                       config={"leakPatterns": {"local-host": r"\bcorp-build-[0-9]+\b"}})
    ignored = make_repo(tmp, "ignored", remote, unpushed={"fixtures/k.txt": FAKE_KEY + "\n"},
                        config={"leakIgnorePaths": ["fixtures/*"]})
    badcfg = make_repo(tmp, "badcfg", remote, unpushed={"b.txt": "x\n"})
    write(os.path.join(badcfg, ".claude", "devproc", "config.json"), "{not json")
    worktree = make_repo(tmp, "worktree", remote, files={"README": "base\n" + FAKE_KEY + "\n"})
    # commit with a secret already on origin; a second remote "pub" never fetched
    two = make_repo(tmp, "two", remote, unpushed={"s.py": "K = '%s'\n" % FAKE_KEY})
    sh("git", "push", "-q", "origin", "HEAD:refs/heads/two", cwd=two)
    pub = os.path.join(tmp, "pub.git")
    sh("git", "init", "-q", "--bare", pub)
    sh("git", "remote", "add", "pub", pub, cwd=two)
    # secret added only in a merge resolution ("evil merge")
    evil = make_repo(tmp, "evil", remote)
    sh("git", "checkout", "-qb", "side", cwd=evil)
    write(os.path.join(evil, "x.txt"), "x\n"); sh("git", "add", "x.txt", cwd=evil); sh("git", "commit", "-qm", "x", cwd=evil)
    sh("git", "checkout", "-q", "-", cwd=evil)
    write(os.path.join(evil, "y.txt"), "y\n"); sh("git", "add", "y.txt", cwd=evil); sh("git", "commit", "-qm", "y", cwd=evil)
    sh("git", "merge", "-q", "--no-ff", "--no-commit", "side", cwd=evil)
    write(os.path.join(evil, "README"), "base\n" + FAKE_KEY + "\n"); sh("git", "add", "README", cwd=evil)
    sh("git", "commit", "-qm", "merge", cwd=evil)
    pat = make_repo(tmp, "pat", remote, unpushed={"t.txt": FAKE_PAT + "\n"})
    asia = make_repo(tmp, "asia", remote, unpushed={"t.txt": FAKE_ASIA + "\n"})
    try:
        me = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        me = os.environ.get("USER") or ""
    homep = make_repo(tmp, "homep", remote, unpushed={"p.txt": "log in /home/%s/app\n" % me})
    macp = make_repo(tmp, "macp", remote, unpushed={"p.txt": "log in /Users/%s/app\n" % me})
    relp = make_repo(tmp, "relp", remote, unpushed={"p.txt": "see app/home/qq7name/x\n"})
    listpat = make_repo(tmp, "listpat", remote, unpushed={"b.txt": "x\n"}, config={"leakPatterns": ["ab"]})
    strign = make_repo(tmp, "strign", remote, unpushed={"k.txt": FAKE_KEY + "\n"},
                       config={"leakIgnorePaths": "fixtures/*"})
    badrx = make_repo(tmp, "badrx", remote, unpushed={"b.txt": "x\n"}, config={"leakPatterns": {"broken": "("}})
    untracked = make_repo(tmp, "untracked", remote)
    write(os.path.join(untracked, "new.txt"), FAKE_KEY + "\n")
    nogit = os.path.join(tmp, "nogit"); os.makedirs(nogit)
    write(os.path.join(clean, "m_write.sql"), "create table t (id int);\n")
    write(os.path.join(clean, "m_read.sql"), "select 1;\n")

    A, D, N = "ask", "deny", None
    cases = [
        # push, any spelling -> ask (clean repo)
        ("push plain", bash("git push", clean), A),
        ("push -C", bash("git -C . push", clean), A),
        ("push abs path", bash("/usr/bin/git push origin HEAD", clean), A),
        ("push -c opt", bash("git -c core.pager=cat push", clean), A),
        ("push env + --no-pager", bash("env GIT_TRACE=0 git --no-pager push", clean), A),
        ("push after &&", bash("git status && git push", clean), A),
        ("push in subshell", bash("(cd . && git push)", clean), A),
        ("push via bash -c", bash("bash -c 'git push'", clean), A),
        ("push via ssh", bash("ssh box 'cd r && git push'", clean), A),
        ("push in $()", bash("echo $(git push)", clean), A),
        ("push in backticks", bash("echo `git push`", clean), A),
        ("push via eval", bash("eval git push", clean), A),
        ("push via alias", bash("git p", clean), A),
        ("push multi-line", bash("git add .\ngit push", clean), A),
        ("push unbalanced quote", bash("git push 'oops", clean), A),
        ("push --force-with-lease", bash("git push --force-with-lease origin HEAD", clean), A),
        # leak scan -> deny
        ("leak aws key", bash("git push", leaky), D),
        ("leak private key", bash("git push", pkey), D),
        ("leak custom pattern", bash("git push", custom), D),
        ("leak -C resolves repo", bash("git -C %s push" % leaky, clean), D),
        ("leak ignored path", bash("git push", ignored), A),
        ("bad config -> ask", bash("git push", badcfg), A),
        ("-C to clean from leaky", bash("git -C %s push" % clean, leaky), A),
        # not a push -> silent
        ("git status", bash("git status", clean), N),
        ("git alias to status", bash("git st", clean), N),
        ("git log --grep push", bash("git log --grep push", clean), N),
        ("grep for push", bash("grep -rn 'push' .", clean), N),
        ("echo text", bash("echo hello", clean), N),
        ("npm build", bash("npm run build", clean), N),
        ("git commit", bash("git commit -m fix", clean), N),
        # DB
        ("psql select", bash("psql -c 'select 1'", clean), N),
        ("psql drop", bash("psql -c 'DROP TABLE x'", clean), A),
        ("psql --command=", bash("psql --command='delete from t'", clean), A),
        ("psql -f write file", bash("psql -f m_write.sql", clean), A),
        ("psql -f read file", bash("psql -f m_read.sql", clean), N),
        ("psql -f missing", bash("psql -f nope.sql", clean), A),
        ("psql < write file", bash("psql < m_write.sql", clean), A),
        ("psql interactive", bash("psql", clean), A),
        ("psql heredoc", bash("psql <<'EOF'\nupdate t set a=1;\nEOF", clean), A),
        ("sqlite read", bash("sqlite3 x.db 'select * from t'", clean), N),
        ("sqlite write", bash("sqlite3 x.db 'delete from t'", clean), A),
        ("dropdb", bash("dropdb foo", clean), A),
        ("supabase db push", bash("supabase db push", clean), A),
        ("prisma migrate", bash("bunx prisma migrate deploy", clean), A),
        ("npm db:push", bash("npm run db:push", clean), A),
        ("db via ssh", bash("ssh box \"psql -c 'truncate t'\"", clean), A),
        ("mcp sql write", {"tool_name": "mcp__supabase__execute_sql",
                           "tool_input": {"query": "delete from x"}, "cwd": clean}, A),
        ("mcp sql read", {"tool_name": "mcp__supabase__execute_sql",
                          "tool_input": {"query": "select 1"}, "cwd": clean}, N),
        ("mcp non-db tool", {"tool_name": "mcp__wiki__search",
                             "tool_input": {"body": "drop table"}, "cwd": clean}, N),
        # robustness
        # bypasses found in review: must now deny (local) or say the scan was NOT run
        ("leak via bash -c", bash("bash -c 'git push'", leaky), D),
        ("leak via sh -lc", bash('sh -lc "git push"', leaky), D),
        ("leak via backticks", bash("echo `git push`", leaky), D),
        ("leak after cd", bash("cd %s && git push" % leaky, clean), D),
        ("leak cd in subshell", bash("(cd %s; git push)" % leaky, clean), D),
        ("subshell cd ends at )", bash("(cd %s); git push" % leaky, clean), A, "clean"),
        ("GIT_DIR= -> not run", bash("GIT_DIR=%s/.git git push" % leaky, clean), A, "NOT run"),
        ("--git-dir -> not run", bash("git --git-dir=%s/.git push" % leaky, clean), A, "NOT run"),
        ("ssh unquoted -> remote", bash("ssh box git push", leaky), A, "another machine"),
        ("quoted text -> not run", bash("git commit -m 'do not git push yet'", clean), A, "NOT run"),
        ("second remote: scanned", bash("git push pub HEAD", two), D),
        ("already on origin: ask", bash("git push origin HEAD", two), A, "no commits"),
        ("secret in merge only", bash("git push", evil), D),
        ("github_pat_ token", bash("git push", pat), D),
        ("ASIA key id", bash("git push", asia), D),
        ("Linux home path", bash("git push", homep), D, "home-path"),
        ("macOS home path", bash("git push", macp), D, "home-path"),
        ("relative .../home/<x> is not a home path", bash("git push", relp), A, "leak scan clean"),
        ("leakPatterns as a list -> could NOT run", bash("git push", listpat), A, "could NOT run"),
        ("leakIgnorePaths as a string -> could NOT run", bash("git push", strign), A, "could NOT run"),
        ("bad leak regex -> ask", bash("git push", badrx), A, "could NOT run"),
        ("clean reason says clean", bash("git push", clean), A, "leak scan clean"),
        # DB false positives and new clients
        ("psql replace() fn", bash("psql -c \"select replace(name,'a','b') from t\"", clean), N),
        ("psql where = 'set'", bash("psql -c \"select * from t where status='set'\"", clean), N),
        ("psql update set", bash("psql -c 'update t set a=1'", clean), A),
        ("redis set", bash("redis-cli set k v", clean), A),
        ("redis get", bash("redis-cli get k", clean), N),
        ("mongo insertOne", bash("mongosh --eval 'db.x.insertOne({a:1})'", clean), A),
        ("mongo find", bash("mongosh --eval 'db.x.find()'", clean), N),
        ("mcp db server", {"tool_name": "mcp__db__run",
                           "tool_input": {"stmt": "drop table x"}, "cwd": clean}, A),
        ("mcp docs query tool", {"tool_name": "mcp__wiki__query",
                                 "tool_input": {"q": "how do I drop a table"}, "cwd": clean}, N),
        ("Edit tool", {"tool_name": "Edit", "tool_input": {"file_path": "x"}, "cwd": clean}, N),
        ("gh api graphql read with a node id", bash("gh api graphql -f query='query{node(id:\"%s\"){id}}'" % NODE, clean), N),
        ("gh api mutation with a node id field", bash("gh api graphql -f query='mutation($i:ID!){x(id:$i)}' -f i=%s" % NODE, clean), A),
        ("gh api graphql query from a here-document", bash("gh api graphql --input - <<'EOF'\n{\"query\": \"query{node(id:\\\"%s\\\"){id}}\"}\nEOF" % NODE, clean), N),
        ("gh issue body with a node id", bash("gh issue create --title t --body 'see %s'" % NODE, clean), D),
        ("tracker post asks", bash("python3 -I .claude/devproc/dist/0.2.6/plugin/scripts/tracker.py post 3 run/close.md", clean), A),
        ("tracker --root post asks", bash('python3 "/x/scripts/tracker.py" --root . post 3 c.md', clean), A),
        ("tracker post, continued line", bash("python3 /x/scripts/tracker.py \\\n  post 3 c.md", clean), A),
        ("tracker post, quoted root with ;", bash("python3 /x/tracker.py --root 'a;b' post 3 c.md", clean), A),
        ("tracker post via a variable", bash("T=/x/scripts/tracker.py; python3 $T post 3 c.md", clean), A),
        ("tracker post, ./ path", bash("./tracker.py post 3 c.md", clean), A),
        ("tracker ref silent", bash("python3 /x/scripts/tracker.py ref 3,4", clean), N),
        ("tracker ref of a post-fix id silent", bash("python3 /x/tracker.py ref 3 --root post-fix", clean), N),
        ("tracker read silent", bash("python3 /x/scripts/tracker.py read 3", clean), N),
        ("invalid json", "{nope", N),
        ("empty event", {}, N),
    ]

    cases += privacy_cases(tmp, remote, me)
    return {"clean": clean, "leaky": leaky, "worktree": worktree, "two": two, "badrx": badrx,
            "untracked": untracked, "nogit": nogit, "cases": cases}


def run_cases(tmp, st):
    """The cases, in the setup build_setup made or load_setup restored."""
    clean, leaky, worktree, two, badrx = st["clean"], st["leaky"], st["worktree"], st["two"], st["badrx"]
    untracked, nogit, cases = st["untracked"], st["nogit"], st["cases"]

    def report(case, got, why):
        name, ev, want = case[:3]
        must = case[3] if len(case) > 3 else None
        # item 73 (review 1): a must text starting with "^" must start the reason
        ok = got == want and (must is None or (why.startswith(must[1:]) if must.startswith("^") else must in why))
        if got == "deny" and any(x in why for x in ECHO_NEVER):
            ok, why = False, "a deny reason quotes the matched text: " + why
        print("%s  %-26s want=%-5s got=%-5s %s" % ("ok " if ok else "BAD", name, want, got,
                                                  "" if ok else why.replace("\n", " | ")[:160]))
        return ok

    groups = {}  # item 45: folder -> the indexes of its cases, in list order
    for k, case in enumerate(cases):
        cwd = case[1].get("cwd") if isinstance(case[1], dict) else None
        groups.setdefault(group_key(cwd, tmp), []).append(k)
    bad = 0
    if FAIL_FAST or JOBS < 2 or REVERSE:  # serial, printed as it runs
        seq = list(range(len(cases)))
        if REVERSE:
            seq = [k for ks in reversed(list(groups.values())) for k in ks]
        elif FIRST:  # the hinted case's group first, then the rest in list order
            lead = next((ks for ks in groups.values() if any(cases[k][0] == FIRST for k in ks)), [])
            seq = lead + [k for k in seq if k not in set(lead)]
        for k in seq:
            ok = report(cases[k], *run_guard(cases[k][1]))
            bad += not ok
            stop(ok)
    else:  # the groups in parallel, then every line in list order
        got = {}

        def run_group(ks):
            for k in ks:
                got[k] = run_guard(cases[k][1])

        with concurrent.futures.ThreadPoolExecutor(JOBS) as pool:
            list(pool.map(run_group, groups.values()))
        for k, case in enumerate(cases):
            bad += not report(case, *got[k])

    # CLI scans
    r = subprocess.run([sys.executable, "-I", GUARD, "--scan-worktree", worktree],
                       capture_output=True, text=True, env=ENV, stdin=subprocess.DEVNULL, timeout=60)
    ok = r.returncode == 1 and FAKE_KEY not in r.stdout
    bad += not ok
    print("%s  %-26s want=exit1, no secret echoed got=exit%d" % ("ok " if ok else "BAD", "scan-worktree hit", r.returncode))
    stop(ok)
    r = subprocess.run([sys.executable, "-I", GUARD, "--scan-unpushed", clean],
                       capture_output=True, text=True, env=ENV, stdin=subprocess.DEVNULL, timeout=60)
    ok = r.returncode == 0
    bad += not ok
    print("%s  %-26s want=exit0 got=exit%d" % ("ok " if ok else "BAD", "scan-unpushed clean", r.returncode))
    stop(ok)
    for label, mode, d, want in (("scan-worktree untracked", "--scan-worktree", untracked, 1),
                                 ("scan non-git dir", "--scan-worktree", nogit, 2),
                                 ("scan bad regex", "--scan-unpushed", badrx, 2)):
        r = subprocess.run([sys.executable, "-I", GUARD, mode, d], capture_output=True, text=True,
                           env=ENV, stdin=subprocess.DEVNULL, timeout=60)
        ok = r.returncode == want
        bad += not ok
        print("%s  %-26s want=exit%d got=exit%d" % ("ok " if ok else "BAD", label, want, r.returncode))
        stop(ok)
    for label, args in (("scan without DIR -> usage", ["--scan-worktree"]),
                        ("unknown option -> usage", ["--scan"])):
        r = subprocess.run([sys.executable, "-I", GUARD] + args, capture_output=True, text=True,
                           env=ENV, stdin=subprocess.DEVNULL, timeout=60)
        ok = r.returncode == 2
        bad += not ok
        print("%s  %-26s want=exit2 got=exit%d" % ("ok " if ok else "BAD", label, r.returncode))
        stop(ok)
    extra = 5
    _, why = run_guard(bash("git push", leaky))
    ok = FAKE_KEY not in why
    bad += not ok
    print("%s  %-26s secret not echoed in deny reason" % ("ok " if ok else "BAD", "deny reason"))
    stop(ok)
    # item 48: tree-state counts the names of untracked files, run here with the guard under test (the setup's
    # tree.txt files are a saved setup's under tests/guard-mutants.py, D-01)
    tsu = os.path.join(tmp, "tsu")
    sh("git", "init", "-q", tsu)
    write(os.path.join(tsu, "a.txt"), "a\n")
    sh("git", "add", "a.txt", cwd=tsu)
    sh("git", "commit", "-qm", "a", cwd=tsu)
    states = []
    for step in ("before", "after"):
        if step == "after":
            write(os.path.join(tsu, "new.txt"), "n\n")
        states.append(subprocess.run([sys.executable, "-I", GUARD, "--tree-state", tsu], capture_output=True,
                                     text=True, env=ENV, stdin=subprocess.DEVNULL, timeout=60))
    ok = all(r.returncode == 0 and r.stdout.strip() for r in states) and states[0].stdout != states[1].stdout
    bad += not ok
    extra += 1
    print("%s  %-26s want=a new hash got=%s" % ("ok " if ok else "BAD", "tree-state: an untracked name counts",
                                               "a new hash" if ok else "the same hash or a failure"))
    stop(ok)
    # item 33 (D-02): the guard under test burns the switch of a parked task and sets that task's Mode line to
    # step-gated, so a resumed task gets no lost-switch note; a line naming another mode is left as it is
    # review round 2: a closed task, another task in CURRENT, a quoted Mode word; S-1 (D-03): a linked task folder,
    # a link at the old temp name, a linked TASK.md and an oversized one are never written through
    t9 = "2026-12-04-item-9-x"
    auto = "- Mode: autonomous  (set by the owner's Mode answer at t)"

    def read(p):
        with open(p, encoding="utf-8") as f:
            return f.read()

    def linked_folder(dpk, tdir, tmk):
        out = os.path.join(os.path.dirname(dpk), "outside-task")
        os.rename(tdir, out)
        os.symlink(out, tdir)
        return os.path.join(out, "TASK.md")

    def tmp_link(dpk, tdir, tmk):
        victim = os.path.join(os.path.dirname(dpk), "victim.txt")
        write(victim, "victim\n")
        os.symlink(victim, tmk + ".tmp")
        return victim

    def linked_task_md(dpk, tdir, tmk):
        real = os.path.join(os.path.dirname(dpk), "real-task.md")
        os.rename(tmk, real)
        os.symlink(real, tmk)
        return real

    def big_task_md(dpk, tdir, tmk):
        write(tmk, read(tmk) + "x" * (1024 * 1024) + "\n")

    def absolute_task(dpk, tdir, tmk):  # review round 3: a switch naming an absolute path as its task
        out = os.path.join(os.path.dirname(dpk), "abs-task")
        write(os.path.join(out, "TASK.md"), read(tmk))
        write(os.path.join(dpk, "AUTONOMOUS"), json.dumps({"task": out, "by": "t", "at": "t"}))
        return os.path.join(out, "TASK.md")

    def mode_640(dpk, tdir, tmk):  # review round 3: the rewritten TASK.md keeps its mode
        os.chmod(tmk, 0o640)
    for i, (label, mode_line, switch, status, current, setup, judge) in enumerate((
            ("park ends the Mode line", auto, "AUTONOMOUS", "parked 2026-12-04: x", t9, None,
             lambda tmk, x: "- Mode: step-gated  (autonomous ended at " in read(tmk) and "- Status: parked" in read(tmk)),
            ("park, unattended line kept", "- Mode: unattended  (set at t)", "AUTONOMOUS", "parked 2026-12-04: x", t9,
             None, lambda tmk, x: "- Mode: unattended  (set at t)\n" in read(tmk)),
            ("park ends an unattended line", "- Mode: unattended  (set at t)", "UNATTENDED", "parked 2026-12-04: x", t9,
             None, lambda tmk, x: "- Mode: step-gated  (unattended ended at " in read(tmk)),
            ("close ends the Mode line", auto, "AUTONOMOUS", "closed 2026-12-04T10:00:00+07:00 at abc", t9, None,
             lambda tmk, x: "- Mode: step-gated  (autonomous ended at " in read(tmk)),
            ("another task current: ends", auto, "AUTONOMOUS", "open", "2026-12-04-other", None,
             lambda tmk, x: "- Mode: step-gated  (autonomous ended at " in read(tmk)),
            ("a quoted Mode word: ends", "- Mode: `autonomous`.", "AUTONOMOUS", "parked 2026-12-04: x", t9, None,
             lambda tmk, x: "- Mode: step-gated  (autonomous ended at " in read(tmk)),
            ("S-1 linked task folder", auto, "AUTONOMOUS", "parked 2026-12-04: x", t9, linked_folder,
             lambda tmk, x: auto in read(x)),
            ("S-1 link at TASK.md.tmp", auto, "AUTONOMOUS", "parked 2026-12-04: x", t9, tmp_link,
             lambda tmk, x: read(x) == "victim\n" and "- Mode: step-gated  (autonomous ended at " in read(tmk)),
            ("S-1 linked TASK.md", auto, "AUTONOMOUS", "parked 2026-12-04: x", t9, linked_task_md,
             lambda tmk, x: os.path.islink(tmk) and auto in read(x)),
            ("S-1 TASK.md over 1 MiB", auto, "AUTONOMOUS", "parked 2026-12-04: x", t9, big_task_md,
             lambda tmk, x: auto in read(tmk)),
            ("S-1 an absolute task name", auto, "AUTONOMOUS", "parked 2026-12-04: x", t9, absolute_task,
             lambda tmk, x: auto in read(x)),
            ("the ended TASK.md keeps its mode", auto, "AUTONOMOUS", "parked 2026-12-04: x", t9, mode_640,
             lambda tmk, x: os.stat(tmk).st_mode & 0o7777 == 0o640
             and "- Mode: step-gated  (autonomous ended at " in read(tmk)))):
        pk = os.path.join(tmp, "pk%d" % i)
        sh("git", "init", "-q", pk)
        dpk = os.path.join(pk, ".claude", "devproc")
        write(os.path.join(dpk, "config.json"), "{}\n")
        write(os.path.join(dpk, "CURRENT"), current + "\n")
        if current != t9:
            write(os.path.join(dpk, "tasks", current, "TASK.md"), "# Task: o\n- Status: open\n")
        tdir = os.path.join(dpk, "tasks", t9)
        tmk = os.path.join(tdir, "TASK.md")
        write(tmk, "# Task: t\n%s\n- Status: %s\n" % (mode_line, status))
        write(os.path.join(dpk, switch), json.dumps({"task": t9, "branch": "item-9-x", "by": "t", "at": "t"}))
        x = setup(dpk, tdir, tmk) if setup else None
        run_guard(bash("git status", pk))
        try:
            ok = not os.path.exists(os.path.join(dpk, switch)) and bool(judge(tmk, x))
        except OSError as e:  # a red case, never the test's own crash
            ok = False
            print("     %s: %s" % (label, e))
        bad += not ok
        extra += 1
        print("%s  %-30s %s" % ("ok " if ok else "BAD", label, "as wanted" if ok else "not as wanted"))
        stop(ok)
    for label, args, want, inp in privacy_cli(tmp, two, untracked):
        want, need = want if isinstance(want, tuple) else (want, "")  # need: a text the output must hold
        r = subprocess.run([sys.executable, "-I", GUARD] + args, capture_output=True, text=True,
                           env=ENV, input=inp, timeout=60)
        ok = (r.returncode == want and not any(x in r.stdout for x in (PRIV, SESS_ID, EMAIL, LOCAL_PRIV))
              and need in r.stdout and "Traceback" not in r.stderr)
        bad += not ok
        extra += 1
        # review round 2 of item 59: a guard crash is named on the red line, so guard-mutants never counts it a catch
        crash = "Traceback | " if "Traceback" in r.stderr else ""
        print("%s  %-26s want=exit%d got=exit%d %s" % ("ok " if ok else "BAD", label, want, r.returncode,
                                                      "" if ok else crash + r.stdout.replace("\n", " | ")[:200]))
        stop(ok)

    # item 25, D-01: PermissionRequest hooks that are not devproc's (a fake HOME holds the user's files)
    fh = os.path.join(tmp, "fh")

    def fh_case(name, user=None, local=None, plugins=None, enabled=None):
        home, proj = os.path.join(fh, name, "home"), os.path.join(fh, name, "proj")
        os.makedirs(os.path.join(home, ".claude"), exist_ok=True)
        os.makedirs(os.path.join(proj, ".claude", "devproc"), exist_ok=True)
        write(os.path.join(proj, ".claude", "devproc", "config.json"), "{}\n")
        if user is not None:
            write(os.path.join(home, ".claude", "settings.json"), user)
        if local is not None:
            write(os.path.join(proj, ".claude", "settings.local.json"), json.dumps(local))
        if plugins:
            recs = {}
            for pid, (hooks, project) in plugins.items():
                path = os.path.join(fh, name, "plugins", pid.split("@")[0])
                write(os.path.join(path, "hooks", "hooks.json"), json.dumps({"hooks": hooks}))
                recs[pid] = [dict({"scope": "local", "installPath": path},
                                  **({"projectPath": project} if project else {}))]
            write(os.path.join(home, ".claude", "plugins", "installed_plugins.json"),
                  json.dumps({"version": 2, "plugins": recs}))
        return dict(ENV, HOME=home), proj
    foreign = {"PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command": "/opt/x/allow.sh"}]}]}
    own = {"PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command":
                                  "python3 -I \"/p/scripts/guard.py\" --permission-request"}]}]}
    fh_cases = [("no settings", fh_case("a"), 0, None),
                ("a foreign hook in user settings", fh_case("b", user=json.dumps({"hooks": foreign})), 1, "settings.json"),
                ("a hook named like devproc's counts too (devproc registers none)",
                 fh_case("c", user=json.dumps({"hooks": own})), 1, "settings.json"),
                ("a foreign hook in the project's local settings", fh_case("d", local={"hooks": foreign}), 1,
                 "settings.local.json"),
                ("bad JSON in user settings", fh_case("f", user="{not json"), 2, "could NOT")]
    env_e, proj_e = fh_case("e", local={"enabledPlugins": {"x@m": True}}, plugins={"x@m": (foreign, None)})
    fh_cases.append(("an enabled plugin's hook", (env_e, proj_e), 1, "plugin x@m"))
    env_g, proj_g = fh_case("g", local={"enabledPlugins": {"y@m": True}},
                            plugins={"y@m": (foreign, os.path.join(fh, "elsewhere"))})
    fh_cases.append(("a plugin enabled for another folder", (env_g, proj_g), 0, None))
    env_h, proj_h = fh_case("h", local={"enabledPlugins": {"z@m": False}}, plugins={"z@m": (foreign, None)})
    fh_cases.append(("a disabled plugin", (env_h, proj_h), 0, None))
    # review round 3: a file of the wrong shape is "could not run", never "found"; plugin.json hooks as paths
    fh_cases.append(("settings that are a list", fh_case("i", user="[1]"), 2, "could NOT"))
    fh_cases.append(("enabledPlugins that is a list", fh_case("j", user=json.dumps({"enabledPlugins": ["x"]})), 2,
                     "could NOT"))
    env_k, proj_k = fh_case("k", local={"enabledPlugins": {"p@m": True}}, plugins={"p@m": ({}, None)})
    pk = os.path.join(fh, "k", "plugins", "p")
    write(os.path.join(pk, ".claude-plugin", "plugin.json"), json.dumps({"name": "p", "hooks": "./cfg/h.json"}))
    write(os.path.join(pk, "cfg", "h.json"), json.dumps({"hooks": foreign}))
    fh_cases.append(("a plugin.json hooks path", (env_k, proj_k), 1, "plugin p@m"))
    env_l, proj_l = fh_case("l", local={"enabledPlugins": {"q@m": True}}, plugins={"q@m": ({}, None)})
    write(os.path.join(fh, "l", "plugins", "q", ".claude-plugin", "plugin.json"),
          json.dumps({"name": "q", "hooks": foreign}))
    fh_cases.append(("hooks inline in plugin.json", (env_l, proj_l), 1, "plugin q@m"))
    env_m, proj_m = fh_case("m")
    os.symlink(os.path.join(fh, "m", "nowhere.json"), os.path.join(fh, "m", "home", ".claude", "settings.json"))
    fh_cases.append(("a broken link as user settings", (env_m, proj_m), 2, "could NOT"))
    for label, (env, proj), want, must in fh_cases:
        r = subprocess.run([sys.executable, "-I", GUARD, "--foreign-permission-hooks", proj], capture_output=True,
                           text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
        ok = r.returncode == want and (must is None or must in r.stdout)
        bad += not ok
        extra += 1
        print("%s  %-26s want=exit%d got=exit%d %s" % ("ok " if ok else "BAD", "foreign hooks: " + label, want,
                                                      r.returncode, "" if ok else r.stdout[:200]))
        stop(ok)
    def start(env, proj):
        return subprocess.run([sys.executable, "-I", GUARD, "--session-start"], capture_output=True, text=True,
                              env=env, input=json.dumps({"hook_event_name": "SessionStart", "cwd": proj}), timeout=60)
    for label, (env, proj), want in (("session start: foreign hook noted", fh_case("b"), "another PermissionRequest"),
                                     ("session start: none, silent", fh_case("a"), ""),
                                     ("session start: a failed check is said", fh_case("i"), "could NOT run")):
        start(env, proj)  # the first start in a folder also says the version once (item 32): not what these cases check
        r = start(env, proj)
        ok = r.returncode == 0 and ((want in r.stdout and '"SessionStart"' in r.stdout) if want else r.stdout == "")
        bad += not ok
        extra += 1
        print("%s  %-26s %s" % ("ok " if ok else "BAD", label, "" if ok else r.stdout[:200]))
        stop(ok)

    # item 32: once per devproc version per folder, the note to read /devproc:usage and the rules again
    def vcase(label, ok, out):
        nonlocal bad, extra
        bad += not ok
        extra += 1
        print("%s  %-26s %s" % ("ok " if ok else "BAD", "session start: " + label, "" if ok else out[:240]))
        stop(ok)
    env_v, proj_v = fh_case("v")
    sv = os.path.join(proj_v, ".claude", "devproc", "session-version")
    r1 = start(env_v, proj_v)
    rec = open(sv).read() if os.path.isfile(sv) else ""
    vcase("first start says it", r1.returncode == 0 and "first session here since install" in r1.stdout
          and "/devproc:usage" in r1.stdout and '"SessionStart"' in r1.stdout, r1.stdout)
    vcase("first start records it", rec.strip() != "", rec)
    # item 37: the version said and recorded is the release's own, from plugin.json beside the guard (0.2.19
    # shipped guard.py saying 0.2.18)
    pj = os.path.join(os.path.dirname(os.path.dirname(GUARD)), ".claude-plugin", "plugin.json")
    want_v = json.load(open(pj, encoding="utf-8")).get("version", "") if os.path.isfile(pj) else ""
    rv = subprocess.run([sys.executable, "-I", GUARD, "--version"], capture_output=True, text=True, env=ENV, timeout=60)
    vcase("version is plugin.json's", want_v != "" and rec.strip() == want_v and rv.stdout.strip() == want_v
          and ("devproc is now %s " % want_v) in r1.stdout,
          "plugin.json %r, recorded %r, --version %r" % (want_v, rec.strip(), rv.stdout.strip()))
    r2 = start(env_v, proj_v)
    vcase("second start silent", r2.returncode == 0 and r2.stdout == "", r2.stdout)
    write(sv, "0.0.1\n")
    r3 = start(env_v, proj_v)
    vcase("another version said", r3.returncode == 0 and "was 0.0.1" in r3.stdout and "/devproc:usage" in r3.stdout,
          r3.stdout)
    vcase("then recorded again", open(sv).read() == rec, open(sv).read())
    r4 = start(env_v, proj_v)
    vcase("and silent after", r4.returncode == 0 and r4.stdout == "", r4.stdout)
    write(sv, "\x1b[31m<x>\"0.0.2\n")
    r5 = start(env_v, proj_v)
    vcase("a recorded value is cleaned", r5.returncode == 0 and "(was 31mx0.0.2)" in json.loads(r5.stdout or "{}").get(
        "hookSpecificOutput", {}).get("additionalContext", "") and "\\u001b" not in r5.stdout, r5.stdout)
    outside = os.path.join(fh, "v", "outside.txt")
    write(outside, "keep\n")
    os.remove(sv)
    os.symlink(outside, sv)
    r6 = start(env_v, proj_v)
    vcase("a link is replaced, not followed", r6.returncode == 0 and open(outside).read() == "keep\n"
          and not os.path.islink(sv) and open(sv).read() == rec, r6.stdout)
    vcase("a link's target text stays out", "keep" not in r6.stdout and "could not be read" in r6.stdout, r6.stdout)
    write(sv, "")
    r12 = start(env_v, proj_v)
    vcase("an empty record: was unknown", r12.returncode == 0 and "was unknown" in r12.stdout
          and "first session" not in r12.stdout, r12.stdout)
    os.remove(sv)
    os.mkfifo(sv)
    try:
        r13 = subprocess.run([sys.executable, "-I", GUARD, "--session-start"], capture_output=True, text=True,
                             env=env_v, input=json.dumps({"hook_event_name": "SessionStart", "cwd": proj_v}),
                             timeout=10)
        hung = False
    except subprocess.TimeoutExpired:
        hung = True
    vcase("a FIFO does not hang the start", not hung and r13.returncode == 0 and "could not be read" in r13.stdout
          and os.path.isfile(sv) and not os.path.islink(sv), "hung" if hung else r13.stdout)
    env_w, proj_w = fh_case("w")
    dpw = os.path.join(proj_w, ".claude", "devproc")
    os.chmod(dpw, 0o555)
    try:
        r7 = start(env_w, proj_w)
        r8 = start(env_w, proj_w)
    finally:
        os.chmod(dpw, 0o755)
    vcase("not recordable: said each time", r7.returncode == 0 and r8.returncode == 0 and
          "could not record" in r7.stdout and "first session here" in r8.stdout and
          not [n for n in os.listdir(dpw) if n.startswith(".session-version.")], r7.stdout + r8.stdout)
    env_x, proj_x = fh_case("x")
    os.makedirs(os.path.join(proj_x, ".claude", "devproc", "session-version"))
    r9 = start(env_x, proj_x)
    dpx = os.path.join(proj_x, ".claude", "devproc")
    vcase("unreadable: said, exit 0", r9.returncode == 0 and "could not be read" in r9.stdout and
          "could not record" in r9.stdout and not [n for n in os.listdir(dpx) if n.startswith(".session-version.")],
          r9.stdout + " ".join(os.listdir(dpx)))
    env_z, proj_z = fh_case("z", local={"hooks": foreign})
    r11 = start(env_z, proj_z)
    vcase("both notes at once", r11.returncode == 0 and "another PermissionRequest" in r11.stdout
          and "first session here" in r11.stdout, r11.stdout)
    nodp = os.path.join(fh, "y")
    os.makedirs(nodp)
    r10 = start(dict(ENV, HOME=os.path.join(fh, "y")), nodp)
    vcase("not a devproc folder: silent", r10.returncode == 0 and r10.stdout == "" and not os.listdir(nodp), r10.stdout)

    subprocess.run(["chmod", "-R", "u+w", tmp])  # a case makes a devproc folder read-only
    os.chdir(os.path.dirname(tmp))
    subprocess.run(["rm", "-rf", tmp])
    total = len(cases) + 3 + extra
    print("selftest: %d/%d passed" % (total - bad, total))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
