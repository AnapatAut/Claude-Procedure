#!/usr/bin/env python3
"""devproc tracker link: how a task names its tracker items, from config.json "tracker".

usage: tracker.py [--root DIR] COMMAND ...
  check                  validate the tracker block
  defaults KIND          print a starting block for KIND (github-project, github-issues, jira, linear, none)
  ref ID...              the items as tasks and posts name them: refFormat per id, joined by ", "
  subject ID...          the text a commit subject carries: commitSubject with {ref}
  read ID                run readCommand for one id (read-only lookup set up by the owner)
  post ID FILE [--sha256 HEX] [--done]
                         privacy-scan FILE, then run postCommand (only on the owner's go); with --sha256, post
                         only if FILE's sha256 is HEX (the file the owner's Post click named); with --done, run
                         doneCommand instead: the note and the item set Done in one write (the owner's close click
                         for a shipped task, item 42)
  verify TASK_MD [BASE]  the Ticket: line parses; with BASE (an ancestor of HEAD), every commit subject on
                         HEAD's first-parent line since BASE names one of the task's items as a whole word
IDs may be given as "3,4" or "3 4". Every id must fully match idPattern and must not start with "-".
Commands are word lists run without a shell: {id} and {file} are replaced inside single words.
Exit 0 ok; 1 a finding (bad id, scan hit, missing ref, the command failed); 2 could not run (bad or
unreadable config, bad usage); 3 not set up (no tracker block, kind "", or no such command).
DIR defaults to the current directory (its .claude/devproc/config.json).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

KINDS = ("github-project", "github-issues", "jira", "linear", "none")
DEFAULTS = {
    "github-project": {"idField": "ID", "idPattern": "^[0-9]+$", "refFormat": "item {id}", "commitSubject": "({ref})"},
    "github-issues": {"idField": "number", "idPattern": "^[0-9]+$", "refFormat": "#{id}", "commitSubject": "({ref})"},
    "jira": {"idField": "key", "idPattern": "^[A-Z][A-Z0-9]+-[0-9]+$", "refFormat": "{id}", "commitSubject": "({ref})"},
    "linear": {"idField": "identifier", "idPattern": "^[A-Z][A-Z0-9]*-[0-9]+$", "refFormat": "{id}",
               "commitSubject": "({ref})"},
    "none": {},
}
KEYS = {"kind", "idField", "idPattern", "refFormat", "commitSubject", "readCommand", "postCommand", "doneCommand"}
TIMEOUT = 60


class Bad(Exception):
    """config or usage problem: exit 2"""


class NotSet(Exception):
    """not set up: exit 3"""


def say(msg):
    print(msg, flush=True)


def load(root):
    path = os.path.join(root, ".claude", "devproc", "config.json")
    try:
        with open(path) as f:
            cfg = json.load(f)
    except OSError as e:
        raise Bad("cannot read %s (%s)" % (path, e.strerror))
    except ValueError as e:
        raise Bad("%s is not valid JSON (%s)" % (path, e))
    if not isinstance(cfg, dict):
        raise Bad("%s is not a JSON object" % path)
    t = cfg.get("tracker")
    if t is None or (isinstance(t, dict) and t.get("kind", "") == ""):
        raise NotSet("no tracker set up in config.json: /devproc:start asks once and saves it")
    return validate(t)


def placeholders(s):
    return re.findall(r"\{([^{}]*)\}", s)


def validate(t):
    if not isinstance(t, dict):
        raise Bad("tracker must be a JSON object")
    unknown = set(t) - KEYS
    if unknown:
        raise Bad("tracker has unknown key(s) %s" % ", ".join(sorted(unknown)))
    kind = t.get("kind")
    if kind not in KINDS:
        raise Bad("tracker.kind must be one of %s" % ", ".join(KINDS))
    if kind == "none":
        if set(t) - {"kind"}:
            raise Bad("tracker kind none takes no other key(s): %s" % ", ".join(sorted(set(t) - {"kind"})))
        return {"kind": "none"}
    out = dict(DEFAULTS[kind], **t)
    for k in ("idField", "idPattern", "refFormat", "commitSubject"):
        if not isinstance(out.get(k), str) or not out[k].strip():
            raise Bad("tracker.%s must be a non-empty string" % k)
    try:
        out["_id"] = re.compile(out["idPattern"])
    except re.error as e:
        raise Bad("tracker.idPattern is not a valid regex (%s)" % e)
    if placeholders(out["refFormat"]) != ["id"]:
        raise Bad("tracker.refFormat must hold {id} exactly once and no other {...}")
    if "," in out["refFormat"]:
        raise Bad("tracker.refFormat cannot hold a comma: the Ticket line separates items with commas")
    if placeholders(out["commitSubject"]) != ["ref"]:
        raise Bad("tracker.commitSubject must hold {ref} exactly once and no other {...}")
    for k, need in (("readCommand", {"id"}), ("postCommand", {"id", "file"}), ("doneCommand", {"id", "file"})):
        c = out.get(k)
        if c is None:
            continue
        if not isinstance(c, list) or not c or not all(isinstance(w, str) and w for w in c):
            raise Bad("tracker.%s must be a list of non-empty strings (one word each, no shell)" % k)
        found = {p for w in c for p in placeholders(w)}
        if found - need:
            raise Bad("tracker.%s uses unknown placeholder(s) %s" % (k, ", ".join(sorted(found - need))))
        if need - found:
            raise Bad("tracker.%s must use %s" % (k, ", ".join("{%s}" % n for n in sorted(need - found))))
        if placeholders(c[0]):
            raise Bad("tracker.%s: the program (first word) cannot be a placeholder" % k)
    return out


def bare(t, text):
    """Ids written the way this tracker names items ("item 9" for "item {id}", "#9" for "#{id}")
    become bare ids; the rest stays as it is, for the idPattern check."""
    pre, post = t["refFormat"].split("{id}")
    def lit(s):  # a space in refFormat matches any run of spaces
        return r"\s+".join(re.escape(w) for w in s.split(" "))
    return re.sub(r"(?<![^\s,])" + lit(pre) + r"([^\s,]+?)" + lit(post) + r"(?=$|[\s,])", r"\1", text)


def ids_of(t, args):
    ids = [p for p in re.split(r"[,\s]+", bare(t, " ".join(args))) if p]
    if not ids:
        raise Bad("give at least one id")
    bad = [i for i in ids if i.startswith("-") or "{" in i or "}" in i or not t["_id"].fullmatch(i)]
    if bad:
        raise ValueError("not an id of %s (idPattern %s): %s" % (t["idField"], t["idPattern"], ", ".join(bad)))
    return list(dict.fromkeys(ids))


def ref(t, ids):
    return ", ".join(t["refFormat"].replace("{id}", i) for i in ids)


def fill(cmd, **vals):
    out = []
    for w in cmd:
        for k, v in vals.items():
            w = w.replace("{%s}" % k, v)
        out.append(w)
    return out


def run(argv):
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, timeout=TIMEOUT)
    except OSError as e:
        say("could not run %s: %s" % (argv[0], e.strerror))
        return 1
    except subprocess.TimeoutExpired:
        say("%s did not finish within %d s" % (argv[0], TIMEOUT))
        return 1
    if r.returncode:
        say("%s exit %d" % (argv[0], r.returncode))
        return 1
    return 0


def parse_ticket_line(t, path):
    """ids named on the TASK.md "- Ticket:" line; [] for none or empty."""
    try:
        text = open(path).read()
    except OSError as e:
        raise Bad("cannot read %s (%s)" % (path, e.strerror))
    m = re.search(r"(?m)^-\s*Ticket:[ \t]*(.*)$", text)
    if not m:
        raise ValueError("%s has no \"- Ticket:\" line" % path)
    val = m.group(1).strip()
    if not val or "{{" in val:
        raise ValueError("the Ticket line is empty or unfilled: write the items or none")
    if val.lower() == "none":
        return []
    pre, post = t["refFormat"].split("{id}")
    ids = []
    for part in [p.strip() for p in val.split(",")]:
        if not (part.startswith(pre) and part.endswith(post) and len(part) > len(pre) + len(post)):
            raise ValueError("Ticket part %r is not in refFormat %r" % (part, t["refFormat"]))
        ids.append(part[len(pre):len(part) - len(post)])
    # each id as written must be an id: ids_of would also read "item 9" as 9, so "item item 9" would pass
    if [i for i in ids if bare(t, i) != i]:
        raise ValueError("Ticket part names an id in refFormat %r twice: %s"
                         % (t["refFormat"], ", ".join(i for i in ids if bare(t, i) != i)))
    ids_of(t, ids)
    return ids


def verify(t, root, task_md, base):
    if t["kind"] == "none":
        say("tracker kind none: no Ticket line or commit subject to check")
        return 0
    ids = parse_ticket_line(t, task_md)
    if not ids:
        say("Ticket: none (no item linked); commit subjects not checked")
        return 0
    say("Ticket: %s" % ref(t, ids))
    if not base:
        return 0
    def git(*a):
        return subprocess.run(["git", "-C", root] + list(a), capture_output=True, text=True, timeout=TIMEOUT)
    r = git("rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}")
    if r.returncode or base.startswith("-"):
        raise Bad("BASE %r is not a commit" % base)
    sha_base = r.stdout.strip()
    if git("merge-base", "--is-ancestor", sha_base, "HEAD").returncode:
        raise Bad("BASE %s is not an ancestor of HEAD: the range would be partial" % base)
    # the task's own line of work: --first-parent leaves out commits a merge brought in from elsewhere
    r = git("log", "--first-parent", "--no-merges", "--format=%h %s", sha_base + "..HEAD")
    if r.returncode:
        raise Bad("git log failed: %s" % r.stderr.strip()[:200])
    # a ref counts only as a whole word: "item 3" does not match "item 33", "#3" not "#34"
    pats = [re.compile(r"(?<![0-9A-Za-z_-])" + re.escape(t["refFormat"].replace("{id}", i)) + r"(?![0-9A-Za-z_-])")
            for i in ids]
    missing = []
    for line in r.stdout.splitlines():
        sha, _, subj = line.partition(" ")
        if not any(p.search(subj) for p in pats):
            missing.append(sha)
    n = len(r.stdout.splitlines())
    if not n:
        say("no commits since %s: nothing to check yet" % base)
        return 0
    if missing:
        say("%d of %d commit(s) since %s name no item of this task: %s" % (len(missing), n, base, " ".join(missing)))
        return 1
    say("%d commit(s) since %s, each names an item of this task" % (n, base))
    return 0


def main(argv):
    root = os.getcwd()
    if argv[:1] == ["--root"]:
        if len(argv) < 2:
            print(__doc__)
            return 2
        root, argv = argv[1], argv[2:]
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "defaults":
            if len(args) != 1 or args[0] not in KINDS:
                raise Bad("defaults takes one kind: %s" % ", ".join(KINDS))
            print(json.dumps(dict({"kind": args[0]}, **DEFAULTS[args[0]]), indent=2))
            return 0
        t = load(root)
        if cmd == "check":
            if t["kind"] == "none":
                say("tracker: none (no Ticket line, no ids in commit subjects)")
            else:
                say("tracker: %s, ids from field %s (%s), named as %r, commit subjects carry %r; read: %s; post: %s"
                    % (t["kind"], t["idField"], t["idPattern"], t["refFormat"], t["commitSubject"],
                       "set" if t.get("readCommand") else "not set", "set" if t.get("postCommand") else "not set"))
            return 0
        if cmd == "verify":
            if len(args) not in (1, 2):
                raise Bad("verify takes TASK_MD [BASE]")
            return verify(t, root, args[0], args[1] if len(args) == 2 else None)
        if t["kind"] == "none":
            raise NotSet("tracker kind is none: tasks link no items")
        if cmd in ("ref", "subject"):
            r = ref(t, ids_of(t, args))
            print(r if cmd == "ref" else t["commitSubject"].replace("{ref}", r))
            return 0
        if cmd == "read":
            ids = ids_of(t, args)
            if len(ids) != 1:
                raise Bad("read takes one id")
            if not t.get("readCommand"):
                raise NotSet("no readCommand in the tracker block")
            return run(fill(t["readCommand"], id=ids[0]))
        if cmd == "post":
            # item 42 (D-01): --done last: post with doneCommand, the note and Done in one write
            done = bool(args) and args[-1] == "--done"
            if done:
                args = args[:-1]
            want = None  # --sha256 HEX: the file must still be what the owner's Post click named (item 35)
            if len(args) == 4 and args[2] == "--sha256":
                if not re.fullmatch(r"[0-9a-f]{64}", args[3]):
                    raise Bad("--sha256 takes 64 lowercase hex digits")
                want, args = args[3], args[:2]
            if len(args) != 2:
                raise Bad("post takes one id and a file (and optionally --sha256 HEX)")
            ids = ids_of(t, args[:1])
            if len(ids) != 1:
                raise Bad("post takes one id")
            f = os.path.abspath(args[1])
            if not os.path.isfile(f):
                raise Bad("not a file: %s" % args[1])
            command = "doneCommand" if done else "postCommand"
            if not t.get(command):
                raise NotSet("no %s in the tracker block" % command)
            guard = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard.py")
            # scan a private copy and post that same copy: the file cannot change between the two
            tmp = tempfile.mkdtemp(prefix="devproc-post-")
            try:
                copy = os.path.join(tmp, os.path.basename(f))
                shutil.copyfile(f, copy)
                if want is not None:
                    with open(copy, "rb") as fh:
                        got = hashlib.sha256(fh.read()).hexdigest()
                    if got != want:
                        say("not posted: the file's sha256 is %s, not %s: it changed since the owner's go"
                            % (got[:12], want[:12]))
                        return 1
                s = subprocess.run([sys.executable, "-I", guard, "--scan-text", copy], timeout=TIMEOUT)
                if s.returncode == 1:
                    say("not posted: the privacy scan found the hits above; fix the file first")
                    return 1
                if s.returncode != 0:
                    say("not posted: the privacy scan could NOT run (exit %d)" % s.returncode)
                    return 2
                return run(fill(t[command], id=ids[0], file=copy))
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        raise Bad("unknown command %r" % cmd)
    except ValueError as e:
        say(str(e))
        return 1
    except Bad as e:
        say("could not run: %s" % e)
        return 2
    except NotSet as e:
        say(str(e))
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
