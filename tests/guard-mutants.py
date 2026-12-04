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
    ("CURRENT path not checked", 'if not name or "/" in name or "\\\\" in name or name in (".", ".."):', "if not name:"),
    ("missing TASK.md counts as open", "        except (OSError, ValueError):\n            return True",
     "        except (OSError, ValueError):\n            return False"),
    ("folder without devproc asks", '        if not os.path.isfile(os.path.join(dp, "config.json")):\n            continue',
     '        if not os.path.isfile(os.path.join(dp, "config.json")):\n            return True'),
    ("worktree's main checkout not read", "roots = [lines[0], os.path.dirname(lines[1])]", "roots = [lines[0]]"),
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
            os.makedirs(d)
            g = os.path.join(d, "guard.py")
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
