#!/usr/bin/env python3
"""Planted defects for the guard's privacy checks (P9: a check that cannot fail proves nothing).

usage: guard-mutants.py [-j N] [--changed[=REF]]

Each mutant is one exact text change to a copy of plugin/scripts/guard.py that breaks one check.
The self-test must fail (exit 1) on every mutant. Exit 0 = every mutant was caught; exit 1 = a
mutant survived (the self-test misses that defect), a change no longer applies to the source, a
run crashed, hung or failed, or the control failed; exit 2 = usage, or git cannot diff (--changed).
Copies live in a temp dir; the source is never changed.

-j N        mutants at a time (default: the number of CPUs; measured on 8 CPUs with hints: 899 s
            with 8, item 45)
--changed   only the mutants whose text lies on lines of guard.py changed since REF (default: the
            latest v* tag, uncommitted changes included), and the mutants added or changed in this
            file since REF; a change since REF to tests/selftest.py or to a file it runs through
            the copy (plugin/scripts/tracker.py, plugin/bin/, plugin.json) runs them all. A guard
            change off a mutant's lines can still let it survive: the full run stays the release check.
Each self-test runs with SELFTEST_FAIL_FAST=1 (it stops at its first red case: one red case is
what "caught" means) and starts in a scratch folder of its own, never in the caller's (rule M-10).
A control run comes first: the unchanged guard in the same setup must pass the self-test, else
nothing runs (a red case from the setup would make every mutant look caught). A mutant counts as
caught only on exit 1 with a red case line; exit 1 without one (a crash), a hang or an error is BAD.
Item 45: the first red case must be a clean catch: one that quotes a Traceback, the guard's exit or
"devproc guard error" (the guard's error handler turning an exception into an ask) is a crash, BAD.
Each self-test runs serially (SELFTEST_JOBS=1: the mutants already fill the CPUs) with SELFTEST_FIRST
set to the case that caught that exact change cleanly in an earlier run, so the group holding it runs
first (tests/.guard-mutants-hints.json, not tracked, keyed by label and a hash of the change). The
hint changes which red case comes first: a mutant counts as caught when some case catches it cleanly.
Only a clean catch is saved as a hint, so a mutant caught only by crashes never gets one and stays BAD
in list order. A hint never makes a false catch (the first red case must still be clean in that run); a
missing hint costs time, and can turn a catch into BAD when a crashing case comes first in list order
(the safe side).
Item 48 (D-01): the self-test's setup (its repos and files, and the case list built from them; about 7 s)
is built once per worker slot, with the unchanged guard, before the control (SELFTEST_SETUP_SAVE); each
self-test then loads its slot's setup instead of building it (SELFTEST_SETUP_LOAD, in the slot's fixed
folder SELFTEST_TMP). The setup's own guard calls (tree-state, two hook calls) are the unchanged guard's,
so a mutant is tested by the cases only. The control runs in every slot's loaded setup, so a setup that does
not load right stops the run. The setup's push and post passes last 10 minutes from its build: a slot's
setup older than REBUILD_AGE is built again before a self-test loads it (and the self-test refuses one older
than its SETUP_MAX_AGE); a rebuilt setup passes the control again before use; a self-test still running
60 s before its setup's passes run out is stopped as hung (never a catch). Each self-test and build runs in
a session of its own: on a timeout its whole process group is killed before its slot is used again, and on
Ctrl-C every running one is killed and none starts.
"""
import ast
import concurrent.futures
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "..", "plugin", "scripts", "guard.py")
SELFTEST = os.path.join(HERE, "selftest.py")
REPO = os.path.abspath(os.path.join(HERE, ".."))
USAGE = "usage: tests/guard-mutants.py [-j N] [--changed[=REF]]"
HINTS_FILE = os.path.join(HERE, ".guard-mutants-hints.json")  # item 45: mutant -> the case that caught it cleanly
HINTS = {}
# a first red case holding one of these is a crash, not a catch: a Traceback, the guard's exit, or the guard's own
# error handler, which turns an exception into an ask ("devproc guard error ...")
CRASH_MARKS = ("Traceback", "got=EXIT", "devproc guard error")


def hint_key(label, old, new):
    """A hint belongs to one exact change: a defect re-planted under the same label starts without one."""
    return "%s %s" % (label, hashlib.sha256(("%s\0%s" % (old, new)).encode()).hexdigest()[:12])


RED_CASE = re.compile(r"BAD  (.+?)\s+want=")

MUTANTS = [
    ("privacy patterns not used", "    pats.update(PRIVACY_PATTERNS)\n", "\n"),
    ("session URL pattern", r'"session-link": r"claude\.ai/', r'"session-link": r"(?!)claude\.ai/'),
    ("session id pattern", r'|\bsession_0[0-9A-Za-z]{20,}\b",', r'",'),
    ("trailer anywhere in a line", r'"session-trailer": r"(?i)^[ \t]*claude', r'"session-trailer": r"(?i)claude'),
    ("tailnet IPv4 range", "6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7]", "6[4-9]"),
    ("tailnet IPv6", r'"tailnet-ipv6": r"(?i)', r'"tailnet-ipv6": r"(?!)(?i)'),
    ("webhook pattern", r'"webhook-url": r"(?i)hooks', r'"webhook-url": r"(?!)(?i)hooks'),
    ("email: every address allowed", '        return (local in ("noreply", "no-reply")', '        return True or (local in ("noreply", "no-reply")'),
    ("email: no address allowed", '    if name == "email":\n', '    if name == "email":\n        return False\n'),
    ('uuid: any allowed', 'len(set(t.replace("-", ""))) <= 3 or', 'len(set(t.replace("-", ""))) <= 16 or'),
    ("tailnet name: any allowed", 'return bool(TAILNET_PLACEHOLDER.fullmatch(', 'return True or bool(TAILNET_PLACEHOLDER.fullmatch('),
    ("tailnet doc range not allowed", 'return t in ("100.64.0.0", "100.100.100.100")', 'return False'),
    ('home: current user allowed', '        if who == current_user():\n            return False', '        if False:\n            return False'),
    ('home: no placeholder', 'return who.lower() in PLACEHOLDER_USERS or not', 'return not'),
    ("word edges dropped", r'r"(?i)(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])"', r'r"(?i)(?:%s)"'),
    ("private-names file ignored", '    files = [os.path.join(base_dir, "devproc", "private-names")]', '    files = []'),
    ("privacy-local ignored", '            files.append(os.path.join(r.stdout.decode(errors="replace").strip(), "privacy-local"))', '            pass'),
    ("local user not a word", '        out["local-user"] = [u]', '        pass'),
    ("node ids refused in gh api calls", '        if group == "api":\n            # in an API call', '        if False:\n            # in an API call'),
    ("node ids allowed in all gh text", '        if group == "api":\n            # in an API call', '        if True:\n            # in an API call'),
    ("node id needs no lowercase", r"_(?=[0-9A-Za-z_-]*[a-z])[0-9A-Za-z_-]{10,}", r"_[0-9A-Za-z_-]{10,}"),
    ("node id after an underscore missed", '"board-node-id": r"(?<![A-Za-z])PVT', '"board-node-id": r"\bPVT'),
    ("board node id pattern", r'"board-node-id": r"(?<![A-Za-z])PVT', r'"board-node-id": r"(?!)(?<![A-Za-z])PVT'),
    ("tracker post not asked", "    if TRACKER_POST.search(cmd):\n", "    if False:\n"),
    ("tracker post pattern stops at separators", 'TRACKER_POST = re.compile(r"tracker\\.py\\b.*?(?<![\\w.-])post(?![\\w.-])", re.S)',
     'TRACKER_POST = re.compile(r"tracker\\.py\\b[^\\n;&|]*?(?<![\\w.-])post(?![\\w.-])")'),
    ("tracker post pattern matches inside words", 'TRACKER_POST = re.compile(r"tracker\\.py\\b.*?(?<![\\w.-])post(?![\\w.-])", re.S)',
     'TRACKER_POST = re.compile(r"tracker\\.py\\b.*?post", re.S)'),
    ("privacyAllow ignored", "        out.append((check, match, paths))\n    return out", "    return []"),
    ("privacyAllow reason optional", '            raise ValueError("privacyAllow[%d] needs a \\"reason\\"" % i)', '            pass'),
    ("privacyAllow paths ignored", "            if paths is not None and not any(fnmatch.fnmatch(path, g) for g in paths):\n                continue\n            return True",
     "            return True"),
    ('file names not scanned', '                hits.extend((commit, where(p), 0, n) for n in self.line(p, p))', '                pass'),
    ('binary files pass', '        return [(commit, where, 0, "binary-file")]', '        return []'),
    ("untracked binary skipped", '        if b"\\0" in data[:8192]:\n            out.append("Binary files /dev/null and b/%s differ" % rel)\n            continue',
     '        if b"\\0" in data[:8192]:\n            continue'),
    ("messages not scanned", '        hits += sc.lines(h[:12], "<message>", body.rstrip("\\n"))', '        pass'),
    ("authors not scanned", '        hits += sc.lines(h[:12], "<author>", a)', '        pass'),
    ('tag text not scanned', '            hits += sc.lines("", "<tag %s>" % sc.mask(short)[:60], tag_text(top, ref))', '            pass'),
    ("--tags ignored", 'any(a in ("--tags", "--all", "--mirror", "--follow-tags") for a in args)', 'False'),
    ("ref names not scanned", '        hits += sc.lines("", "<ref %s>" % ("tag" if ref.startswith("refs/tags/") else "branch"), short)', '        pass'),
    ("refspecs not scanned", '                        hits += sc.lines("", "<push refspec>", part)', '                        pass'),
    ("user's diff.mnemonicPrefix obeyed", '"-c", "diff.mnemonicPrefix=false",\n', '\n'),
    ("history = unpushed", '                excl, label = [], "the whole history"', '                excl, label = scan_base(top, remote)'),
    ("quoted newlines lost", "        whole = tokenize(text)  #", '        whole = tokenize(text.replace("\\n", " "))  #'),
    ("heredocs not split", "    for m in HEREDOC.finditer(text):", "    for m in []:"),
    ('commit not found', '            if sub in GIT_KINDS:\n', '            if sub in GIT_KINDS and sub != "commit":\n'),
    ("-am not seen as --all", '            every = names & {"-a", "--all", "-i", "--include", "-o", "--only"} or pos', '            every = names & {"--all"} or pos'),
    ("message flag missed", '            if o in ("-m", "--message", "--trailer"):', '            if o in ("--message",):'),
    ("--trailer missed", '            if o in ("-m", "--message", "--trailer"):', '            if o in ("-m", "--message"):'),
    ("message file missed", '                hits += sc.lines("", "<message file>", body)', '                pass'),
    ('heredoc bodies not scanned', '                hits += sc.lines("", "<here-document>", b)\n        if kind == "tag":', '                pass\n        if kind == "tag":'),
    ('staged lines not scanned', '            hits += sc.patch(r.stdout.decode(errors="replace"), reader(top, mode))', '            pass'),
    ("--author ignored", '        if label == "<author>" and author:', '        if False:'),
    # item 45: re-planted so a listing is scanned without crashing on its missing tag name (`if False:` crashed)
    ("tag list scanned", 'if kind == "tag" and (not pos or names & {"-l", "--list", "-d", "--delete", "-v", "--verify"}):',
     'if kind == "tag" and (not pos or names & {"-l", "--list", "-d", "--delete", "-v", "--verify"}):\n'
     '        pos = pos or [""]\n    if False:'),
    ('gh text flags missed', '            if name in GH_TEXT or (name == "-d" and group in ("gist", "repo")) or (', '            if (name == "-d" and group in ("gist", "repo")) or ('),
    ("gh files missed", '            elif name in GH_FILE:\n', '            elif name in ():\n'),
    ("gh write not asked", '    publishes = False if reads else "push" if (group, action) in GH_PUSH else "publish"', "    publishes = False"),
    ("gh read list lets writes through", "    reads = (group in GH_READ and (", "    reads = True or (group in GH_READ and ("),
    ("gh merge not a push", '"push" if (group, action) in GH_PUSH else "publish"', '"publish"'),
    ("gh pr create without --head passes", '        publishes = "nohead"', '        pass'),
    ("no-head deny dropped", '        if publishes == "nohead":\n            deny.append(', '        if False:\n            deny.append('),
    ("close comment not read", '    closing = action == "close" and group in ("pr", "issue")', "    closing = False"),
    ("head name not scanned", '                texts.append(("<head>", val if', '                0 and texts.append(("<head>", val if'),
    ("gh api merge not a push", '"push" if any(GH_API_PUSH.search(x)', '"push" if False and any(GH_API_PUSH.search(x)'),
    ('gh unreadable file passes', '                if body is None:\n                    raise ScanError("cannot read the text given with %s', '                if body is None:\n                    body = ""  # item 45: an empty text, not a crash\n                if False:\n                    raise ScanError("cannot read the text given with %s'),
    ("gh tag name missed", '            texts.append(("<tag name>", words[2]))', '            pass'),
    ("outward deny dropped", '            deny.append(privacy_deny("`%s`" % what, hits, note))', '            pass'),
    ("mcp forge skipped", "        forge = mcp_forge(tool, tin, cwd)", "        forge = None"),
    ("mcp write not asked", '    return ("ask", "devproc (P17): `%s` publishes or changes something on the forge', '    return None and ("ask", "devproc (P17): `%s` publishes or changes something on the forge'),
    ("mcp merge not a push", "    if MCP_PUSH_WORDS & set(", "    if False and set("),
    ("mcp reads ask too", "or MCP_READ.search(parts[-1]):", "or False:"),
    ("mcp _read tools ask", r'|[_-](read|get|list|search|view)$")', r'")'),
    ("api --input body not a field", "                    fields.append(body)  # --input", "                    pass  # --input"),
    ("unknown option before the action trusted", "                unsure = True  # gh may", "                unsure = False  # gh may"),
    ("one-word alias reads", "    reads = (group in GH_READ and (", "    reads = not action or (group in GH_READ and ("),
    ("--help not read", '             and not unsure) or "--help" in rest or "-h" in rest', "             and not unsure)"),
    ("pr new not a create", 'GH_CREATE = ("create", "new")', 'GH_CREATE = ("create",)'),
    ("repo sync REPO not a push", '        publishes = "push"  # gh repo sync', "        pass  # gh repo sync"),
    ("pr update-branch not a push", '("pr", "update-branch"), ', ""),
    ("api update-branch not a push", "(?:merge|update-branch)", "(?:merge)"),
    ("no-task commit not asked", "                ask.append(NO_TASK_ASK)", "                pass"),
    ("parked or closed task counts as open", 'return m is not None and m.group(1).lower() != "open"', "return False"),
    ("task without Status counts as closed", "return m is not None and m.group(1)", "return m is None or m.group(1)"),
    ("Status read case-sensitively", 'm.group(1).lower() != "open"', 'm.group(1) != "open"'),
    ("strict Status pattern", 'TASK_STATUS = re.compile(r"(?im)^[ \\t]*(?:[-*][ \\t]*)?\\**status(?::\\**|\\**[ \\t]*:)[ \\t]*\\**[ \\t]*([a-z]+)")',
     'TASK_STATUS = re.compile(r"(?m)^- Status:\\s*(\\S+)")'),
    ("CURRENT path not checked", 'if not name or "/" in name or "\\\\" in name or name in (".", ".."):\n                return True',
     "if not name:\n                return True"),
    ("missing TASK.md counts as open", "        except (OSError, ValueError):\n            return True",
     "        except (OSError, ValueError):\n            return False"),
    ("folder without devproc asks", '            continue\n        try:\n            with open(os.path.join(dp, "CURRENT")',
     '            return True\n        try:\n            with open(os.path.join(dp, "CURRENT")'),
    ("worktree's main checkout not read", "roots = [lines[0], os.path.dirname(lines[1])]", "roots = [lines[0]]"),
    ("mandate ignores the checkout", 'return branch if h.returncode == 0 and h.stdout.decode(errors="replace").strip() == branch else None',
     "return branch"),
    ("mandate ignores its task", 'm.get("task") != name or ', ""),
    ("mandate ignores its branch", ' or m.get("branch") != branch', ""),
    ("mandate allows a default branch", 'or branch in MANDATE_REFUSED_BRANCHES ', ""),
    ("closed task keeps the mandate", 'MANDATE_REFUSED_BRANCHES or (st is not None and st.group(1).lower() != "open")):', "MANDATE_REFUSED_BRANCHES):"),
    ("mandate writes not refused", "    guarded = mandate_write(tool, tin, cwd)", "    guarded = None"),
    ("write tools on the mandate allowed", 'if os.path.basename(full).startswith(PROTECTED_FILES) and', "if False and"),
    ("tag gated too",'if kind == "commit" and NO_TASK_ASK', 'if kind in ("commit", "tag") and NO_TASK_ASK'),
    ("scan-text always clean", '        return sc.lines("", label, text), "text scanned" + sc.note()', '        return [], "text scanned"'),
    ("matched text echoed", '                    out.append(name)\n                    break', '                    out.append(name + " " + m.group(0))\n                    break'),
    ("others' commits: identity checked", "        if own is None or h in own:", "        if True:"),
    ("lightweight tag: tagger checked", "            if annotated:", "            if True:"),
    ("asset types not allowed", '    if name == "binary-file":\n        return any(', '    if name == "binary-file":\n        return False and any('),
    ("-diff text not read", "        if data is not None and len(data) <= MAX_FILE_BYTES and", "        if False and"),
    ("piped stdin read as empty", '        return "\\n".join(stdin) if stdin else None', '        return "\\n".join(stdin)'),
    ("here-string ignored", '            if a == "<<<" and nxt is not None:\n                stdin.append(nxt)', '            if False:\n                pass'),
    ("no repo passes", '            raise ScanError("not a git repository, or a folder', '            return None\n            raise ScanError("not a git repository, or a folder'),
    ("env identity ignored", "        idn = [m.group(4) for m in map(IDENTITY_ENV.match, toks[:i]) if m]", "        idn = []"),
    ("-c identity ignored", "                        idn.append(m.group(3))", "                        pass"),
    ("commit alias ignored", "                if exp and exp[0] in GIT_KINDS:", "                if False:"),
    ('merge not scanned', 'GIT_KINDS = ("commit", "tag", "merge", "notes", "commit-tree")', 'GIT_KINDS = ("commit", "tag", "notes", "commit-tree")'),
    ('notes call not scanned', 'GIT_KINDS = ("commit", "tag", "merge", "notes", "commit-tree")', 'GIT_KINDS = ("commit", "tag", "merge", "commit-tree")'),
    ('notes refs not pushed-scanned', '(["--glob=refs/notes/*"] if notes else [])', '[]'),
    ('gh api POST not asked', 'writes = method not in (None, "GET") or (bool(fields) and method is None)', 'writes = method not in (None, "GET")'),
    ("gh option values taken as words", '            k += 2 if ("=" not in a and a in GH_TAKES) else 1', '            k += 1'),
    ("mcp hyphen server missed", 'forgejo)([_-]|$)")', 'forgejo)(_|$)")'),
    ("HEAD push branch name missed", "                    names.add(r.stdout.decode(errors=\"replace\").strip())", "                    pass"),
    ("paths not masked", "                masked[p] = self.mask(p)", "                masked[p] = p"),
    ("well-known uuids flagged", "or bool(KNOWN_UUID.fullmatch(t))", "or False"),
    ("project-file uuids flagged", "                or any(fnmatch.fnmatch(path.lower(), g) for g in UUID_FILES))", "                or False)"),
    ("bare /home/x flagged", 'return who.lower() in PLACEHOLDER_USERS or not s.endswith(("/", "\\\\"))', 'return who.lower() in PLACEHOLDER_USERS'),
    ("any word runs as a command", "        i = cmd_start(toks)\n", "        i = next((j for j, x in enumerate(toks) if base(x) in ('git', 'gh')), cmd_start(toks))\n"),
    ("shell keywords hide a commit", "    while i < len(toks) and (toks[i] in KEYWORDS or", "    while i < len(toks) and (False or"),
    ("text commands run git", "    if i >= len(toks) or base(toks[i]) in TEXT_CMDS:", "    if i >= len(toks):"),
    ("wrapper options end the search", "        if k > i and base(toks[i]) not in WRAPPERS:", "        if k > i:"),
    ("/dev/stdin read as a file", 'STDIN_PATHS = ("-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0")', 'STDIN_PATHS = ("-",)'),
    ("heredoc-written file ignored", "    if full in WRITTEN:\n        return WRITTEN[full]", "    if False:\n        pass"),
    ('any heredoc is commit text', '        if re.search(r"\\b(git|gh)\\b|\\b[A-Za-z_][A-Za-z0-9_]*=[\\"\']?\\$\\(|^\\s*read\\b", line):\n', '        if True:\n'),
    ("commit-tree not scanned", 'GIT_KINDS = ("commit", "tag", "merge", "notes", "commit-tree")', 'GIT_KINDS = ("commit", "tag", "merge", "notes")'),
    ("graphql query asks", '                writes = any(re.search(r"\\bmutation\\b", f) for f in fields)', '                writes = bool(fields)'),
    ("-X GET with fields asks", "writes = method not in (None, \"GET\") or (bool(fields) and method is None)", "writes = method not in (None, \"GET\") or bool(fields)"),
    ('-d takes a value everywhere', 'if not eq and (name in GH_TAKES or (name == "-d" and group in ("gist", "repo"))\n', 'if not eq and (name in GH_TAKES or name == "-d"\n'),
    ("notes always in push scan", '            notes = mode == "history" or any("refs/notes" in a for a in args)', '            notes = True'),
    ("1 MB read cap", "MAX_FILE_BYTES = 20 * 1024 * 1024", "MAX_FILE_BYTES = 1024 * 1024"),
    ("repo -d not read", 'if not eq and (name in GH_TAKES or (name == "-d" and group in ("gist", "repo"))\n', 'if not eq and (name in GH_TAKES or (name == "-d" and group in ("gist",))\n'),
    ('heredoc in a variable dropped', '        if re.search(r"\\b(git|gh)\\b|\\b[A-Za-z_][A-Za-z0-9_]*=[\\"\']?\\$\\(|^\\s*read\\b", line):\n', '        if re.search(r"\\b(git|gh)\\b", line):\n'),
    ("-XDELETE not read", "                elif name.startswith(\"-X\") and len(name) > 2:", "                elif False:"),
    ("graphql file mutation missed", "                    fields.append(body)\n", "\n"),
    ("flock not a wrapper", '            "flock", "setsid", "unbuffer", "chronic"}', '            "setsid", "unbuffer", "chronic"}'),
    ("wrapper then text command", "        if k > i and b in TEXT_CMDS:\n            return None", "        if False:\n            return None"),
    ("stale mandate kept between calls", "        if dp:\n            burn_stale_mandate(dp)\n", "        if False:\n            burn_stale_mandate(dp)\n"),
    ("closed task's mandate not stale", '    if st is not None and st.group(1).lower() != "open":\n        # item 36',
     "    if False:\n        # item 36"),
    ("another task's mandate not stale", "    if not isinstance(m, dict) or not name or m.get(\"task\") != name:\n        return True\n",
     "    if not isinstance(m, dict) or not name:\n        return True\n"),
    ("any mandate burned", "        if mandate_stale(dp, name):\n            try:  # item 33 (D-02)",
     "        if True:\n            try:  # item 33 (D-02)"),
    ("mandate repo not pinned", "        if not m.get(\"repo\") or m.get(\"repo\") != os.path.realpath(lines[1]):\n            return None\n", ""),
    ("deploy branch mandate accepted", "MANDATE_REFUSED_BRANCHES = (\"main\", \"master\", \"develop\",", "MANDATE_REFUSED_BRANCHES = (\"main\", \"master\", \"x-develop\","),
    ('push leak not scanned', '        if hits:\n            return ("deny", "devproc (P8): push blocked. leak scan', '        if False:\n            return ("deny", "devproc (P8): push blocked. leak scan'),
    ('pr takes any option', '        elif a == "--draft":\n', '        elif True:\n'),
    # item 23 retargeted this one and six below to the same behaviour after mandate_cmd was restructured for ship
    ('push takes arguments', '    if sub == "push" and args:\n        return ("ask", head + "`devproc push` takes', '    if False:\n        return ("ask", head + "`devproc push` takes'),
    ('dedicated command need not be alone', '    if (len(runs) != 1 or len(segs) != 1 or k != 0\n            or not (word', '    if (False\n            or not (word'),
    # 0.2.16 (item 25): retargeted to the same behaviour after the command got the name `devproc`
    ('any path to the command accepted', '("/" in word and os.path.realpath(os.path.join(cwd, word)) in own)', '("/" in word)'),
    ('any switch on PATH', '    if found and os.path.realpath(found) != OWN_SWITCHES[word]:', '    if False:'),
    ('dedicated command needs no mandate', '    if not branch:\n        return ("ask", head + "no valid', '    if False:\n        return ("ask", head + "no valid'),
    ('only the first push URL checked', '.split() != [m.get("pushurl")]:', '.split()[:1] != [m.get("pushurl")]:'),
    ('the switch allowed from bash', '            if seg is None or switch_sub(seg, k) not in MANDATE_AGENT_SUBS:\n', '            if False:\n'),
    ('on and off allowed to the agent', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship", "gate")', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship", "gate", "on", "off")'),
    ('status refused too', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship", "gate")', 'MANDATE_AGENT_SUBS = ("pause", "push", "pr", "ship", "gate")'),
    ('backquotes and $( ) not followed', '    for inner in re.findall(r"`([^`]*)`", unq) + re.findall(r"\\$\\(([^()]*)\\)", unq):\n        out += switch_runs(inner', '    for inner in []:\n        out += switch_runs(inner'),
    ('single-quoted text read as commands', '    out = []\n    unq = re.sub(r"\'[^\']*\'", "\'\'", stripped)', '    out = []\n    unq = stripped'),
    ('heredoc bodies read as commands', '    stripped, _ = split_heredocs(cmd, cwd)\n    out = []', '    stripped = cmd\n    out = []'),
    ('shell -c not followed', '            elif b in SHELLS and shell_script(seg, k) is not None:', '            elif False:'),
    ('a redirect onto it allowed', '                if redirect or why or not (first in MANDATE_READERS', '                if why or not (first in MANDATE_READERS'),
    ('any command may name it', '                if redirect or why or not (first in MANDATE_READERS or sub in MANDATE_GIT_READS):', '                if redirect or why:'),
    ('git reads may not name it', 'or sub in MANDATE_GIT_READS):\n                    return MANDATE_DENY',
     'or False):\n                    return MANDATE_DENY'),
    ('worktree walk-up not followed', '            if m:\n                dp = os.path.join(os.path.realpath(os.path.join(d, m.group(1)))', '            if False:\n                dp = os.path.join(os.path.realpath(os.path.join(d, m.group(1)))'),
    # item 73 retargeted these three to the same behaviour after the asks got their EXPECTED APPROVAL first line
    ('dedicated push passes without an ask', '        return ("ask", ask_headline("devproc push: push', '        return None\n        return ("ask", ask_headline("devproc push: push'),
    ('dedicated pr passes without an ask', '    return ("ask", ask_headline("devproc pr: open the PR of', '    return None\n    return ("ask", ask_headline("devproc pr: open the PR of'),
    ('push --dry-run asks', '        if dry:\n            return None\n        return ("ask", ask_headline("devproc push', '        if False:\n            return None\n        return ("ask", ask_headline("devproc push'),
    ('pr --dry-run asks', '    if dry:\n        return None\n    # the agent writes the title', '    if False:\n        return None\n    # the agent writes the title'),
    ('text fed to a shell not checked', '    if FED_TO_SHELL.search(cmd) and SWITCH_TEXT.search(cmd):\n        return [(None, None)]', '    if False:\n        return [(None, None)]'),
    ('shell script argument not checked', '            elif b in WRAPPERS or b in SHELLS or re.match(r"^python[0-9.]*$", b):', '            elif b in WRAPPERS or re.match(r"^python[0-9.]*$", b):'),
    ('script named through $( ) not checked', '(interp and (any(p in t for p in ("devproc-unattended", "unattended.py"))', '(False and (any(p in t for p in ("devproc-unattended", "unattended.py"))'),
    ('git writes may name the mandate', 'MANDATE_GIT_READS = {"grep", "log", "show", "diff", "status", "blame", "ls-files"}', 'MANDATE_GIT_READS = {"grep", "log", "show", "diff", "status", "blame", "ls-files", "stash", "add"}'),
    ('pr text not scanned', '    if pdeny:\n        return ("deny", "\\n".join(pdeny))\n    if dry:', '    if False:\n        return ("deny", "\\n".join(pdeny))\n    if dry:'),
    ('wrappers not skipped', '            elif b in WRAPPERS or b in SHELLS or re.match(r"^python[0-9.]*$", b):', '            elif b in SHELLS or re.match(r"^python[0-9.]*$", b):'),
    # item 23: the unattended commit gate (review round 1 replaced the file-time checks, never released, with
    # the content check: 'changes after the verify ignored', 'deletions after the verify ignored' and 'devproc
    # state counts as a change' became the tree-state defects below)
    ('unattended commit gate not called', '            if kind in ("commit", "merge", "commit-tree"):  # before', '            if False:  # before'),
    ('merge not gated', '            if kind in ("commit", "merge", "commit-tree"):  # before', '            if kind in ("commit", "commit-tree"):  # before'),
    ('commit without a verify run accepted', '        if not runs:\n            return UNATTENDED_COMMIT % "no verify run', '        if not runs:\n            return None and UNATTENDED_COMMIT % "no verify run'),
    ('red verify accepted', '        if red or not any(c == "0" for _, c in codes):', '        if False:'),
    ('verify with no check run accepted', '        if red or not any(c == "0" for _, c in codes):', '        if red:'),
    ('gate outside unattended mode', '        if not os.path.lexists(os.path.join(dp, "UNATTENDED")) or mandate_stale(dp):\n            return None\n        opts, pos', '        if False:\n            return None\n        opts, pos'),
    ('latest run picked by name', '        latest = max(runs)[1]', '        latest = max(runs, key=lambda r: r[1])[1]'),
    ('tree.txt not required', '        if not recorded:\n            return UNATTENDED_COMMIT', '        if False:\n            return UNATTENDED_COMMIT'),
    ('tree state not compared', '        if tree_state(lines[0]) != recorded:', '        if False:'),
    ('tree state ignores the work tree', '    h = hashlib.sha256(base.encode() + b"\\0" + diff.stdout + b"\\0")', '    h = hashlib.sha256(base.encode() + b"\\0")'),
    ('tree state ignores untracked names', '        h.update(b"untracked\\0" + rel + b"\\0")', '        pass'),
    ('devproc state counts as a change', 'NOT_DEVPROC = ":(exclude).claude/devproc"', 'NOT_DEVPROC = ":(exclude).claude/devproc-none"'),
    ('untracked files allowed', '        if untracked:\n            return UNATTENDED_COMMIT', '        if False:\n            return UNATTENDED_COMMIT'),
    ('unstaged changes allowed', '        if not names & {"-a", "--all"} and git(lines[0], "diff", "--quiet"', '        if False and git(lines[0], "diff", "--quiet"'),
    ('commit of some paths allowed', '        if pos or names & PARTIAL_COMMIT:', '        if False:'),
    # review round 2
    ('--pathspec-from-file allowed', '"-i", "--include", "--pathspec-from-file", ', '"-i", "--include", '),
    ('-p allowed', '"--pathspec-from-file", "-p", "--patch", ', '"--pathspec-from-file", '),
    ('--interactive allowed', '"--patch", "--interactive"}', '"--patch"}'),
    ('assume-unchanged allowed', '            if rel and (tag.islower() or', '            if rel and (False or'),
    ('skip-worktree allowed', '(tag == b"S" and os.path.lexists', '(False and os.path.lexists'),
    ('empty tree of SHA-1 only', '        head = git(top, "hash-object", "-t", "tree", os.devnull)', '        head = git(top, "rev-parse", "-q", "--verify", "4b825dc642cb6eb9a060e54bf8d69288fbee4904^{tree}")'),
    # review round 3
    ('short forms of partial-commit options allowed', '        if cut:\n            return UNATTENDED_COMMIT', '        if False:\n            return UNATTENDED_COMMIT'),
    ('sparse checkout blocked', 'os.path.lexists(os.path.join(top, rel))', 'True'),
    ('flag paths read as text', '        for entry in flags.stdout.split(b"\\0"):', '        for entry in flags.stdout.decode(errors="replace").encode().split(b"\\0"):'),
    ('merge and commit-tree allowed', '        if kind != "commit":\n            return UNATTENDED_COMMIT', '        if False:\n            return UNATTENDED_COMMIT'),
    ('dry-run gated', '        if (kind == "commit" and "--dry-run" in names) or', '        if False or'),
    ('ship not an agent command', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship", "gate")', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "gate")'),
    ('ship not routed to the push/PR check', 'if seg is not None and switch_sub(seg, k) in ("push", "pr", "ship")]', 'if seg is not None and switch_sub(seg, k) in ("push", "pr")]'),
    # review round 1 (A-005): the first form left `note` unset for ship, a crash, not a skipped scan
    ('ship skips the leak scan', '    if sub in ("push", "ship"):\n        hits, note = leak_scan', '    if sub == "ship":\n        hits, note = [], "not run"\n    if sub == "push":\n        hits, note = leak_scan'),
    ('ship ask leaves out the PR', 'push_text + "; then " + pr_text + end', 'push_text + end'),
    ('ship ask leaves out the push', '        return ("ask", ask_headline(gist) + head + push_text + "; then "', '        return ("ask", ask_headline(gist) + head + "then "'),
    ('PR title shown unquoted', '    shown = json.dumps(shown[:100] + ("..." if len(shown) > 100 else ""))', '    shown = title'),
    # item 25 / 27 (0.2.16): the switch files, the command's name, other PermissionRequest hooks
    ('python -m unattended not a run', '            elif interp and b == "unattended":  # python -m', '            elif False:  # python -m'),
    ('python -munattended not a run', '                    if re.fullmatch(r"-[A-Za-z]*munattended", seg[k]):', '                    if False:'),
    ('foreign hooks: a broken link read as absent', '        if os.path.lexists(f):  # a broken link', '        if os.path.isfile(f):  # a broken link'),
    ('foreign hooks: plugin.json hook paths not read', '                    elif h is not None:  # a path', '                    elif False:  # a path'),
    ('foreign hooks: inline plugin.json hooks not read', '                    if isinstance(h, dict):  # hooks written inline', '                    if False:  # hooks written inline'),
    ('foreign hooks: a failed check read as found', '        except Exception as e:  # a file that cannot be read', '        except ZeroDivisionError as e:  # a file that cannot be read'),
    ('session start: a failed check silent', '        notes.append(FOREIGN_FAILED % str(e)[:200])', '        pass'),
    ("foreign hooks: plugins not read", '                hook_files = [os.path.join(path, "hooks", "hooks.json")]', '                hook_files = []'),
    ("foreign hooks: another folder's plugin counted", '                if rec.get("projectPath") and os.path.realpath(rec["projectPath"]) != os.path.realpath(target):\n                    continue', '                if False:\n                    continue'),
    ("foreign hooks: disabled plugins counted", '(s.get("enabledPlugins") or {}).items() if v}', '(s.get("enabledPlugins") or {}).items()}'),
    ('session start silent', '        if found:\n            notes.append(FOREIGN_NOTE', '        if False:\n            notes.append(FOREIGN_NOTE'),
    # item 32 (0.2.18): the once-per-version note at session start
    ('version note never said', '    if old == VERSION:\n        return None', '    if True:\n        return None'),
    ('version note at every start', '    if old == VERSION:\n        return None', '    if False:\n        return None'),
    ('version not recorded', '                f.write(VERSION + "\\n")', '                f.write("")'),
    ('recorded value not cleaned', 'old = re.sub(r"[^0-9A-Za-z.+-]", "", f.read(200))[:40]', 'old = f.read(200).strip()'),
    ('state link followed', '            os.replace(tmp, p)', '            shutil.copyfile(tmp, p)\n            os.unlink(tmp)'),
    ('temp file left on a failed record', '            os.unlink(tmp)\n            raise', '            raise'),
    ('a failed record not said', '    except OSError as e:\n        note += " (could not record', '    except ZeroDivisionError as e:\n        note += " (could not record'),
    ('an unreadable state not said', '    except OSError as e:\n        old = "unknown', '    except ZeroDivisionError as e:\n        old = "unknown'),
    ('version note dropped', '        if n:\n                notes.append(n)', '        if False:\n                notes.append(n)'),
    ('state read follows a link', 'os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)', 'os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)'),
    ('state read blocks on a FIFO', 'os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)', 'os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)'),
    ('state read from a non-regular file', '            if not stat.S_ISREG(os.fstat(fd).st_mode):\n', '            if False:\n'),
    ('an empty record read as a first session', '[:40] or "unknown (an empty or unreadable record)"', '[:40]'),
    ('version check skipped after a foreign note', '    if dp:\n        try:\n            n = version_note(dp)', '    if dp and not notes:\n        try:\n            n = version_note(dp)'),
    # item 35: SWITCH_FILES and the Bash pattern also name POSTPASS; the changes below keep it
    ('AUTONOMOUS and PAUSED writable', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS", "RELEASEPASS")', 'SWITCH_FILES = ("UNATTENDED", "PUSHPASS", "POSTPASS", "RELEASEPASS")'),
    ('Bash on PAUSED allowed', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|POSTPASS|RELEASEPASS|CLOSED)[^/\\s]*$"', 'r"(?:^|/)(?:UNATTENDED|PUSHPASS|POSTPASS|RELEASEPASS|CLOSED)[^/\\s]*$"'),
    ('pause not an agent command', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship", "gate")', 'MANDATE_AGENT_SUBS = ("status", "push", "pr", "ship", "gate")'),
    ('devproc not seen as the command', 'MANDATE_PROGS = ("devproc", "devproc-unattended", "unattended.py")', 'MANDATE_PROGS = ("devproc-unattended", "unattended.py")'),
    ('devproc paths read as the command', 'or PROG_TEXT.fullmatch(b))):', 'or "devproc" in t)):'),
    # item 25 (0.2.17): the owner's Push click pass
    ('PUSHPASS writable', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS", "RELEASEPASS")', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "POSTPASS", "RELEASEPASS")'),
    ('Bash on PUSHPASS allowed', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|POSTPASS|RELEASEPASS|CLOSED)[^/\\s]*$"', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|POSTPASS|RELEASEPASS|CLOSED)[^/\\s]*$"'),
    ('pass: whole command not matched', '    m = PLAIN_PUSH.fullmatch(cmd)', '    m = PLAIN_PUSH.match(cmd)'),
    ('pass: refs not compared', ' or p.get("refs") != refs or not common', ' or not common'),
    ('pass: remote not compared', 'if (p.get("remote") != m.group(1) or ', 'if ('),
    ('pass: repo not compared', '            or os.path.realpath(common) != p.get("repo")\n', '\n'),
    ('pass: config not compared', '            or pass_fingerprint(cwd) != p.get("fingerprint")):', '            ):'),
    ('pass: not deleted on use', '        os.remove(path)  # once: a pass', '        pass  # once: a pass'),
    ('pass: expiry not checked', '                                       and time.time() <= m["expires"]):', '                                       and True):'),
    ('pass: task not checked', '            return True  # a push or post pass lasts 10 minutes\n',
     '            return True  # a push or post pass lasts 10 minutes\n        if name == "PUSHPASS":\n            return False\n'),
    ('pass: symlink accepted', '    # not delete cannot be removed below either, so it lets nothing through\n    if os.path.islink(path) or not os.path.isfile(path)',
     '    # not delete cannot be removed below either, so it lets nothing through\n    if not os.path.isfile(path)'),
    ('pass: leak scan not required', '    if len(pushes) == 1 and len(ask) == 1 and ask[0].startswith("leak scan clean"):', '    if len(pushes) == 1:'),
    ('pass: ambiguous ref accepted', '    found = [n for n in names if pass_git(cwd, "rev-parse", "--verify", "-q", n)]\n    return found[0] if len(found) == 1 else None',
     '    found = [n for n in names if pass_git(cwd, "rev-parse", "--verify", "-q", n)]\n    return found[0] if found else None'),
    # item 35 (D-01): CURRENT is not changed while the task it names is not closed
    ('current: guard not called', '    guarded = mandate_write(tool, tin, cwd) or current_write(tool, tin, cwd)',
     '    guarded = mandate_write(tool, tin, cwd)'),
    ('current: parked counts as free', '    return None if status == "closed" else (name, status)',
     '    return None if status in ("closed", "parked") else (name, status)'),
    ('current: no Status line counts as free', '    status = st.group(1).lower() if st else "open"',
     '    status = st.group(1).lower() if st else "closed"'),
    ('current: symlink not resolved', '        for full in (joined, os.path.realpath(joined)):', '        for full in (joined,):'),
    ('current: redirect onto CURRENT allowed', '        if redirect or why or not (current_reader(words) or sub in MANDATE_GIT_READS):\n            return CURRENT_DENY',
     '        if why or not (current_reader(words) or sub in MANDATE_GIT_READS):\n            return CURRENT_DENY'),
    ('current: python -c code not named', '            if i > 0 and seg[i - 1] in INTERPRETER_CODE_FLAGS and code_rx.search(t):',
     '            if False:'),
    ('current: heredoc fed to python allowed', '    if FED_TO_SHELL.search(cmd) and "CURRENT" in cmd:',
     '    if False:'),
    ('current: bare CURRENT after cd not seen', '            held = held or current_held(d if mine else up)',
     '            held = held or current_held(d if mine else None)'),
    ('current: writers not refused', '        if redirect or why or not (current_reader(words) or sub in MANDATE_GIT_READS):\n            return CURRENT_DENY',
     '        if redirect or why:\n            return CURRENT_DENY'),
    # review round 1 (S-1): spellings that hide a protected name
    ('S-1: $PWD path read as its own folder', ' and os.path.lexists(os.path.join(d, "CURRENT"))', ''),
    ('S-1: quotes inside the name not seen', '    if not mentions(cmd, "devproc", "CURRENT") and (os.sep',
     '    if "CURRENT" not in cmd and "devproc" not in cmd and (os.sep'),
    ('S-1: substitution printers allowed', '        if any(stack) and first in SUBST_PRINTERS:', '        if False:'),
    ('S-1: embedded substitution allowed', '            if m and base(m.group(1)) in SUBST_PRINTERS:', '            if False:'),
    ('S-1: globs, braces, variables not seen', '(DYNAMIC_PART.search(last) and t != "$"', '(False and t != "$"'),
    ('S-1: mandate ignores the substitution reason', '                if redirect or why or not (first in MANDATE_READERS',
     '                if redirect or not (first in MANDATE_READERS'),
    ('S-1: messages read as paths', '            if re.search(r"\\s", t) and not embedded:\n                continue',
     '            if False:\n                continue'),
    ('S-1: post interpreter not pinned', ' or toks[:2] != ["python3", "-I"]:', ' or toks[1:2] != ["-I"]:'),
    # item 49: the word-by-word check became PASS_LINE (one line of plain words); the defect now lets any word in
    ('S-1: post words not plain', 'PASS_LINE = re.compile(r"[A-Za-z0-9_./-]+(?: [A-Za-z0-9_./-]+)*")',
     'PASS_LINE = re.compile(r"[^ \\n]+(?: [^ \\n]+)*")'),
    # review round 2 (D-05)
    ('R2: substitution start in the name dropped', ' and t != "$"\n', ' and not t.endswith("$")\n'),
    ('R2: backtick not dynamic', 'DYNAMIC_PART = re.compile(r"[$*?\\[\\]{}`]")', 'DYNAMIC_PART = re.compile(r"[$*?\\[\\]{}]")'),
    ('R2: quotes in the folder name not seen', '    plain = cmd.replace("\'", "").replace(\'"\', "").replace("\\\\", "")',
     '    plain = cmd'),
    ('R2: glob for the folder not seen (CURRENT)', 'mentions(cmd, "devproc", "CURRENT")', 'mentions(cmd, "devproc")'),
    ('R2: glob for the folder not seen (switch files)', 'mentions(cmd, "devproc", "UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS", "RELEASEPASS",\n                         CLOSED_FILE)',
     'mentions(cmd, "devproc")'),
    ('R2: reads with < counted as writes', 'WRITE_REDIRECT = re.compile(r">")', 'WRITE_REDIRECT = re.compile(r"[<>]")'),
    ('R3: >& and <> not writes', 'WRITE_REDIRECT = re.compile(r">")', 'WRITE_REDIRECT = re.compile(r"^(?:>|>>|>\\||&>|&>>)$")'),
    ('R2: shell keywords read as the command', 'SHELL_KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"}',
     'SHELL_KEYWORDS = set()'),
    ('R2: any cd below devproc counts as in the folder', r'''WORKS_IN_DEVPROC = re.compile(r"(?:^|[;&|(\s])(?:cd|pushd)\s+[^\s;&|]*devproc/?(?=$|[\s;&|)])")''',
     r'''WORKS_IN_DEVPROC = re.compile(r"(?:^|[;&|(\s])(?:cd|pushd)\s+[^;&|]*devproc")'''),
    ('R2: a cwd below devproc counts as in the folder', '    return os.path.realpath(cwd).endswith(os.sep + os.path.join(".claude", "devproc"))',
     '    return (os.sep + os.path.join(".claude", "devproc")) in os.path.realpath(cwd)'),
    ('R2: test and read not readers', '"echo", "printf", "test", "[", "[[", "read"}', '"echo", "printf"}'),
    ('current: git reads refused', 'or sub in MANDATE_GIT_READS):\n            return CURRENT_DENY',
     'or False):\n            return CURRENT_DENY'),
    ('current: closed task refused too', '    return None if status == "closed" else (name, status)', '    return (name, status)'),
    # item 35: the owner's Post click pass
    ('post: pass not used', '            allowed = post_pass_allow(cmd, cwd)', '            allowed = None'),
    ('post: POSTPASS writable', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS", "RELEASEPASS")',
     'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "RELEASEPASS")'),
    ('post: Bash on POSTPASS allowed', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|POSTPASS|RELEASEPASS|CLOSED)[^/\\s]*$"',
     'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|RELEASEPASS|CLOSED)[^/\\s]*$"'),
    ('post: expiry not checked', '        if name in PASS_FILES and not', '        if name == "PUSHPASS" and not'),
    ('post: item not compared', ' and e.get("id") == toks[3]\n', ' and True\n'),
    ('post: clicked sha not compared', '                  and e.get("sha256") == toks[6] and', '                  and True and'),
    ('post: file not hashed', '    if (entry is None or sha256_file(os.path.join(cwd, toks[4])) != toks[6]\n',
     '    if (entry is None\n'),
    ('post: config not compared', '            or sha256_file(os.path.join(dp, "config.json")) != p.get("config")):', '            ):'),
    ('post: another tracker.py accepted', '    if os.path.realpath(os.path.join(cwd, toks[1])) != own:', '    if False:'),
    ('post: run from a subfolder accepted', '    if not dp or os.path.realpath(dp) != os.path.realpath(os.path.join(cwd, ".claude", "devproc")):',
     '    if not dp:'),
    ('post: symlinked pass accepted', 'start of this call\n    if os.path.islink(path) or not os.path.isfile(path):',
     'start of this call\n    if not os.path.isfile(path):'),
    ('post: not deleted on use', '        os.remove(path)\n        if rest:', '        pass\n        if rest:'),
    ('post: extra words accepted', '    if len(toks) != 7 or toks[2]', '    if len(toks) < 7 or toks[2]'),
    # item 35: commit + push in one Push click
    ('commit+push: pass kind ignored', '    nxt = p.get("next")\n', '    nxt = None\n'),
    ('commit+push: ref not compared', '        if len(names) != (2 if tag else 1) or pass_full_ref(cwd, names[0]) != nxt.get("ref"):', '        if False:'),
    ('commit+push: tree not compared', '        if (not sha or pass_git(cwd, "rev-parse", "--verify", "-q", sha + "^{tree}") != nxt.get("tree")\n',
     '        if (not sha\n'),
    ('commit+push: parent not compared',
     '\n                or (pass_git(cwd, "rev-list", "--parents", "-n", "1", sha) or "").split() != [sha, nxt.get("parent")]):',
     '):'),
    # items 39 + 41: ship --merge --release in the same one ask, each step named
    ('end: the merge not named', '        if merge:\n            r = git(cwd, "rev-parse"', '        if False:\n            r = git(cwd, "rev-parse"'),
    ('end: the release not named', '        if version:\n            shown_v', '        if False:\n            shown_v'),
    # review of items 39 + 41
    ('end: an unread ship option asked', '        elif sub == "ship":  # the one ask', '        elif False:  # the one ask'),
    ('end: release without merge passed', '    if (version or notes) and not (version and notes and merge):',
     '    if False:'),
    ('end: the release title not scanned', '"--title", rel_title, "--notes-file"', '"--notes-file"'),
    ('end: the release title not shown', 'json.dumps(rel_title[:120])', 'json.dumps("")'),
    ('end: the plugin name not read', '        r = git(cwd, "show", "HEAD:" + p)\n        if r.returncode == 0:',
     '        r = git(cwd, "show", "HEAD:" + p)\n        if False:'),
    ('end: draft with merge asked', '    if merge and "--draft" in args:', '    if False:'),
    # item 43: devproc gate, and the decision-time check of /devproc:verify
    ('times: devproc gate denied', '"push", "pr", "ship", "gate")', '"push", "pr", "ship")'),
    ('times: gate lines not checked', '        if section.startswith("gates") and line.strip():',
     '        if False:'),
    ('times: Expected rows not checked', '        elif section.startswith("expected changes") and line.startswith("|"):',
     '        elif False:'),
    ('times: a future time passes', '        if t > now + datetime.timedelta(minutes=1):', '        if False:'),
    ('times: the offset optional', r'ISO_TIME = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)"',
     r'ISO_TIME = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)?"'),
    ('times: an impossible date passes', '            problems.append("%s: not a real date-time: %s" % (where, stamp))\n',
     '            pass\n'),
    ('times: the header row read as a row', '            if row == 1:  # the header', '            if row == 0:  # the header'),
    ('times: a hand-written line after 0.2.23 passes', '            elif not MADE_GATE.search(line):',
     '            elif False:'),
    ('times: no time recorded after 0.2.23 passes', '            if not m or not m.group(1):', '            if not m:'),
    ('times: an amend line ignored', '            if not strict or n in amended:', '            if not strict:'),
    # D-03: lines before 0.2.23's first one, and an older table, are not checked
    ('times: lines before 0.2.23 checked', '            if not strict or n in amended:', '            if n in amended:'),
    ('times: rows under an older table checked', '            if row == 2 or n in amended or not new_table:',
     '            if row == 2 or n in amended:'),
    ('times: an amend by hand counts', r'(?:-(\d+))?: .*\(written by the agent: devproc gate\)$" % ISO_TIME)',
     r'(?:-(\d+))?: .*$" % ISO_TIME)'),
    # review round 3 of item 43
    ('times: an amend outside Gates counts', '        m = AMEND_LINE.match(line) if sec.startswith("gates") else None',
     '        m = AMEND_LINE.match(line)'),
    ('times: an amend without a time counts', r'AMEND_LINE = re.compile(r"^- %s amends lines?',
     r'AMEND_LINE = re.compile(r"^- (?:%s )?amends lines?'),
    ('times: an amend mentioned anywhere counts', r'AMEND_LINE = re.compile(r"^- %s amends lines?',
     r'AMEND_LINE = re.compile(r"^- %s .*amends lines?'),
    ('times: an amend of 51 lines counts', '            if a <= b < k and b - a < AMENDS_SPAN:',
     '            if a <= b < k and b - a <= AMENDS_SPAN:'),
    ('times: a new task not checked from the top',
     '            strict = strict or (section.startswith("gates") and new_table)', '            pass'),
    ('times: a line in another form passes', '                if not line.startswith(GATES_NOTE):',
     '                if False:'),
    ('times: only list lines checked', '        if section.startswith("gates") and line.strip():',
     '        if section.startswith("gates") and line.lstrip()[:1] in ("-", "*", "+"):'),
    ('times: the template note red', '                if not line.startswith(GATES_NOTE):', '                if True:'),
    ('times: a hook marker anywhere counts', r'MADE_GATE = re.compile(r"recorded by the hook(?:; .*)?\)$|',
     r'MADE_GATE = re.compile(r"recorded by the hook|'),
    ('times: a pause line does not start the check',
     r'''NEW_GATE = re.compile(r"; the owner's answer, recorded by the hook\)$|\(written by the agent: devproc (?:gate|pause)\)$")''',
     r'''NEW_GATE = re.compile(r"; the owner's answer, recorded by the hook\)$|\(written by the agent: devproc gate\)$")'''),
    ('times: the date column taken as the last',
     '                date_col = next((k for k, c in enumerate(cells) if c.lower().startswith("date")), len(cells) - 1)',
     '                date_col = len(cells) - 1'),
    ('times: an escaped pipe splits a cell',
     '        return [c.strip() for c in re.split(r"(?<!\\\\)\\|", line.strip().strip("|"))]',
     '        return [c.strip() for c in line.strip().strip("|").split("|")]'),
    ('times: an unread file is clean', '        print("devproc: DECISIONS.md could NOT be read: %s" % e)\n        return 2',
     '        print("devproc: DECISIONS.md could NOT be read: %s" % e)\n        return 0'),
    ('times: an amend may name itself or a later line', '            if a <= b < k and b - a < AMENDS_SPAN:',
     '            if a <= b and b - a < AMENDS_SPAN:'),
    ('times: an amend range of any size', '            if a <= b < k and b - a < AMENDS_SPAN:',
     '            if a <= b < k:'),
    ('times: the pause line read as by hand',
     r'MADE_GATE = re.compile(r"recorded by the hook(?:; .*)?\)$|\(written by the agent: devproc (?:gate|pause)\)$")',
     r'MADE_GATE = re.compile(r"recorded by the hook(?:; .*)?\)$|\(written by the agent: devproc gate\)$")'),
    ('end: the notes file not scanned', '    if not pdeny and notes:', '    if False:'),
    ('end: --merge taken by pr too', '        elif sub == "ship" and a == "--merge":', '        elif a == "--merge":'),
    # item 28 (D-01): git's short forms of long options
    ('28 short forms of commit options not checked',
     '            short = abbreviated_option(kind, [o for o, _ in git_opts(kind, rest)[0]])\n            if short:',
     '            short = None\n            if short:'),
    ('28 alias push options dropped', '                            args = words[1:] + rest  # the alias',
     '                            args = []  # the alias'),
    ('28 shell alias push scanned as plain', '                            args = []  # a shell alias (`!...`), or one that sets git options first\n                            h = "alias" if h == "local" else h',
     '                            args = []  # a shell alias (`!...`), or one that sets git options first'),
    ('28 alias push ask skipped', '        if how == "alias":', '        if False:'),
    ('28 an alias set by the command not asked', '                        args = []  # an alias the command sets or reads itself: it may push, unread\n',
     '                        pass\n'),
    ('28 alias chains not followed', '        sub, tail = exp[0], exp[1:] + tail', '        return None, None'),
    ('28 a commit alias set by the command not asked',
     '                    if seg_how != "remote":\n                        found.append(("commit", repo, rest, "unsure", idn, []))',
     '                    if False:\n                        found.append(("commit", repo, rest, "unsure", idn, []))'),
    ('28 own config: -c not seen', '        if t in ("-c", "--config-env", "--git-dir", "--work-tree") or',
     '        if t in ("--config-env", "--git-dir", "--work-tree") or'),
    ('28 own config: GIT_CONFIG_* not seen', 'OWN_CONFIG_ENV = re.compile(r"^(GIT_(CONFIG\\w*|DIR|WORK_TREE|COMMON_DIR)|HOME|XDG_CONFIG_HOME)=")',
     'OWN_CONFIG_ENV = re.compile(r"^(GIT_(DIR|WORK_TREE|COMMON_DIR)|HOME|XDG_CONFIG_HOME)=")'),
    ('28 own config: HOME not seen', 'OWN_CONFIG_ENV = re.compile(r"^(GIT_(CONFIG\\w*|DIR|WORK_TREE|COMMON_DIR)|HOME|XDG_CONFIG_HOME)=")',
     'OWN_CONFIG_ENV = re.compile(r"^(GIT_(CONFIG\\w*|DIR|WORK_TREE|COMMON_DIR)|XDG_CONFIG_HOME)=")'),
    ('28 own config: GIT_COMMON_DIR not seen', 'OWN_CONFIG_ENV = re.compile(r"^(GIT_(CONFIG\\w*|DIR|WORK_TREE|COMMON_DIR)|HOME|XDG_CONFIG_HOME)=")',
     'OWN_CONFIG_ENV = re.compile(r"^(GIT_(CONFIG\\w*|DIR|WORK_TREE)|HOME|XDG_CONFIG_HOME)=")'),
    ('28 a write to ~/.gitconfig not seen as a config change', r'\bgit\b.*\bconfig\b|gitconfig"', r'\bgit\b.*\bconfig\b"'),
    ('28 a config change not carried into backticks of a commit',
     '        found += find_calls(inner, cwd, depth + 1, how, anywhere)',
     '        found += find_calls(inner, cwd, depth + 1, how, earlier)'),
    ('28 own config: an option value read as the subcommand', '        if t in GIT_OPTS_WITH_ARG:\n            j += 2',
     '        if t in GIT_OPTS_WITH_ARG:\n            j += 1'),
    ('28 an earlier config change not carried to a push', '        prior, earlier = earlier, earlier or changes_config(toks)\n        lead',
     '        prior = earlier\n        lead'),
    ('28 an earlier config change not carried to a commit',
     '        prior, earlier = earlier, earlier or changes_config(toks)  # item 28 (D-03)',
     '        prior = earlier  # item 28 (D-03)'),
    ('28 git config not seen as a config change', r'CONFIG_CHANGE = re.compile(r"\bgit\b.*\bconfig\b|gitconfig"',
     r'CONFIG_CHANGE = re.compile(r"gitconfig"'),
    ('28 a config change not carried into backticks', '        found += find_pushes(inner, cwd, depth + 1, how, anywhere)',
     '        found += find_pushes(inner, cwd, depth + 1, how, earlier)'),
    # not planted: `push` left out of GIT_BUILTINS; it matters only when `git --list-cmds` fails, which the
    # self-test cannot bring about (review round 4)
    ('28 a long alias chain passes', '            return None, "(a chain of more than %d aliases: it may push)" % ALIAS_DEPTH',
     '            return None, None'),
    ('28 git commands not listed', '    return sub in LISTED_CMDS[0]', '    return False'),
    # not planted: dropping the `continue` after the short-form deny; the scan then runs too, but the verdict
    # is a deny either way (an equivalent change, item 28's run gm-28.txt)
    ('28 short forms of push options not checked',
     '        short = abbreviated_option("push", push_option_names(pargs))', '        short = None'),
    ('28 commit --all not read', '"--trailer", "--author", "--all", "--include",', '"--trailer", "--author", "--include",'),
    ('28 commit --dry-run not read', '               "--dry-run", "--pathspec-from-file", "--interactive", "--patch"},',
     '               "--pathspec-from-file", "--interactive", "--patch"},'),
    ('28 push --tags not read', '    "push": {"--tags", "--all", "--mirror", "--follow-tags"}',
     '    "push": {"--all", "--mirror", "--follow-tags"}'),
    ('28 push options with a value not read',
     '| {o for o in PUSH_OPTS_WITH_ARG if o.startswith("--")},', '| set(),'),
    ('28 options that take the next word not read', '    full = GIT_READ_LONG[kind] | (set() if kind == "push" else GIT_LONG_TAKES)',
     '    full = GIT_READ_LONG[kind]'),
    ('28 an exact name taken for a short form', '        if n.startswith("--") and len(n) > 2 and n not in full:',
     '        if n.startswith("--") and len(n) > 2:'),
    ('28 a push value read as an option', '        if a in PUSH_OPTS_WITH_ARG:\n            k += 1\n        elif',
     '        if False:\n            k += 1\n        elif'),
    ('28 a push word after -- read as an option', '        if a == "--":\n            break\n        if a in PUSH_OPTS_WITH_ARG:',
     '        if a in PUSH_OPTS_WITH_ARG:'),
    # item 49: the tag in the commit+push pass, and the release pass
    ('49 tag: the number of refs not checked', '        if len(names) != (2 if tag else 1) or', '        if len(names) < 1 or'),
    ('49 tag: another tag name taken', '        if tag and (pass_full_ref(cwd, names[-1]) != tag or', '        if tag and (False or'),
    # review round 1 of item 49: S-1 (one line), S3 (gh's repo), S4 (the notes file), S6 (cases for every check)
    ('S-1: a post over two lines taken', "    if not PASS_LINE.fullmatch(cmd.strip()):  # S-1: one line, plain words (a "
     "newline ends the shell's command)\n        return None\n    toks = tokenize(cmd.strip())\n    if not toks",
     "    toks = tokenize(cmd.strip())\n    if not toks"),
    ('S-1: a release over two lines taken', "    if not PASS_LINE.fullmatch(cmd.strip()):  # S-1: one line, plain words (a "
     "newline ends the shell's command)\n        return None\n    toks = tokenize(cmd.strip())\n    if (not toks",
     "    toks = tokenize(cmd.strip())\n    if (not toks"),
    ('49 release: GH_REPO not refused', '    if os.environ.get("GH_REPO") or os.environ.get("GH_HOST"):', '    if False:'),
    ('49 release: a symlinked notes file taken', '    if not stat.S_ISREG(st.st_mode):  # a symlink', '    if False:  # a symlink'),
    ('49 release: run from a subfolder taken', '    if not dp or os.path.realpath(dp) != own:', '    if not dp:'),
    ('49 release: a symlinked pass taken', 'a symlink is refused\n    if os.path.islink(path) or not os.path.isfile(path):',
     'a symlink is refused\n    if not os.path.isfile(path):'),
    ('49 release: other remotes not refused', '    if (not remote or (pass_git(cwd, "remote") or "").split() != [remote]\n',
     '    if (not remote\n'),
    ('49 release: the remote\'s tag not compared', '    if found != [pass_git(cwd, "rev-parse", ref)]:\n        return None',
     '    if False:\n        return None'),
    ('49 release: gh-resolved not refused',
     '\n            or pass_git(cwd, "config", "--get-regexp", r"^remote\\..*\\.gh-resolved$") is not None):\n'
     '        return None  # gh\'s repo', '):\n        return None  # gh\'s repo'),
    # review round 2: ls-remote's other matches, a file over the scan's 2 MiB
    ('49 release: a nested ref on the remote taken', ' for ln in lines if ln.split("\\t")[-1] == ref]', ' for ln in lines]'),
    ('49 release: a file over 2 MiB taken', ' or st.st_size > 2 * 1024 * 1024\n', '\n'),
    # review round 3: "-" alone is also refused by decide()'s scan; a dash-led name is caught only here
    ('49 release: a dash-led notes file taken', '    if toks[6] in STDIN_PATHS or toks[6].startswith("-"):',
     '    if toks[6] in STDIN_PATHS:'),
    ('49 release: repo not compared', ' or os.path.realpath(common) != p.get("repo")\n            or not sha or',
     '\n            or not sha or'),
    ('49 tag: a lightweight tag taken', ' or pass_git(cwd, "cat-file", "-t", tag) != "tag"\n', '\n'),
    ('49 tag: a tag on another commit taken',
     '                    or pass_git(cwd, "rev-parse", "--verify", "-q", tag + "^{commit}") != sha):', '                    ):'),
    ('49 release: pass not used', '            allowed = release_pass_allow(cmd, cwd)', '            allowed = None'),
    ('49 release: RELEASEPASS writable', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS", "RELEASEPASS")',
     'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS")'),
    ('49 release: Bash on RELEASEPASS allowed', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|POSTPASS|RELEASEPASS|CLOSED)[^/\\s]*$"',
     'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|POSTPASS|CLOSED)[^/\\s]*$"'),
    ('49 release: expiry not checked', 'PASS_FILES = ("PUSHPASS", "POSTPASS", "RELEASEPASS")', 'PASS_FILES = ("PUSHPASS", "POSTPASS")'),
    ('49 release: the command shape not checked', ' or len(toks) != 7\n', '\n'),
    ('49 release: the tag not compared', ' or p.get("tag") != toks[3] or ', ' or '),
    ('49 release: the notes not compared', '\n            or sha256_file(notes) != p.get("notes")):', '):'),
    ('49 release: config not compared', '    if (pass_fingerprint(cwd) != p.get("fingerprint") or not common', '    if (not common'),
    ('49 release: a lightweight tag taken', '            or not sha or pass_git(cwd, "cat-file", "-t", ref) != "tag"\n',
     '            or not sha\n'),
    ('49 release: the tag\'s commit not compared',
     '            or pass_git(cwd, "rev-parse", "--verify", "-q", sha + "^{tree}") != p.get("tree")\n'
     '            or (pass_git(cwd, "rev-list", "--parents", "-n", "1", sha) or "").split() != [sha, p.get("parent")]):',
     '            ):'),
    ('49 release: not deleted on use', '        os.remove(path)  # once (release)', '        pass  # once (release)'),
    # item 33 (D-02): a burnt mode switch ends its task's Mode line
    # A-040 (item 33): a ruling timed before the click it quotes
    ('A-040: rulings not checked', '    problems.extend(ruling_before_click(lines, amended, os.path.basename(path)))\n',
     ''),
    ('A-040: a ruling at any time passes', '        if times and min(times) > t:', '        if False:'),
    ('A-040: an amended ruling still red', '        if not h or n in amended:', '        if not h:'),
    ('A-040: the answer on its own line not read', '        while a is None and k < len(lines)',
     '        while False and k < len(lines)'),
    ('A-040: a click of another label counts', '        times = [c for c, label in clicks if label == a.group(1)]',
     '        times = [c for c, label in clicks]'),
    # review round 5
    ('A-040: the latest click counts, not the earliest', '        if times and min(times) > t:', '        if times and max(times) > t:'),
    ('A-040: a "- " ruling reads the next entry\'s answer', '            if (h.group(1) == "-" and not nxt[:1].isspace()) or ',
     '            if '),
    ('A-040: a quoted text in the question counts as a click',
     'GATE_CLICK = re.compile(r"^- (%s) [^\\"\\n]*?: (?:typed: )?', 'GATE_CLICK = re.compile(r"^- (%s) .*: (?:typed: )?'),
    ('A-040: the "Owner:" and "(topic): " answers not read', '(?:Answer \\(quoted\\)|Owner\'s answer|Owner|\\)): ',
     '(?:Answer \\(quoted\\)|Owner\'s answer): '),
    ('A-040: a head with the time outside brackets not read', 'RULING_HEAD = re.compile(r"^(###|-) D-\\d+ \\(?(%s)\\)?"',
     'RULING_HEAD = re.compile(r"^(###|-) D-\\d+ \\((%s)\\)"'),
    # item 52 (0.2.40): amend a ruling by its id
    ('52: an amend by id not read', '        if h and n < by_id.get(h.group(1), 0):', '        if False:'),
    ('52: an amend by id written by hand counts',
     'amends (D-\\d+): .*\\(written by the agent: devproc gate\\)$" % ISO_TIME)', 'amends (D-\\d+): .*$" % ISO_TIME)'),
    ('52: an amend of another id counts', '        if h and n < by_id.get(h.group(1), 0):',
     '        if h and n < max(by_id.values(), default=0):'),
    ('52: an amend of a shorter id counts', '        if h and n < by_id.get(h.group(1), 0):',
     '        if h and any(n < k for i, k in by_id.items() if h.group(1).startswith(i)):'),
    ('52: the hint names a line, not the id', 'min(times).isoformat(), line.split()[1]))',
     'min(times).isoformat(), n))'),
    ('33 burn: the Mode line left as it was', '                end_mode_line(dp, name)\n', '                pass\n'),
    ('33 burn: a line of another mode ended too', '        if not words or words[0].strip("`*_.,;:").lower() != mode:',
     '        if not words:'),
    ('33 burn: a quoted Mode word not read', 'words[0].strip("`*_.,;:").lower() != mode', 'words[0].lower() != mode'),
    # S-1 (review round 2 of item 33, D-03): no write through a link, out of tasks/, or into a planted temp name
    ('33 S-1: a linked task folder written', '        if os.path.realpath(tdir) != os.path.join(os.path.realpath(dp), '
     '"tasks", task):\n            return\n', ''),
    ('33 S-1: a linked TASK.md read and replaced',
     '        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n        try:\n            # before fdopen',
     '        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)\n        try:\n            # before fdopen'),
    ('33 S-1: a TASK.md of any size read', '            if st.st_size > 1024 * 1024:', '            if False:'),
    ('33 S-1: an absolute task name read as a path', ' or not task or "/" in task:\n            return',
     ' or not task:\n            return'),
    ('33: the rewritten TASK.md made 0600', '            os.fchmod(fd, stat.S_IMODE(st.st_mode))  # round 3', '            pass  # round 3'),
    ('33 S-1: the temp file at a fixed name, a link there followed',
     '        fd, tmp = tempfile.mkstemp(prefix=".TASK.md.", suffix=".devproc-tmp", dir=tdir)',
     '        tmp = path + ".tmp"\n        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)'),
    ('33 burn: the switch read for the wrong mode', 'MODE_SWITCHES = {"UNATTENDED": "unattended", "AUTONOMOUS": "autonomous"}',
     'MODE_SWITCHES = {"UNATTENDED": "autonomous", "AUTONOMOUS": "unattended"}'),
    # item 59 (D-01 to D-03): verify's spacing check
    ('59 spacing: the option not wired', '    if len(a) in (2, 3) and a[0] == "--check-spacing":',
     '    if False:'),
    ('59 spacing: a hit not red', '    return 1 if bad else 0\n\n\ndef cli_main', '    return 0\n\n\ndef cli_main'),
    ('59 spacing: indentation or trailing spacing counts', 'if r.strip() != a.strip()), None)', 'if r != a), None)'),
    ('59 spacing: lines paired across hunks', '        elif raw.startswith("@@"):\n            flush()\n',
     '        elif raw.startswith("@@"):\n'),
    ('59 spacing: devproc\'s own state checked', '"--ignore-submodules=all", "--", ".", NOT_DEVPROC)',
     '"--ignore-submodules=all", "--", ".")'),
    ('59 spacing: only the staged lines read', 'out = git_out(top, "diff", head.stdout',
     'out = git_out(top, "diff", "--cached", head.stdout'),
    # review round 1 of item 59
    ('59 spacing: the user\'s interHunkContext fuses hunks', '"--inter-hunk-context=0", ', ''),
    ('59 spacing: renames not found', '                  "--find-renames",', '                  "--no-renames",'),
    # review round 2 of item 59
    ('59 spacing: the user\'s external diff tool used', '"--inter-hunk-context=0", "--no-color", "--no-ext-diff", ',
     '"--inter-hunk-context=0", "--no-color", '),
    ('59 spacing: the user\'s textconv filter used', '"--inter-hunk-context=0", "--no-color", "--no-ext-diff", '
     '"--no-textconv",', '"--inter-hunk-context=0", "--no-color", "--no-ext-diff",'),
    ('59 spacing: a newline in a name printed raw', '"ALLOW" if ok else "BAD ", shown, k,',
     '"ALLOW" if ok else "BAD ", path, k,'),
    ('59 spacing: a DECISIONS.md that is not UTF-8 read anyway',
     '    with open(path, encoding="utf-8") as f:\n        for line in f.read().splitlines():',
     '    with open(path, encoding="utf-8", errors="replace") as f:\n        for line in f.read().splitlines():'),
    ('59 spacing: an escaped pipe splits a cell',
     'cells = [c.strip() for c in re.split(r"(?<!\\\\)\\|", line.strip().strip("|"))]\n                if row > 2',
     'cells = [c.strip() for c in line.strip().strip("|").split("|")]\n                if row > 2'),
    ('59 spacing: a file\'s lines flushed under the next file\'s name',
     '        if raw.startswith("diff --git "):\n            flush()\n            in_hunk = False\n',
     '        if raw.startswith("diff --git "):\n            in_hunk = False\n'),
    ('59 spacing: the +++ name not read', '                path = p[2:] if p.startswith("b/") else p\n'
     '        elif raw.startswith("@@"):\n            flush()\n            m = HUNK_HEAD',
     '                pass\n        elif raw.startswith("@@"):\n            flush()\n            m = HUNK_HEAD'),
    ('59 spacing: the tab after a name with a space kept', 'p = c_unquote(raw[4:].rstrip("\\t"))',
     'p = c_unquote(raw[4:])'),
    ('59 spacing: a quoted name not unquoted', '    if len(p) < 2 or p[0] != \'"\' or p[-1] != \'"\':\n        return p',
     '    if True:\n        return p'),
    ('59 spacing: an escaped quote in a name not read', '        if s[i] == "\\\\" and i + 1 < len(s) and s[i + 1] in C_ESCAPES:',
     '        if False:'),
    ('59 spacing: octal bytes in a name not read', '        elif s[i] == "\\\\" and re.match(r"[0-7]{3}", s[i + 1:i + 4]):',
     '        elif False:'),
    ('59 spacing: a tab not spacing', 'SPACING = re.compile(r"\\s+")', 'SPACING = re.compile(r" +")'),
    ('59 spacing: a row that mentions spacing allows', 'len(cells) > 1 and cells[1].lower().startswith("spacing")',
     'len(cells) > 1 and "spacing" in cells[1].lower()'),
    ('59 spacing: the line number off by one', 'in_hunk, n = m is not None, int(m.group(1)) if m else 0',
     'in_hunk, n = m is not None, int(m.group(1)) + 1 if m else 0'),
    ('59 spacing: a later added line not counted', '            added.append((n, raw[1:]))\n            n += 1\n',
     '            added.append((n, raw[1:]))\n'),
    ('59 spacing: any row allows', 'len(cells) > 1 and cells[1].lower().startswith("spacing")', 'len(cells) > 1'),
    ('59 spacing: a row in any section allows', 'elif line.startswith("|") and section.startswith("expected changes"):',
     'elif line.startswith("|"):'),
    ('59 spacing: a row naming a longer path allows', r're.compile(r"(?<![\w./-])%s(?![\w./-])" % re.escape(path))',
     're.compile(re.escape(path))'),
    ('59 spacing: a missing DECISIONS.md read as no rows', 'allowed = spacing_allowed(a[1]) if len(a) == 2 else []',
     'allowed = spacing_allowed(a[1]) if len(a) == 2 and os.path.isfile(a[1]) else []'),
    ('59 spacing: an allowed hit not said', '"ALLOW" if ok else "BAD "', '"BAD " if ok else "BAD "'),
    # item 36 (D-01): the CLOSED record frees CURRENT, is protected, and keeps the close click's post pass
    ('36 close: any record frees CURRENT', '        if name in closed and status == "closed":',
     '        if True:'),
    ('36 close: a reopened task freed by its record', '        if name in closed and status == "closed":',
     '        if name in closed:'),
    ('36 close: the Status line read with a record', '    if os.path.lexists(record):\n', '    if False:\n'),
    ('36 close: an unreadable record frees CURRENT',
     '            return (name, "not readable as closed (the CLOSED record cannot be read)")', '            return None'),
    ('36 close: a linked record followed', '    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n'
     '    try:\n        if not stat.S_ISREG(os.fstat(fd).st_mode):\n            raise OSError("not a regular file")\n'
     '        f = os.fdopen', '    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)\n    try:\n'
     '        if False:\n            raise OSError("not a regular file")\n        f = os.fdopen'),
    ('36 close: CLOSED not protected from Write', 'PROTECTED_FILES = SWITCH_FILES + (CLOSED_FILE,)',
     'PROTECTED_FILES = SWITCH_FILES'),
    ('36 close: CLOSED not in the name check', '|RELEASEPASS|CLOSED)[^/\\s]*$")', '|RELEASEPASS)[^/\\s]*$")'),
    ('36 close: the close click\'s pass gone at the close',
     '        if path.endswith(os.sep + "POSTPASS") and m.get("closes") is True:\n', '        if False:\n'),
    ('36 close: a closing pass kept without the record',
     '                return name not in closed_tasks(os.path.join(dp, CLOSED_FILE))', '                return False'),
    ('36 read: $(< ) not a reader', '    return words[:1] == ["(<"] and len(words) == 2', '    return False'),
    ('36 read: $(< ) with more words a reader', '    return words[:1] == ["(<"] and len(words) == 2',
     '    return words[:1] == ["(<"]'),
    # S-1 (D-02), S-2 (D-05): the awk and sed readers are gone; planted back, their reads and writes must turn red
    ('S-1 read: awk taken as a reader', '    if words and base(words[0]) in MANDATE_READERS:',
     '    if words and base(words[0]) in MANDATE_READERS | {"awk", "gawk"}:'),
    ('S-2 read: sed taken as a reader', '    if words and base(words[0]) in MANDATE_READERS:',
     '    if words and base(words[0]) in MANDATE_READERS | {"sed"}:'),
    # item 42 (D-01): several posts in one pass, each once; --done only for a post the click set Done
    ('42 post: --done not read', '    done = len(toks) == 8 and toks[7] == "--done"', '    done = False'),
    ('42 post: the Done flag not matched', ' and bool(e.get("done")) == done), None)', '), None)'),
    ('42 post: the posts left not kept', '        if rest:\n            write_pass(dp, path, dict(p, posts=rest))',
     '        if False:\n            write_pass(dp, path, dict(p, posts=rest))'),
    ('42 post: a used post kept', '    rest = [e for e in posts if e is not entry]', '    rest = posts'),
    ('42 post: an older pass refused', '[{"id": p.get("id"), "sha256": p.get("sha256"), "done": False}] if isinstance(p, dict) else [])',
     '[] if isinstance(p, dict) else [])'),
    # item 73: the asks of devproc ship, push and pr start with the gist, in the EXPECTED APPROVAL form
    ('73 push ask without its first line', '        return ("ask", ask_headline("devproc push: push %s to origin" % plain_name(branch)) + head',
     '        return ("ask", head'),
    ('73 pr ask without its first line', '    return ("ask", ask_headline("devproc pr: open the PR of %s %s" % (plain_name(branch), pr_to))\n            + head',
     '    return ("ask", head'),
    ('73 ship ask without its first line', 'ask_headline(gist) + head + push_text', 'head + push_text'),
    ('73 ship first line: the merge not named', '            gist += ", merge %s to %s" % (plain_name(base), sha)\n', '\n'),
    ('73 ship first line: the release not named', '            gist += ", release v%s" % plain_name(version)\n', '\n'),
    # review 1: the base named only when the PR goes there (--base, or --merge's base); the sha, the cut sign, the start
    ('73 first line: a base named when gh picks it', 'pr_to = ("to %s" % plain_name(base)) if merge or "--base" in words[5::2] else',
     'pr_to = ("to %s" % plain_name(base)) if True else'),
    ('73 first line: --base not named', 'pr_to = ("to %s" % plain_name(base)) if merge or "--base" in words[5::2] else',
     'pr_to = ("to %s" % plain_name(base)) if merge else'),
    ('73 first line: --merge\'s base not named', 'pr_to = ("to %s" % plain_name(base)) if merge or "--base" in words[5::2] else',
     'pr_to = ("to %s" % plain_name(base)) if "--base" in words[5::2] else'),
    ('73 ship first line: the sha not named', '", merge %s to %s" % (plain_name(base), sha)', '", merge %s to %s" % (plain_name(base), "HEAD")'),
    ('73 first line: an odd name shown as is', '    if PLAIN_NAME_RX.fullmatch(s):\n        return s', '    if True:\n        return s'),
    ('73 first line: a cut without a sign', '    return json.dumps(one[:60] + ("..." if len(one) > 60 else ""))', '    return json.dumps(one[:60])'),
    ('73 first line: no line break after it', '    return "EXPECTED APPROVAL: %s.\\n" % gist', '    return "EXPECTED APPROVAL: %s. " % gist'),
    ('73 first line: text before it', '    return "EXPECTED APPROVAL: %s.\\n" % gist', '    return "devproc: EXPECTED APPROVAL: %s.\\n" % gist'),
]


def git(*args):
    return subprocess.run(["git", "-C", REPO] + list(args), capture_output=True, text=True)


def latest_tag():
    r = git("describe", "--tags", "--abbrev=0", "--match", "v*")
    return r.stdout.strip() if r.returncode == 0 else ""


def changed_lines(ref, path):
    """Lines of path (as it is now) added or changed since ref; a deletion marks the lines on both
    sides of it. None if git cannot tell."""
    r = git("-c", "diff.noprefix=false", "diff", "-U0", "--no-color", "--no-ext-diff", ref, "--", path)
    if r.returncode != 0:
        return None
    lines = set()
    for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", r.stdout, re.M):
        start, n = int(m.group(1)), int(m.group(2) or 1)
        lines.update(range(start, start + n) if n else (start, start + 1))
    return lines


def mutants_at(ref):
    """This file's MUTANTS list as it was at ref; an empty list if it did not exist or cannot be read."""
    r = git("show", "%s:tests/guard-mutants.py" % ref)
    if r.returncode != 0:
        return []
    for node in ast.parse(r.stdout).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "MUTANTS":
            try:
                return ast.literal_eval(node.value)
            except ValueError:
                return []
    return []


def on_lines(src, old, lines):
    if src.count(old) != 1:
        return True  # kept, so the run reports that it does not apply
    first = src.count("\n", 0, src.index(old)) + 1
    return any(i in lines for i in range(first, first + old.count("\n") + 1))


def pick_changed(ref, src):
    """The mutants a change since ref can affect, or None if git cannot tell."""
    guard_lines = changed_lines(ref, os.path.relpath(os.path.abspath(GUARD), REPO))
    # the self-test, and the files it runs through the copy's links (tracker.py, bin/, plugin.json):
    # a change there can change a case's result, so any mutant may now survive
    others = [changed_lines(ref, p) for p in (os.path.relpath(SELFTEST, REPO), "plugin/scripts/tracker.py",
                                               "plugin/bin", "plugin/.claude-plugin/plugin.json")]
    if guard_lines is None or None in others:
        return None
    if any(others):
        return list(MUTANTS)
    before = {tuple(m) for m in mutants_at(ref)}
    return [m for m in MUTANTS if tuple(m) not in before or on_lines(src, m[1], guard_lines)]


SLOTS = queue.Queue()  # item 48: the free worker slots; each has its own saved setup and fixed folder


def slot_paths(tmp, k):
    """Slot k's SELFTEST_TMP and its saved setup."""
    return os.path.join(tmp, "slot%d" % k), os.path.join(tmp, "setup%d" % k)


def remove_tree(p):
    """Remove p, read-only folders included (a case makes a devproc folder read-only; a self-test that crashed
    leaves its folder behind)."""
    if not os.path.lexists(p):
        return
    for root, _dirs, _files in os.walk(p):
        try:
            os.chmod(root, os.stat(root).st_mode | stat.S_IWUSR | stat.S_IXUSR)
        except OSError:
            pass
    shutil.rmtree(p, ignore_errors=True)


def selftest_env(**kw):
    """The environment of a self-test run: the caller's, without any SELFTEST_ setting of its own."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("SELFTEST_")}
    env.update(kw)
    return env


BUILT = {}  # slot -> (wall clock, monotonic clock) when its setup's build began; None: build it again
BASE = []  # the unchanged guard's copy the setups are built with: guard.py, the folder to start in
# the setup's click passes last PASS_LIFE s from its build (the self-test refuses a setup older than 420 s): a
# slot's setup is built again once it is older than REBUILD_AGE, before a self-test loads it, and a self-test is
# stopped as hung PASS_MARGIN s before its setup's passes run out (a run that outlives them would turn the allow
# cases red: a false catch, review round 2)
PASS_LIFE, PASS_MARGIN, REBUILD_AGE = 600, 60, 240
BUILD_TIMEOUT = 600
LIVE, LIVE_LOCK = set(), threading.Lock()  # the self-test and build processes running now
STOPPING = threading.Event()  # set by kill_live: no new process starts after it


class Stopped(Exception):
    """The run is being stopped (an interrupt or an error): no new self-test or build starts."""


def kill_group(p):
    """Kill the process group p started (start_new_session: its own), while p is not yet reaped."""
    if p.returncode is None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def kill_live():
    """Kill every running self-test's and build's group (an interrupt reaches only the main thread), and start no
    new one."""
    with LIVE_LOCK:
        STOPPING.set()
        live = list(LIVE)
    for p in live:
        kill_group(p)


def run_group(args, cwd, env, timeout):
    """subprocess.run in a session of its own: on a timeout the whole group is killed (the guard's and git's
    children too), so nothing keeps writing into a slot the next self-test gets; kill_live() kills it on an
    interrupt."""
    with LIVE_LOCK:
        if STOPPING.is_set():
            raise Stopped()
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                             text=True, cwd=cwd, env=env, start_new_session=True)
        LIVE.add(p)
    try:
        out, err = p.communicate(timeout=timeout)
    except BaseException:
        kill_group(p)
        p.communicate()
        raise
    finally:
        with LIVE_LOCK:
            LIVE.discard(p)
    return subprocess.CompletedProcess(args, p.returncode, out, err)


def pass_time_left(k):
    """Seconds slot k's setup passes still have, less the margin."""
    return BUILT[k][0] + PASS_LIFE - PASS_MARGIN - time.time()


def clock_jumped(k):
    """The wall clock moved apart from the monotonic one since slot k's build (the passes run on the wall clock)."""
    wall, mono = BUILT[k]
    return abs((time.time() - wall) - (time.monotonic() - mono)) > 30


def build_one(tmp, k):
    """Slot k's setup, built with the unchanged guard and saved; None, or what went wrong."""
    g, cwd = BASE
    slot, setup = slot_paths(tmp, k)
    remove_tree(slot)
    remove_tree(setup)
    BUILT[k] = (time.time(), time.monotonic())
    try:
        r = run_group([sys.executable, "-I", SELFTEST, g], cwd,
                      selftest_env(SELFTEST_TMP=slot, SELFTEST_SETUP_SAVE=setup, SELFTEST_SETUP_ONLY="1"), BUILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        BUILT[k] = None
        return "slot %d: the setup build did not end within %d s" % (k, BUILD_TIMEOUT)
    except BaseException:  # stopped, or the build could not start: its setup is gone, build it again
        BUILT[k] = None
        raise
    if r.returncode == 0 and os.path.isfile(os.path.join(setup, "setup.json")) and not os.path.lexists(slot):
        return None
    BUILT[k] = None
    return "slot %d: exit %d (%s)" % (k, r.returncode, ((r.stdout + r.stderr).strip().splitlines() or ["no output"])[-1])


def control_in(tmp, k):
    """The unchanged guard in slot k's loaded setup (item 34, A-022: a red case from the setup would make every
    mutant look caught): (True, its last line), or (False, what went wrong)."""
    g, cwd = BASE
    slot, setup = slot_paths(tmp, k)
    remove_tree(slot)
    try:
        r = run_group([sys.executable, "-I", SELFTEST, g], cwd,
                      selftest_env(SELFTEST_FAIL_FAST="1", SELFTEST_JOBS="1", SELFTEST_TMP=slot,
                                   SELFTEST_SETUP_LOAD=setup), max(1, min(600, pass_time_left(k))))
    except subprocess.TimeoutExpired as e:
        return False, "slot %d: the control did not end within %d s" % (k, e.timeout)
    last = ((r.stdout + r.stderr).strip().splitlines() or ["no output"])[-1]
    if r.returncode != 0 or clock_jumped(k):
        first = next((l for l in r.stdout.splitlines() if l.startswith("BAD  ")), last)
        return False, "slot %d: selftest exit %d%s (%s)" % (k, r.returncode, ", the clock jumped" if clock_jumped(k)
                                                            else "", first[:140])
    return True, last


def build_setups(tmp, n, src):
    """Item 48: the self-test's setup, built once per slot with the unchanged guard and saved. Returns the
    failures (empty when every slot's setup was saved)."""
    BASE[:] = guard_copy(tmp, "base", src)
    with concurrent.futures.ThreadPoolExecutor(n) as pool:
        try:
            return [e for e in pool.map(lambda k: build_one(tmp, k), range(n)) if e]
        except BaseException:  # Ctrl-C: the builds are killed, not waited for
            kill_live()
            raise


def guard_copy(tmp, i, text):
    """A copy of the plugin's guard (text as its guard.py) with what the self-test runs through beside it."""
    d = os.path.join(tmp, "m%s" % i)
    os.makedirs(os.path.join(d, "scripts"))
    # the plugin's bin/ beside the copy, as in the plugin: the unattended cases need its devproc-unattended
    os.symlink(os.path.join(os.path.dirname(GUARD), "..", "bin"), os.path.join(d, "bin"))
    # its .claude-plugin/plugin.json too: the session-start case "version is plugin.json's" (item 37) reads it
    os.symlink(os.path.join(os.path.dirname(GUARD), "..", ".claude-plugin"), os.path.join(d, ".claude-plugin"))
    # and tracker.py beside it: the Post click cases (item 35) run devproc's own tracker.py next to the guard
    os.symlink(os.path.join(os.path.dirname(os.path.abspath(GUARD)), "tracker.py"),
               os.path.join(d, "scripts", "tracker.py"))
    g = os.path.join(d, "scripts", "guard.py")
    with open(g, "w") as f:
        f.write(text)
    cwd = os.path.join(d, "cwd")  # never the caller's folder: it may be a live devproc folder (M-10)
    os.makedirs(cwd)
    return g, cwd


def run_one(tmp, i, label, old, new, src):
    """One mutant: a copy of the guard with one change, the self-test against it from a scratch folder, in a
    free slot's saved setup."""
    if src.count(old) != 1:
        return label, None, "the change does not apply (found %d times)" % src.count(old)
    g, cwd = guard_copy(tmp, i, src.replace(old, new))
    k = SLOTS.get()
    try:
        if BUILT[k] is None or time.monotonic() - BUILT[k][1] > REBUILD_AGE:  # its passes would run out: build again
            e = build_one(tmp, k)
            if e:
                return label, "error", "the setup could not be built again: %s" % e
            ok, line = control_in(tmp, k)  # a rebuilt setup is proven like the first one
            if not ok:
                BUILT[k] = None
                return label, "error", "the rebuilt setup fails the control: %s" % line
        slot, setup = slot_paths(tmp, k)
        remove_tree(slot)  # left by a self-test that crashed
        env = selftest_env(SELFTEST_FAIL_FAST="1", SELFTEST_JOBS="1", SELFTEST_TMP=slot, SELFTEST_SETUP_LOAD=setup,
                           SELFTEST_FIRST=HINTS.get(hint_key(label, old, new), ""))
        r = run_group([sys.executable, "-I", SELFTEST, g], cwd, env, max(1, min(600, pass_time_left(k))))
        if clock_jumped(k):
            BUILT[k] = None  # the next self-test in this slot gets a setup built on the clock as it is now
            return label, "error", "the clock jumped during the run: its setup's passes are not to be trusted"
    finally:
        SLOTS.put(k)
    first = next((l for l in r.stdout.splitlines() if l.startswith("BAD  ")), None)
    last = (r.stdout.strip().splitlines() or ["no output"])[-1]
    if r.returncode == 1 and first is None:  # exit 1 with no red case: a crash, not a catch (M-02)
        err = (r.stderr.strip().splitlines() or ["no stderr"])[-1]
        return label, "crashed", "selftest exit 1 with no red case (%s)" % err
    if (r.returncode == 1 and any(c in first for c in CRASH_MARKS)) or "Traceback" in r.stderr:
        # item 45: the first red case is the copy crashing (a Traceback, the guard's exit, or the guard's own
        # error handler turning an exception into an ask), or the self-test itself did: no catch (M-02)
        return label, "crashed", "the first red case is a crash: %s" % (first or last)[:160]
    m = RED_CASE.match(first or "")
    if r.returncode == 1 and m:  # only a clean catch becomes a hint
        HINTS[hint_key(label, old, new)] = m.group(1)
    return label, r.returncode, "%s" % (first or last)


def run_safe(*args):
    """run_one; an error or a timeout is that mutant's result, never a lost run."""
    try:
        return run_one(*args)
    except subprocess.TimeoutExpired as e:
        return args[2], "hung", "the self-test did not end within %d s (its setup's passes run out after that)" % e.timeout
    except Exception as e:  # noqa: BLE001 - reported as this mutant's result
        return args[2], "error", "%s: %s" % (type(e).__name__, e)


def main(argv):
    jobs, ref = os.cpu_count() or 2, None
    it = iter(argv)
    for a in it:
        if a == "-j":
            j = next(it, "")
            jobs = int(j) if j.isdigit() else 0
        elif a == "--changed":
            ref = ""
        elif a.startswith("--changed="):
            ref = a.split("=", 1)[1]
            if ref.startswith("-"):  # git would read it as an option
                print(USAGE)
                return 2
        else:
            print(USAGE)
            return 2
    if jobs < 1:
        print(USAGE)
        return 2
    src = open(GUARD).read()
    picked = list(MUTANTS)
    if ref is not None:
        ref = ref or latest_tag()
        picked = pick_changed(ref, src) if ref else None
        if picked is None:
            print("--changed: git cannot diff against %s (name a ref: --changed=REF)" % (ref or "a v* tag"))
            return 2
        print("--changed since %s: %d of %d mutant(s)" % (ref, len(picked), len(MUTANTS)), flush=True)
    if not picked:
        return 0
    # M-20, A-038 (item 33): every picked defect's text occurs exactly once, checked before anything runs
    missing = [(m[0], src.count(m[1])) for m in picked if src.count(m[1]) != 1]
    if missing:
        for label, k in missing:
            print("BAD  %-40s broken: the change does not apply (found %d times)" % (label, k))
        print("guard mutants: not run, %d planted defect(s) do not apply" % len(missing))
        return 1
    index = {tuple(m): i for i, m in enumerate(MUTANTS, 1)}
    try:  # item 45: the last run's catching cases (a bad or missing file: no hints)
        with open(HINTS_FILE, encoding="utf-8") as f:
            HINTS.update({k: v for k, v in json.load(f).items() if isinstance(k, str) and isinstance(v, str)})
    except (OSError, ValueError, AttributeError):
        pass
    tmp = tempfile.mkdtemp(prefix="devproc-guard-mutants-")
    survived, broken = [], []
    t0 = time.time()
    try:
        n = min(jobs, len(picked))
        failed = build_setups(tmp, n, src)
        print("%s  %-40s %s" % ("BAD" if failed else "ok ", "setup: built once per slot", failed[0] if failed
                                else "%d slot(s), %.0f s" % (n, time.time() - t0)), flush=True)
        if failed:
            print("guard mutants: not run, the self-test's setup could not be built")
            return 1
        # control: the unchanged guard in the same setup must pass, or a red case comes from the setup
        # (a file missing beside the copy) and every mutant would look caught (item 34, A-022); item 48: in each
        # slot's loaded setup, all at once (and again after each rebuild)
        with concurrent.futures.ThreadPoolExecutor(n) as cpool:
            try:
                ctrl = list(cpool.map(lambda k: control_in(tmp, k), range(n)))
            except BaseException:  # Ctrl-C: the controls are killed, not waited for
                kill_live()
                raise
        red = [line for ok, line in ctrl if not ok]
        print("%s  %-40s %s" % ("BAD" if red else "ok ", "control: unchanged guard",
                                red[0] if red else "selftest exit 0 in %d slot(s) (%s)" % (n, ctrl[0][1][:120])),
              flush=True)
        if red:
            print("guard mutants: not run, the unchanged guard fails the self-test in this setup")
            return 1
        for k in range(n):
            SLOTS.put(k)
        pool = concurrent.futures.ThreadPoolExecutor(n)
        try:
            futs = [pool.submit(run_safe, tmp, index[tuple(m)], m[0], m[1], m[2], src) for m in picked]
            for fut in futs:  # in list order, as each finishes
                label, rc, line = fut.result()
                if not isinstance(rc, int):  # does not apply, crashed, hung, error: not a catch
                    broken.append(label)
                    print("BAD  %-40s %s: %s" % (label, rc or "broken", line[:160]), flush=True)
                    continue
                ok = rc == 1
                if not ok:
                    survived.append(label)
                print("%s  %-40s selftest exit %d (%s)" % ("ok " if ok else "BAD", label, rc, line[:160]), flush=True)
        except BaseException:  # Ctrl-C or an error: the running self-tests are killed, not waited for
            kill_live()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)  # Ctrl-C: queued mutants are not started
    finally:
        kill_live()  # nothing of this run outlives it (an interrupt during the setups or the controls)
        remove_tree(tmp)
        try:
            keep = {hint_key(*m) for m in MUTANTS}  # a removed or re-planted defect's hint goes
            with open(HINTS_FILE + ".tmp", "w", encoding="utf-8") as f:
                json.dump({k: v for k, v in HINTS.items() if k in keep}, f, indent=0, sort_keys=True)
            os.replace(HINTS_FILE + ".tmp", HINTS_FILE)
        except OSError:
            pass  # no hints next time: the run only takes longer
    print("guard mutants: %d/%d caught (%d at a time, %.0f s)" % (
        len(picked) - len(survived) - len(broken), len(picked), jobs, time.time() - t0))
    return 1 if survived or broken else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
