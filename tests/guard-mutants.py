#!/usr/bin/env python3
"""Planted defects for the guard's privacy checks (P9: a check that cannot fail proves nothing).

usage: guard-mutants.py

Each mutant is one exact text change to a copy of plugin/scripts/guard.py that breaks one check.
The self-test must fail (exit 1) on every mutant. Exit 0 = every mutant was caught; exit 1 = a
mutant survived (the self-test misses that defect) or a change no longer applies to the source.
Copies live in a temp dir; the source is never changed.
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "..", "plugin", "scripts", "guard.py")
SELFTEST = os.path.join(HERE, "selftest.py")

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
    ("tag list scanned", 'if kind == "tag" and (not pos or names & {"-l", "--list", "-d", "--delete", "-v", "--verify"}):', 'if False:'),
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
    ('gh unreadable file passes', '                if body is None:\n                    raise ScanError("cannot read the text given with %s', '                if False:\n                    raise ScanError("cannot read the text given with %s'),
    ("gh tag name missed", '            texts.append(("<tag name>", words[2]))', '            pass'),
    ("outward deny dropped", '            deny.append(privacy_deny("`%s`" % what, hits, note))', '            pass'),
    ("mcp forge skipped", "        forge = mcp_forge(tool, tin, cwd)", "        forge = None"),
    ("mcp write not asked", '    return ("ask", "devproc (P17): `%s` publishes or changes something on the forge', '    return None and ("ask", "devproc (P17): `%s` publishes or changes something on the forge'),
    ("mcp merge not a push", "    if MCP_PUSH_WORDS & set(", "    if False and set("),
    ("mcp reads ask too", "or MCP_READ.search(parts[-1]):", "or False:"),
    ("mcp _read tools ask", r'|[_-](read|get|list|search|view)$")', r'")'),
    ("api --input body not a field", "                    fields.append(body)  # --input", "                    pass  # --input"),
    ("unknown option before the action trusted", "                unsure = True  # gh may", "                unsure = False  # gh may"),
    ("one-word alias reads", "    reads = (group in GH_READ and (", "    reads = ((group in GH_READ or not action) and ("),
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
    ("write tools on the mandate allowed", 'if os.path.basename(full).startswith(SWITCH_FILES) and', "if False and"),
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
    ("closed task's mandate not stale", '            or (st is not None and st.group(1).lower() != "open"))\n', "            )\n"),
    ("another task's mandate not stale", "    return (not isinstance(m, dict) or not name or m.get(\"task\") != name\n", "    return (not isinstance(m, dict) or not name\n"),
    ("any mandate burned", "        if mandate_stale(dp, name):\n            try:", "        if True:\n            try:"),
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
    ('on and off allowed to the agent', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship")', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship", "on", "off")'),
    ('status refused too', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship")', 'MANDATE_AGENT_SUBS = ("pause", "push", "pr", "ship")'),
    ('backquotes and $( ) not followed', '    for inner in re.findall(r"`([^`]*)`", unq) + re.findall(r"\\$\\(([^()]*)\\)", unq):\n        out += switch_runs(inner', '    for inner in []:\n        out += switch_runs(inner'),
    ('single-quoted text read as commands', '    out = []\n    unq = re.sub(r"\'[^\']*\'", "\'\'", stripped)', '    out = []\n    unq = stripped'),
    ('heredoc bodies read as commands', '    stripped, _ = split_heredocs(cmd, cwd)\n    out = []', '    stripped = cmd\n    out = []'),
    ('shell -c not followed', '            elif b in SHELLS and shell_script(seg, k) is not None:', '            elif False:'),
    ('a redirect onto it allowed', '                if redirect or not (first in MANDATE_READERS', '                if not (first in MANDATE_READERS'),
    ('any command may name it', '                if redirect or not (first in MANDATE_READERS or sub in MANDATE_GIT_READS):', '                if redirect:'),
    ('git reads may not name it', 'or sub in MANDATE_GIT_READS):', 'or False):'),
    ('worktree walk-up not followed', '            if m:\n                dp = os.path.join(os.path.realpath(os.path.join(d, m.group(1)))', '            if False:\n                dp = os.path.join(os.path.realpath(os.path.join(d, m.group(1)))'),
    ('dedicated push passes without an ask', '        return ("ask", head + push_text + ". The push needs', '        return None\n        return ("ask", head + push_text + ". The push needs'),
    ('dedicated pr passes without an ask', '    return ("ask", head + pr_text + ". The pull request needs', '    return None\n    return ("ask", head + pr_text + ". The pull request needs'),
    ('push --dry-run asks', '        if dry:\n            return None\n        return ("ask", head + push_text', '        if False:\n            return None\n        return ("ask", head + push_text'),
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
    ('commit without a verify run accepted', '        if not runs:\n            return UNATTENDED_COMMIT % "no verify run', '        if False:\n            return UNATTENDED_COMMIT % "no verify run'),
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
    ('ship not an agent command', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship")', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr")'),
    ('ship not routed to the push/PR check', 'if seg is not None and switch_sub(seg, k) in ("push", "pr", "ship")]', 'if seg is not None and switch_sub(seg, k) in ("push", "pr")]'),
    # review round 1 (A-005): the first form left `note` unset for ship, a crash, not a skipped scan
    ('ship skips the leak scan', '    if sub in ("push", "ship"):\n        hits, note = leak_scan', '    if sub == "ship":\n        hits, note = [], "not run"\n    if sub == "push":\n        hits, note = leak_scan'),
    ('ship ask leaves out the PR', 'push_text + "; then " + pr_text + ". Push', 'push_text + ". Push'),
    ('ship ask leaves out the push', '        return ("ask", head + push_text + "; then "', '        return ("ask", head + "then "'),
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
    ('AUTONOMOUS and PAUSED writable', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS")', 'SWITCH_FILES = ("UNATTENDED", "PUSHPASS")'),
    ('Bash on PAUSED allowed', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS)[^/\\s]*$"', 'r"(?:^|/)(?:UNATTENDED|PUSHPASS)[^/\\s]*$"'),
    ('pause not an agent command', 'MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship")', 'MANDATE_AGENT_SUBS = ("status", "push", "pr", "ship")'),
    ('devproc not seen as the command', 'MANDATE_PROGS = ("devproc", "devproc-unattended", "unattended.py")', 'MANDATE_PROGS = ("devproc-unattended", "unattended.py")'),
    ('devproc paths read as the command', 'or PROG_TEXT.fullmatch(b))):', 'or "devproc" in t)):'),
    # item 25 (0.2.17): the owner's Push click pass
    ('PUSHPASS writable', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS")', 'SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED")'),
    ('Bash on PUSHPASS allowed', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS)[^/\\s]*$"', 'r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED)[^/\\s]*$"'),
    ('pass: whole command not matched', '    m = PLAIN_PUSH.fullmatch(cmd)', '    m = PLAIN_PUSH.match(cmd)'),
    ('pass: refs not compared', ' or p.get("refs") != refs or not common', ' or not common'),
    ('pass: remote not compared', 'if (p.get("remote") != m.group(1) or ', 'if ('),
    ('pass: repo not compared', '            or os.path.realpath(common) != p.get("repo")\n', '\n'),
    ('pass: config not compared', '            or pass_fingerprint(cwd) != p.get("fingerprint")):', '            ):'),
    ('pass: not deleted on use', '        os.remove(path)  # once', '        pass  # once'),
    ('pass: expiry not checked', '                                       and time.time() <= m["expires"]):', '                                       and True):'),
    ('pass: task not checked', '            return True  # a push pass lasts 10 minutes\n',
     '            return True  # a push pass lasts 10 minutes\n        if name == "PUSHPASS":\n            return False\n'),
    ('pass: symlink accepted', '    if os.path.islink(path) or not os.path.isfile(path)', '    if not os.path.isfile(path)'),
    ('pass: leak scan not required', '    if len(pushes) == 1 and len(ask) == 1 and ask[0].startswith("leak scan clean"):', '    if len(pushes) == 1:'),
    ('pass: ambiguous ref accepted', '    found = [n for n in names if pass_git(cwd, "rev-parse", "--verify", "-q", n)]\n    return found[0] if len(found) == 1 else None',
     '    found = [n for n in names if pass_git(cwd, "rev-parse", "--verify", "-q", n)]\n    return found[0] if found else None'),
]


def main():
    src = open(GUARD).read()
    tmp = tempfile.mkdtemp(prefix="devproc-guard-mutants-")
    survived, broken = [], []
    try:
        for i, (label, old, new) in enumerate(MUTANTS, 1):
            if src.count(old) != 1:
                broken.append(label)
                print("BAD  %-40s the change does not apply (found %d times)" % (label, src.count(old)))
                continue
            d = os.path.join(tmp, "m%d" % i)
            os.makedirs(os.path.join(d, "scripts"))
            # the plugin's bin/ beside the copy, as in the plugin: the unattended cases need its devproc-unattended
            os.symlink(os.path.join(os.path.dirname(GUARD), "..", "bin"), os.path.join(d, "bin"))
            g = os.path.join(d, "scripts", "guard.py")
            with open(g, "w") as f:
                f.write(src.replace(old, new))
            r = subprocess.run([sys.executable, "-I", SELFTEST, g], capture_output=True, text=True, timeout=600)
            last = (r.stdout.strip().splitlines() or ["no output"])[-1]
            ok = r.returncode == 1
            if not ok:
                survived.append(label)
            print("%s  %-40s selftest exit %d (%s)" % ("ok " if ok else "BAD", label, r.returncode, last))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("guard mutants: %d/%d caught" % (len(MUTANTS) - len(survived) - len(broken), len(MUTANTS)))
    return 1 if survived or broken else 0


if __name__ == "__main__":
    sys.exit(main())
