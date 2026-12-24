#!/usr/bin/env python3
"""devproc PreToolUse guard.

Reads one hook event (JSON) on stdin. Decides:
  - git push in any spelling        -> "ask" (owner's explicit go). For a local push
                                       it first scans the commits not yet on the
                                       target remote; a leak hit -> "deny".
                                       When the repo or remote cannot be pinned
                                       down (ssh, GIT_DIR, --git-dir, quoted text),
                                       the ask says the scan was NOT run.
  - DB write or migration command   -> "ask"
  - git commit / git tag            -> privacy and leak scan of what it records (staged
                                       lines, file names, message, author); a hit -> "deny"
  - gh posts (release, pr, issue,   -> scan of the text it sends (title, body, notes,
    gist, api) and GitHub/GitLab       files); a hit -> "deny"; a publish that needs no push
    MCP write tools                    (release, issue create, gist, repo create) -> "ask"
  - anything else                   -> no output (Claude Code's normal rules apply)

Privacy checks (built in, see PRIVACY_PATTERNS): session links, machine and tailnet names
and addresses, home paths, emails, UUIDs, more credentials, binary files, this machine's
user and host name, and the private names in ~/.config/devproc/private-names and
<git common dir>/privacy-local (one per line, any case, no letter or digit touching).
config.json "privacyAllow" lists narrow, reasoned exceptions.

Never returns "allow". On an internal error it returns "ask" when the input
looks like a push or DB command, and stays silent otherwise, so a bug can never
block ordinary commands. stdlib only, no network, writes nothing.

CLI (used by skills and the self-test):
  guard.py                      hook mode (stdin = hook event JSON)
  guard.py --scan-worktree DIR  leak scan of uncommitted and untracked files
  guard.py --scan-unpushed DIR  leak scan of commits not on the upstream remote: added lines,
                                file names, binaries, messages, author and committer, new refs
  guard.py --scan-history DIR   the same over the whole history and every branch and tag
  guard.py --scan-text FILE     one text (a tracker post, release notes); FILE - = stdin
  exit codes for scans: 0 clean, 1 hit, 2 scan could not run. A hit names the check and
  where it is, never the matched text.
"""
import datetime
import fnmatch
import hashlib
import json
import os
import pwd
import re
import shlex
import socket
import shutil
import stat
import subprocess
import sys
import time

VERSION = "0.2.50"
MAX_DIFF_BYTES = 20 * 1024 * 1024
MAX_HISTORY_BYTES = 200 * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024  # a file read whole: an untracked file, or one git calls binary
MAX_REPORT = 10
GIT_TIMEOUT = 20  # the hook timeout (hooks.json) must stay well above this

# ---------------------------------------------------------------- patterns

DEFAULT_LEAK_PATTERNS = {
    "private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "aws-access-key-id": r"\b(AKIA|ASIA)[0-9A-Z]{16}\b",
    "aws-secret-key": r"(?i)\baws_secret_access_key\b\s*[:=]\s*\S{20,}",
    "github-token": r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})",
    "slack-token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "anthropic-key": r"\bsk-ant-[A-Za-z0-9_-]{20,}",
    "openai-key": r"\bsk-(proj-|svcacct-)?[A-Za-z0-9_-]{32,}",
    "jwt": r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "assigned-secret": r"(?i)\b(api[_-]?key|secret|passw(or)?d|auth[_-]?token)\b\s*[:=]\s*['\"][^'\"\s]{8,}['\"]",
    "url-credentials": r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]{3,}@",
}

# Privacy (P8b): what names a person, a machine or a session. Each is a built-in like the ones
# above: leakPatterns can replace one by name ("(?!)" turns it off). Placeholders that name no
# one are allowed by builtin_allowed(); a project allows more with config "privacyAllow".
PRIVACY_PATTERNS = {
    "session-link": r"claude\.ai/(?:code/session_|chat/|share/)[0-9A-Za-z_-]{8,}|\bsession_0[0-9A-Za-z]{20,}\b",
    "session-trailer": r"(?i)^[ \t]*claude-session[ \t]*:",
    "tailnet-name": r"(?i)\b(?:[a-z0-9-]+\.)+ts\.net\b",
    "tailnet-ip": r"\b100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}\b",
    "tailnet-ipv6": r"(?i)(?<![0-9a-f:])fd7a:115c:a1e0:[0-9a-f:]*",
    "tailscale-key": r"\btskey-[A-Za-z0-9-]{10,}",
    "webhook-url": r"(?i)hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{8,}"
                   r"|discord(?:app)?\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+",
    "bearer-token": r"(?i)\bbearer[ \t]+[A-Za-z0-9._~+/-]{20,}=*",
    "ssh-public-key": r"\b(?:ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp[0-9]+) AAAA[0-9A-Za-z+/]{16,}",
    # GitHub Projects (v2) node ids (a board, its items and fields): internal ids of a private board
    # (real ids hold lowercase letters, so a constant such as PVT_TIMEOUT_SECONDS is not one)
    "board-node-id": r"(?<![A-Za-z])PVT[A-Z]{0,4}_(?=[0-9A-Za-z_-]*[a-z])[0-9A-Za-z_-]{10,}",
    "email": r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b",
    "uuid": r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    "home-path": r"(?<![\w.-])(?:/home|/Users)/[A-Za-z0-9_][A-Za-z0-9._-]*/?|(?i:\b[a-z]:\\Users\\)[A-Za-z0-9_][A-Za-z0-9._-]*\\?",
}
# user names in home paths that name no one (the current user is never one of them)
PLACEHOLDER_USERS = set("""user username yourname your-name you me name someone example alice bob carol
runner ubuntu linuxbrew node vscode shared public default test tester demo jovyan circleci travis gitpod
pi app vagrant codespace jenkins builder""".split())
# user and host names too common to flag when this machine uses them
GENERIC_NAMES = set("""root user admin administrator ubuntu debian fedora runner localhost node app dev test
build host server www pi raspberrypi vagrant docker container codespace codespaces vscode home default
guest linux mac macbook computer pc desktop laptop web main nixos penguin arch archlinux manjaro mint kali
alpine centos rocky alma workstation box vm""".split())
# well-known UUIDs that name no one: RFC 4122 namespaces, the Bluetooth base UUID, nil and max
KNOWN_UUID = re.compile(r"6ba7b81[0-4]-9dad-11d1-80b4-00c04fd430c8|[0-9a-f]{8}-0000-1000-8000-00805f9b34fb"
                        r"|0{8}-0{4}-0{4}-0{4}-0{12}|f{8}-f{4}-f{4}-f{4}-f{12}")
# files whose UUIDs are build ids (Visual Studio, Xcode projects), not anyone's
UUID_FILES = ("*.sln", "*.csproj", "*.vbproj", "*.fsproj", "*.vcxproj", "*.vcxproj.filters", "*.wixproj",
              "*.pbxproj", "*.xcscheme", "*.storyboard", "*.xib")
# binary types a project commits as assets; any other binary needs the owner's privacyAllow
BINARY_OK = ("*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.avif", "*.ico", "*.bmp", "*.svg", "*.woff",
             "*.woff2", "*.ttf", "*.otf", "*.eot", "*.jar")
EMAIL_OK_DOMAIN = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|example|invalid|test|localhost"
                             r"|users\.noreply\.github\.com)$")
TAILNET_PLACEHOLDER = re.compile(r"tail0+|tailx+|tailnet|tailnet-name|your-tailnet|my-tailnet|example")

SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "cockroach", "clickhouse-client", "sqlcmd", "duckdb"}
MONGO_CLIENTS = {"mongosh", "mongo"}
REDIS_CLIENTS = {"redis-cli"}
DB_ALWAYS_ASK = {"pg_restore", "createdb", "dropdb", "createuser", "dropuser"}
SQL_FLAGS = {"-c", "--command", "-e", "--execute", "--eval"}
FILE_FLAGS = {"-f", "--file"}
SQL_WRITE = re.compile(
    r"(?i)\b(insert\s+into|update\s+\S+\s+set|delete\s+from|drop|alter|create|truncate|grant|revoke|"
    r"merge\s+into|upsert|replace\s+into|copy\s+\S+\s+from|vacuum|reindex|cluster|refresh\s+materialized|"
    r"call\s+\w|do\s+\$|comment\s+on|lock\s+table)\b")
MONGO_WRITE = re.compile(r"(?i)\.(insert|update|delete|drop|remove|replace|bulkWrite|create|rename)\w*\s*\(")
REDIS_WRITE = re.compile(
    r"(?i)^\s*(set|setex|setnx|mset|del|unlink|flushall|flushdb|hset|hdel|lpush|rpush|lpop|rpop|sadd|srem|"
    r"zadd|zrem|expire|persist|rename|incr\w*|decr\w*|append|xadd|eval|config\s+set)\b")
MIGRATION = re.compile(
    r"\b(supabase\s+(db\s+(push|reset)|migration\s+(up|repair))"
    r"|prisma\s+(migrate\s+(deploy|dev|reset)|db\s+(push|execute|seed))"
    r"|drizzle-kit\s+(push|migrate)"
    r"|knex\s+(migrate|seed)"
    r"|alembic\s+(upgrade|downgrade|stamp)"
    r"|(rails|rake)\s+db:"
    r"|sequelize(-cli)?\s+db:"
    r"|typeorm\s+(migration:run|schema:sync)"
    r"|flyway\s+(migrate|clean|repair)"
    r"|liquibase\s+update"
    r"|atlas\s+(schema|migrate)\s+apply"
    r"|dbmate\s+(up|migrate|rollback|drop)"
    r"|goose\s+(\S+\s+)*(up|down|reset)\b"
    r"|(npm|pnpm|yarn|bun)\s+(run\s+)?\S*(migrat|db:push|db:reset|seed)\S*)")
# an MCP tool counts as a database tool when its server or tool name says so
MCP_DB_NAME = re.compile(r"(?i)(^|_)(sql|sqlite|postgres|postgresql|pg|supabase|mysql|mariadb|mongo|mongodb|"
                         r"redis|database|db|neon|planetscale|bigquery|snowflake|clickhouse|duckdb)(_|$)")

GIT_OPTS_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                     "--exec-path", "--super-prefix", "--config-env"}
GIT_BUILTINS = set("""add am apply archive bisect blame branch bundle cat-file checkout
cherry cherry-pick clean clone commit config describe diff difftool fetch for-each-ref
format-patch fsck gc grep help init log ls-files ls-remote ls-tree merge merge-base mv
notes pull push range-diff rebase reflog remote reset restore rev-list rev-parse revert rm
shortlog show show-ref sparse-checkout stash status submodule switch symbolic-ref tag
update-index version worktree lfs maintenance commit-tree hash-object mktree read-tree write-tree
for-each-repo var whatchanged prune repack count-objects verify-pack""".split())
PUSH_OPTS_WITH_ARG = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
REMOTE_RUNNERS = {"ssh", "tsh", "mosh", "docker", "podman", "kubectl", "lxc", "vagrant", "gcloud", "az"}
PUSH_RX = re.compile(r"\bgit\b.*\bpush\b", re.S)
QUICK = re.compile(r"push|\bgit\b|\bgh\b|psql|mysql|mariadb|sqlite|mongo|redis|cockroach|clickhouse|sqlcmd|duckdb"
                   r"|pg_restore|createdb|dropdb|createuser|dropuser|migrat|db:|drizzle|prisma"
                   r"|supabase|alembic|flyway|liquibase|atlas|dbmate|goose|knex|typeorm|sequelize|seed|tracker\.py")
# devproc's own tracker post (scripts/tracker.py post ID FILE): it scans the text itself, but a post is
# published like a push, so it needs the owner's go each time. Any "post" word after a tracker.py
# mention counts, across lines and separators (a continuation, a quoted --root, a variable): a few
# extra asks are cheaper than a missed one
TRACKER_POST = re.compile(r"tracker\.py\b.*?(?<![\w.-])post(?![\w.-])", re.S)


# ---------------------------------------------------------------- shell parsing

def tokenize(text):
    """Tokens with shell punctuation kept. None when quoting is unbalanced."""
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        return None


def is_separator(tok):
    return bool(tok) and set(tok) <= set(";&|()")


def segments(text):
    """Split a command line into simple commands. Each item is a token list, or
    the marker "(" / ")" for a subshell boundary. None when quoting cannot be parsed.
    Lines are parsed one by one; if a quote spans lines, the text is one line."""
    groups = [tokenize(line) for line in text.split("\n")]
    if any(g is None for g in groups):
        whole = tokenize(text)  # an unquoted newline splits words; a quoted one stays in its word
        if whole is None:
            return None
        groups = [whole]
    out = []
    for toks in groups:
        cur = []
        for t in toks:
            if is_separator(t):
                if cur:
                    out.append(cur)
                cur = []
                for ch in t:
                    if ch in "()":
                        out.append(ch)
            else:
                cur.append(t)
        if cur:
            out.append(cur)
    return out


def base(tok):
    return os.path.basename(tok)


def git_subcommand(toks, i, cwd):
    """toks[i] is a git binary. Returns (subcommand, repo_dir, uses_git_dir, args after subcommand)."""
    j = i + 1
    repo, gitdir = cwd, False
    while j < len(toks):
        t = toks[j]
        if t in GIT_OPTS_WITH_ARG:
            if t == "-C" and j + 1 < len(toks):
                repo = os.path.normpath(os.path.join(repo, os.path.expanduser(toks[j + 1])))
            if t in ("--git-dir", "--work-tree"):
                gitdir = True
            j += 2
        elif t.startswith("--git-dir=") or t.startswith("--work-tree="):
            gitdir = True
            j += 1
        elif t.startswith("-"):
            j += 1
        else:
            return t, repo, gitdir, toks[j + 1:]
    return None, repo, gitdir, []


OWN_CONFIG_ENV = re.compile(r"^(GIT_(CONFIG\w*|DIR|WORK_TREE|COMMON_DIR)|HOME|XDG_CONFIG_HOME)=")
ALIAS_DEPTH = 10
LISTED_CMDS = []  # git's own command names, read once (git --list-cmds)


def is_git_command(sub):
    """A git builtin or a git-<sub> command, which git runs before any alias of that name."""
    if sub in GIT_BUILTINS:
        return True
    if not LISTED_CMDS:
        try:
            r = subprocess.run(["git", "--list-cmds=builtins,main,others"], capture_output=True, text=True,
                               timeout=5)
            LISTED_CMDS.append(set(r.stdout.split()) if r.returncode == 0 else set())
        except Exception:
            LISTED_CMDS.append(set())
    return sub in LISTED_CMDS[0]


def own_config(toks, i, earlier=False):
    """Item 28 (D-03): the git call at toks[i] may run an alias the repo's config does not have: it sets or
    redirects its own config (`-c`, `--config-env`, `--git-dir`, or `GIT_CONFIG*=`, `GIT_DIR=`, `HOME=`,
    `XDG_CONFIG_HOME=` before it), or an earlier part of the command line changed it (earlier)."""
    if earlier or any(OWN_CONFIG_ENV.match(t) for t in toks[:i]):
        return True
    j = i + 1
    while j < len(toks):  # git's options before the subcommand, read as git_subcommand reads them
        t = toks[j]
        if t in ("-c", "--config-env", "--git-dir", "--work-tree") or t.startswith(
                ("--config-env=", "--git-dir=", "--work-tree=")):
            return True
        if t in GIT_OPTS_WITH_ARG:
            j += 2
        elif t.startswith("-"):
            j += 1
        else:
            return False
    return False


CONFIG_CHANGE = re.compile(r"\bgit\b.*\bconfig\b|gitconfig"
                           r"|(?<![\w$])(GIT_(CONFIG\w*|DIR|WORK_TREE|COMMON_DIR)|HOME|XDG_CONFIG_HOME)=", re.S)


def changes_config(toks):
    """Item 28 (D-03): this part of a command line may change what a later git call reads as an alias: it
    runs `git config`, or sets or exports GIT_CONFIG*, GIT_DIR, GIT_WORK_TREE, HOME or XDG_CONFIG_HOME, also
    inside `bash -c`, `eval` or backticks (read as text: a commit message naming git config counts too)."""
    return bool(CONFIG_CHANGE.search(" ".join(toks)))


def alias_chain(sub, repo):
    """Item 28 (D-03): what the git alias `sub` runs, following an alias of an alias (git does since 2.20):
    (words starting with a git command, None); (None, None) when it is no alias (or a loop, which git refuses
    to run); (None, text) when the guard cannot follow it: a shell alias (`!...`), git options before the
    command, or a chain longer than ALIAS_DEPTH (text: the alias's value, or a note that names push)."""
    tail, seen = [], set()
    while not is_git_command(sub):
        if sub in seen:
            return None, None
        if len(seen) >= ALIAS_DEPTH:
            return None, "(a chain of more than %d aliases: it may push)" % ALIAS_DEPTH
        seen.add(sub)
        try:
            r = subprocess.run(["git", "-C", repo, "config", "--get", "alias." + sub],
                               capture_output=True, text=True, timeout=5)
        except Exception:
            return None, None
        if r.returncode != 0:
            return None, None
        text = r.stdout.strip()
        exp = None if text.startswith("!") else tokenize(text)
        if not exp or exp[0].startswith("-"):
            return None, text
        sub, tail = exp[0], exp[1:] + tail
    return [sub] + tail, None


def push_positionals(args):
    """Non-option words of `git push`: the remote, then the refspecs."""
    out, k = [], 0
    while k < len(args):
        a = args[k]
        if a in PUSH_OPTS_WITH_ARG:
            k += 2
            continue
        if not a.startswith("-"):
            out.append(a)
        k += 1
    return out


def push_remote(args):
    """First non-option argument of `git push` (remote name or URL), or None."""
    k = 0
    while k < len(args):
        a = args[k]
        if a in PUSH_OPTS_WITH_ARG:
            k += 2
            continue
        if a.startswith("-"):
            k += 1
            continue
        return a
    return None


def shell_script(toks, i):
    """toks[i] is a shell; return the script of `-c SCRIPT`, or None."""
    for k in range(i + 1, len(toks) - 1):
        if re.fullmatch(r"-[a-z]*c[a-z]*", toks[k]):
            return toks[k + 1]
        if not toks[k].startswith("-"):
            return None
    return None


def find_pushes(text, cwd, depth=0, how="local", earlier=False):
    """List of (repo_dir, remote, how, push args). how:
       local  = runs here, repo known: scan it;
       remote = runs on another machine or container: no local scan;
       unsure = repo or command cannot be pinned down: no scan, say so;
       alias  = a git alias that may push but cannot be read (item 28): no scan, say so.
    earlier: an earlier part of the command line may have changed git's config (item 28, D-03)."""
    if depth > 4:
        return [(cwd, None, "unsure", [])] if PUSH_RX.search(text) else []
    segs = segments(text)
    if segs is None:
        return [(cwd, None, "unsure", [])] if PUSH_RX.search(text) else []
    found = []
    anywhere = earlier or any(changes_config(s) for s in segs if isinstance(s, list))  # backticks run first
    for inner in re.findall(r"`([^`]*)`", text):
        found += find_pushes(inner, cwd, depth + 1, how, anywhere)
    cur, stack = cwd, []
    for seg in segs:
        if seg == "(":
            stack.append(cur)
            continue
        if seg == ")":
            cur = stack.pop() if stack else cwd
            continue
        toks = seg
        prior, earlier = earlier, earlier or changes_config(toks)
        lead = [t for t in toks if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t)]
        if lead and lead[0] in ("cd", "pushd"):
            dest = lead[1] if len(lead) > 1 and not lead[1].startswith("-") else "~"
            cur = os.path.normpath(os.path.join(cur, os.path.expanduser(dest)))
            continue
        seg_how = "remote" if lead and base(lead[0]) in REMOTE_RUNNERS else how
        env_git = any(re.match(r"^GIT_(DIR|WORK_TREE|COMMON_DIR)=", t) for t in toks)
        skip = set()
        for i, t in enumerate(toks):
            if i in skip:
                continue
            b = base(t)
            if b in ("git", "git.exe"):
                sub, repo, gitdir, rest = git_subcommand(toks, i, cur)
                args, h = None, seg_how
                if sub == "push":
                    args = rest
                elif sub and not is_git_command(sub):  # item 28: an alias may push (D-02, D-03)
                    if own_config(toks, i, prior):
                        args = []  # an alias the command sets or reads itself: it may push, unread
                        h = "alias" if h == "local" else h
                    else:
                        words, unread = alias_chain(sub, repo)
                        if words and words[0] == "push":
                            args = words[1:] + rest  # the alias's options and the command's
                        elif unread is not None and re.search(r"\bpush\b", unread):
                            args = []  # a shell alias (`!...`), or one that sets git options first
                            h = "alias" if h == "local" else h
                if args is not None:
                    if h == "local" and (env_git or gitdir):
                        h = "unsure"
                    found.append((repo, push_remote(args), h, args))
            elif b in SHELLS:
                script = shell_script(toks, i)
                if script is not None:
                    skip.add(toks.index(script, i))
                    found += find_pushes(script, cur, depth + 1, seg_how, prior)
            elif t == "eval" and i + 1 < len(toks):
                found += find_pushes(" ".join(toks[i + 1:]), cur, depth + 1, seg_how, prior)
                break
            elif (" " in t or "\t" in t or "\n" in t) and PUSH_RX.search(t):
                # quoted text: a remote command, or just words (commit message, echo)
                found += find_pushes(t, cur, depth + 1, "remote" if seg_how == "remote" else "unsure", prior)
    return found


def read_file(path, cwd):
    p = os.path.join(cwd, os.path.expanduser(path))
    try:
        with open(p, "r", errors="replace") as f:
            return f.read(2 * 1024 * 1024)
    except OSError:
        return None


def find_db(text, cwd, depth=0):
    """List of reasons why this command looks like a DB write or migration."""
    reasons = []
    if depth > 4:
        return reasons
    m = MIGRATION.search(text)
    if m:
        reasons.append("migration command `%s`" % m.group(0).strip())
    segs = segments(text)
    if segs is None:
        return reasons
    for inner in re.findall(r"`([^`]*)`", text):
        reasons += find_db(inner, cwd, depth + 1)
    for toks in segs:
        if toks in ("(", ")"):
            continue
        for i, t in enumerate(toks):
            b = base(t)
            if b in DB_ALWAYS_ASK:
                reasons.append("`%s` changes a database" % b)
            elif b in SQL_CLIENTS or b in MONGO_CLIENTS or b in REDIS_CLIENTS:
                reasons += db_client(b, toks[i + 1:], text, cwd)
            elif " " in t and QUICK.search(t):
                reasons += find_db(t, cwd, depth + 1)
    return reasons


def db_client(b, rest, text, cwd):
    stmts, unknown = [], False
    k = 0
    while k < len(rest):
        a = rest[k]
        if a in SQL_FLAGS and k + 1 < len(rest):
            stmts.append(rest[k + 1]); k += 2; continue
        if any(a.startswith(f + "=") for f in SQL_FLAGS if f.startswith("--")):
            stmts.append(a.split("=", 1)[1]); k += 1; continue
        if (a in FILE_FLAGS or a == "<") and k + 1 < len(rest):
            body = read_file(rest[k + 1], cwd)
            if body is None:
                unknown = True
            else:
                stmts.append(body)
            k += 2; continue
        k += 1
    pos = [a for a in rest if not a.startswith("-")]
    if b == "sqlite3" and len(pos) >= 2:
        stmts.append(" ".join(pos[1:]))
    if b in REDIS_CLIENTS and pos and not stmts:
        stmts.append(" ".join(pos))
    if "<<" in text:
        stmts.append(text)
    joined = "\n".join(stmts)
    if unknown:
        return ["`%s` runs a file devproc cannot read" % b]
    if not joined.strip():
        return ["`%s` with no visible statement (interactive or piped)" % b]
    rx = MONGO_WRITE if b in MONGO_CLIENTS else REDIS_WRITE if b in REDIS_CLIENTS else SQL_WRITE
    hit = rx.search(joined)
    if hit:
        return ["`%s` statement contains `%s`" % (b, hit.group(0).strip().split("(")[0].upper())]
    return []


# ---------------------------------------------------------------- leak scan

def load_config(*dirs):
    for d in dirs:
        if not d:
            continue
        p = os.path.join(d, ".claude", "devproc", "config.json")
        if os.path.isfile(p):
            try:
                with open(p) as f:
                    cfg = json.load(f)
                if not isinstance(cfg, dict):
                    return {"_error": "%s: top level must be a JSON object" % p}, p
                return cfg, p
            except (OSError, ValueError) as e:
                return {"_error": "%s: %s" % (p, e)}, p
    return {}, None


def current_user():
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return os.environ.get("USER") or ""


class ScanError(Exception):
    """The scan could not run; the message says why. Never reported as clean."""


def word_rx(words):
    """Fixed strings, any case, with no letter or digit touching them (`_`, `-`, `.` are edges)."""
    alts = "|".join(re.escape(w) for w in sorted(set(words), key=lambda w: (-len(w), w)))
    return re.compile(r"(?i)(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % alts)


def private_name_files(top):
    """The files that list this machine's private names: the user's devproc list, and the repo's
    privacy-local in its main .git folder (never committed; the same file other tools read)."""
    base_dir = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    files = [os.path.join(base_dir, "devproc", "private-names")]
    if top:
        r = git(top, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if r.returncode == 0:
            files.append(os.path.join(r.stdout.decode(errors="replace").strip(), "privacy-local"))
    return files


def private_names(top):
    """(names, count note). An unreadable list raises ScanError: it must never pass as clean."""
    names, counts = [], []
    for p in private_name_files(top):
        if not os.path.exists(p):
            continue
        try:
            with open(p, errors="replace") as f:
                got = [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")]
        except OSError as e:
            raise ScanError("private names list unreadable (%s)" % e.strerror)
        names += got
        counts.append("%d in %s" % (len(got), os.path.basename(p)))
    return names, ("private names: " + ", ".join(counts)) if counts else "no private-names list"


def local_words():
    """This machine's user and host name, as private words (unless too common to mean anything)."""
    out = {}
    u = current_user()
    if len(u) >= 3 and u.lower() not in GENERIC_NAMES:
        out["local-user"] = [u]
    try:
        h = socket.gethostname()
    except OSError:
        h = ""
    hosts = {x for x in (h, h.split(".")[0]) if len(x) >= 4 and x.lower() not in GENERIC_NAMES
             and not x.isdigit()}
    if hosts:
        out["local-host"] = sorted(hosts)
    return out


def patterns(cfg, top=None):
    """Compiled patterns. Raises ValueError naming a bad project pattern."""
    pats = dict(DEFAULT_LEAK_PATTERNS)
    pats.update(PRIVACY_PATTERNS)
    user = current_user()
    home = os.path.expanduser("~")
    if user and os.path.basename(home) == user and home != "/root" \
            and not re.match(r"^/(home|Users)/", home):
        pats["home-path"] += "|(?<![\\w.-])%s\\b" % re.escape(home)
    extra = cfg.get("leakPatterns") or {}
    if not isinstance(extra, dict):
        raise ValueError("leakPatterns must be a JSON object of name: regex")
    pats.update(extra)
    out = {}
    for name, rx in pats.items():
        try:
            out[name] = re.compile(rx)
        except (re.error, TypeError) as e:
            raise ValueError("leakPatterns entry %r is not a valid regex (%s)" % (name, e))
    for name, words in local_words().items():
        if name not in extra:
            out[name] = word_rx(words)
    return out


def privacy_allow(cfg):
    """config "privacyAllow": [{"check": name, "match": regex, "paths": [globs], "reason": text}].
    A hit is allowed when every key the entry gives fits. Raises ValueError on a bad entry."""
    raw = cfg.get("privacyAllow") or []
    if not isinstance(raw, list):
        raise ValueError("privacyAllow must be a JSON list of objects")
    out = []
    for i, e in enumerate(raw):
        if not isinstance(e, dict):
            raise ValueError("privacyAllow[%d] must be an object" % i)
        if not isinstance(e.get("reason"), str) or not e["reason"].strip():
            raise ValueError("privacyAllow[%d] needs a \"reason\"" % i)
        if not e.get("check") and not e.get("match"):
            raise ValueError("privacyAllow[%d] needs \"check\" or \"match\"" % i)
        unknown = set(e) - {"check", "match", "paths", "reason"}
        if unknown:
            raise ValueError("privacyAllow[%d] has unknown key(s) %s" % (i, ", ".join(sorted(unknown))))
        check = e.get("check")
        if check is not None and not isinstance(check, str):
            raise ValueError("privacyAllow[%d].check must be a string" % i)
        try:
            match = re.compile(e["match"]) if e.get("match") else None
        except (re.error, TypeError) as x:
            raise ValueError("privacyAllow[%d].match is not a valid regex (%s)" % (i, x))
        paths = e.get("paths")
        if paths is not None and (not isinstance(paths, list) or not all(isinstance(g, str) for g in paths)):
            raise ValueError("privacyAllow[%d].paths must be a list of glob strings" % i)
        out.append((check, match, paths))
    return out


def builtin_allowed(name, s, path=""):
    """Placeholders and well-known values that name no one, machine or session."""
    t = s.lower()
    if name == "email":
        local, _, dom = t.rpartition("@")
        return (local in ("noreply", "no-reply") or bool(EMAIL_OK_DOMAIN.search(dom))
                or (local == "git" and dom in ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org",
                                               "ssh.dev.azure.com", "vs-ssh.visualstudio.com"))
                or bool(re.fullmatch(r"[0-9]+x\.(png|jpe?g|gif|webp|avif|svg|bmp|ico|jxl|tiff?)", dom)))
    if name == "uuid":
        return (len(set(t.replace("-", ""))) <= 3 or bool(KNOWN_UUID.fullmatch(t))
                or any(fnmatch.fnmatch(path.lower(), g) for g in UUID_FILES))
    if name == "tailnet-name":
        return bool(TAILNET_PLACEHOLDER.fullmatch(t[:-len(".ts.net")].rsplit(".", 1)[-1]))
    if name == "tailnet-ip":
        return t in ("100.64.0.0", "100.100.100.100")
    if name == "tailnet-ipv6":
        return t.rstrip(":") == "fd7a:115c:a1e0"
    if name == "home-path":
        who = re.split(r"[/\\]", s.rstrip("/\\"))[-1]
        if who == current_user():
            return False
        # another user's folder counts when a path goes on below it (/home/<name>/work); a bare
        # /home/dashboard is as often a web route as a folder
        return who.lower() in PLACEHOLDER_USERS or not s.endswith(("/", "\\"))
    if name == "bearer-token":
        return bool(re.search(r"(?i)x{6,}|example|placeholder", s))
    if name == "binary-file":
        return any(fnmatch.fnmatch(path.lower(), g) for g in BINARY_OK)
    return False


class Scanner:
    """Leak and privacy checks over lines. A hit is (commit, path or <label>, line, check name);
    the matched text itself is never kept in a hit, so it is never printed."""

    def __init__(self, top):
        cfg, self.cfg_path = load_config(top, os.environ.get("CLAUDE_PROJECT_DIR"))
        if "_error" in cfg:
            raise ScanError("config unreadable (%s)" % cfg["_error"])
        try:
            self.pats = patterns(cfg, top)
            self.allow = privacy_allow(cfg)
        except ValueError as e:
            raise ScanError(str(e))
        names, self.names_note = private_names(top)
        if names and "private-name" not in (cfg.get("leakPatterns") or {}):
            self.pats["private-name"] = word_rx(names)
        ign = cfg.get("leakIgnorePaths") or []
        if not isinstance(ign, list) or not all(isinstance(g, str) for g in ign):
            raise ScanError("leakIgnorePaths must be a JSON list of glob strings")
        self.ignore = ign
        self.top = top

    def ignored(self, path):
        return any(fnmatch.fnmatch(path, g) for g in self.ignore)

    def allowed(self, name, s, path):
        if builtin_allowed(name, s, path):
            return True
        for check, match, paths in self.allow:
            if check and check != name:
                continue
            if match and not match.search(s):
                continue
            if paths is not None and not any(fnmatch.fnmatch(path, g) for g in paths):
                continue
            return True
        return False

    def line(self, text, path):
        """Names of the checks this line hits."""
        out = []
        for name, rx in self.pats.items():
            for m in rx.finditer(text):
                if not self.allowed(name, m.group(0), path):
                    out.append(name)
                    break
        return out

    def mask(self, text):
        """text with every hit replaced by its check name: a place to report, without the private part."""
        for name, rx in self.pats.items():
            text = rx.sub(lambda m: m.group(0) if self.allowed(name, m.group(0), "") else "[%s]" % name, text)
        return text

    def lines(self, commit, label, text, first=1, path=None):
        hits = []
        for n, l in enumerate(text.split("\n"), first):
            hits += [(commit, label, n, name) for name in self.line(l, label if path is None else path)]
        return hits

    def binary(self, commit, path, data, where):
        """A file git shows as binary: a common asset type passes; one that is text after all
        (marked -diff in .gitattributes) is scanned as text; any other is a hit, it cannot be read."""
        if self.allowed("binary-file", "", path):
            return []
        if data is not None and len(data) <= MAX_FILE_BYTES and b"\0" not in data[:8192]:
            return self.lines(commit, where, data.decode(errors="replace"), path=path)
        return [(commit, where, 0, "binary-file")]

    def patch(self, patch, read=None):
        """Added lines, new file names and binary files of a unified or combined (--cc) diff.
        read(commit, path) gives a binary file's bytes (None when it cannot)."""
        hits = []
        commit, path, line, header, seen = "", "", 0, False, set()
        masked = {}

        def where(p):
            if p not in masked:
                masked[p] = self.mask(p)
            return masked[p]

        def name_hits(p):
            if p and (commit, p) not in seen and not self.ignored(p):
                seen.add((commit, p))
                hits.extend((commit, where(p), 0, n) for n in self.line(p, p))

        for raw in patch.split("\n"):
            if raw.startswith("\x00"):
                commit, header = raw[1:13], False
                continue
            if raw.startswith("diff --git ") or raw.startswith("diff --cc ") or raw.startswith("diff --combined "):
                header = True
                if raw.startswith("diff --git "):
                    i = raw.rfind(" b/")
                    path = raw[i + 3:] if i >= 0 else ""
                else:
                    path = raw.split(" ", 2)[2]
                continue
            if header:
                if raw.startswith("+++ "):
                    p = raw[4:]
                    if p != "/dev/null":
                        path = p[2:] if p.startswith("b/") else p
                        name_hits(path)
                elif raw.startswith("rename to ") or raw.startswith("copy to "):
                    path = raw.split(" to ", 1)[1]
                    name_hits(path)
                elif raw.startswith("Binary files "):
                    if not raw.endswith(" and /dev/null differ") and path and not self.ignored(path):
                        name_hits(path)
                        asset = self.allowed("binary-file", "", path)
                        hits.extend(self.binary(commit, path, read(commit, path) if read and not asset else None,
                                                where(path)))
                elif raw.startswith("@@"):
                    header = False
                    m = re.search(r" \+(\d+)", raw)
                    line = int(m.group(1)) if m else 0
                continue
            if raw.startswith("@@"):
                m = re.search(r" \+(\d+)", raw)
                line = int(m.group(1)) if m else 0
                continue
            if raw.startswith("+"):
                text = raw[1:]
                if text.startswith("+"):  # combined diff: added against every parent
                    text = text[1:]
                if path and not self.ignored(path):
                    hits.extend((commit, where(path), line, n) for n in self.line(text, path))
                line += 1
        return hits

    def note(self):
        n = ", " + self.names_note
        if self.cfg_path:
            n += ", config %s" % os.path.relpath(self.cfg_path, self.top or os.getcwd())
        return n


def git(repo, *args):
    # the user's git config must not change what the scans see (prefixes, relative paths,
    # signatures, replaced objects)
    return subprocess.run(["git", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
                           "-c", "diff.relative=false", "-c", "log.showSignature=false", "-C", repo] + list(args),
                          capture_output=True, timeout=GIT_TIMEOUT, env=dict(os.environ, GIT_NO_REPLACE_OBJECTS="1"))


def git_out(top, *args, limit=MAX_DIFF_BYTES):
    r = git(top, *args)
    if r.returncode != 0:
        raise ScanError("git %s failed: %s" % (args[0], r.stderr.decode(errors="replace").strip()[:200]))
    if len(r.stdout) > limit:
        raise ScanError("git %s output is larger than %d MB" % (args[0], limit // 2**20))
    return r.stdout.decode(errors="replace")


def reader(top, mode):
    """read(commit, path) for Scanner.patch: from a commit (log), the index (staged) or the disk."""
    def read(commit, path):
        if mode == "disk":
            try:
                with open(os.path.join(top, path), "rb") as f:
                    return f.read(MAX_FILE_BYTES + 1)
            except OSError:
                return None
        spec = (":%s" if mode == "index" else commit + ":%s") % path
        r = git(top, "cat-file", "-s", spec)
        if r.returncode != 0 or int(r.stdout.strip() or 0) > MAX_FILE_BYTES:
            return None
        r = git(top, "cat-file", "blob", spec)
        return r.stdout if r.returncode == 0 else None
    return read


def toplevel(repo):
    r = git(repo, "rev-parse", "--show-toplevel")
    if r.returncode != 0:
        return None
    return r.stdout.decode(errors="replace").strip()


def untracked_patch(top):
    """Untracked, not-ignored files as a synthetic all-added patch (binary and oversized files
    as a binary line: they cannot be scanned)."""
    r = git(top, "ls-files", "--others", "--exclude-standard", "-z")
    out = []
    for rel in r.stdout.decode(errors="replace").split("\0"):
        if not rel:
            continue
        p = os.path.join(top, rel)
        out.append("diff --git a/%s b/%s" % (rel, rel))
        try:
            if os.path.islink(p) or not os.path.isfile(p):
                out.append("+++ b/%s" % rel)
                continue
            if os.path.getsize(p) > MAX_FILE_BYTES:
                out.append("Binary files /dev/null and b/%s differ" % rel)
                continue
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            out.append("Binary files /dev/null and b/%s differ" % rel)
            continue
        out += ["+++ b/%s" % rel, "@@ -0,0 +1 @@"]
        out += ["+" + l for l in data.decode(errors="replace").split("\n")]
    return "\n".join(out)


def scan_base(top, remote):
    """Refs that count as 'already pushed' for this push, and a label."""
    if remote is None:
        r = git(top, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        up = r.stdout.decode(errors="replace").strip()
        remote = up.split("/", 1)[0] if r.returncode == 0 and "/" in up else "origin"
    names = git(top, "remote").stdout.decode(errors="replace").split()
    if remote in names:
        refs = git(top, "for-each-ref", "--format=%(refname)", "refs/remotes/%s/" % remote).stdout.strip()
        if refs:
            return ["--not", "--remotes=%s" % remote], "remote %s" % remote
        return [], "remote %s (no tracking refs: whole history)" % remote
    return [], "push target %s (not a named remote: whole history)" % remote


def ident(s):
    """'Name <email> 1700000000 +0000' -> 'Name <email>'."""
    return re.sub(r"\s+-?\d+\s+[+-]\d{4}$", "", s.strip())


def meta_hits(sc, top, revs, own=None):
    """Messages, authors and committers of the commits `git log revs` lists. own: when a set, the
    author and committer are checked only for those commits (not other people's, already on a remote)."""
    out = git_out(top, "log", "--format=%x1e%H%x1f%an <%ae>%x1f%cn <%ce>%x1f%B", *revs, limit=MAX_HISTORY_BYTES)
    hits, shas = [], set()
    for rec in out.split("\x1e")[1:]:
        parts = rec.split("\x1f", 3)
        if len(parts) < 4:
            continue
        h, a, c, body = parts
        shas.add(h)
        if own is None or h in own:
            hits += sc.lines(h[:12], "<author>", a)
            hits += sc.lines(h[:12], "<committer>", c)
        hits += sc.lines(h[:12], "<message>", body.rstrip("\n"))
    return hits, shas


def tag_text(top, ref):
    """An annotated tag's header (tag name, tagger) and message, signature left out."""
    r = git(top, "cat-file", "tag", ref)
    if r.returncode != 0:
        return ""
    keep, sig = [], False
    for l in r.stdout.decode(errors="replace").split("\n"):
        if l.startswith("object ") or l.startswith("type "):
            continue
        if l.startswith("-----BEGIN PGP SIGNATURE-----") or l.startswith("-----BEGIN SSH SIGNATURE-----"):
            sig = True
        if not sig:
            keep.append(ident(l) if l.startswith("tagger ") else l)
        if l.startswith("-----END "):
            sig = False
    return "\n".join(keep)


def ref_hits(sc, top, only_tips=None, names=()):
    """Branch and tag names, and annotated tags' text. only_tips: a set of commits; then only refs
    whose commit is in it (new with this push) or whose name is in names are checked."""
    out = git_out(top, "for-each-ref", "--format=%(refname)%1f%(objecttype)%1f%(objectname)%1f%(*objectname)",
                  "refs/heads", "refs/tags")
    hits = []
    for row in out.split("\n"):
        if not row:
            continue
        ref, typ, obj, peeled = row.split("\x1f")
        short = ref.split("/", 2)[2]
        tip = peeled or obj
        if only_tips is not None and tip not in only_tips and short not in names and ref not in names:
            continue
        hits += sc.lines("", "<ref %s>" % ("tag" if ref.startswith("refs/tags/") else "branch"), short)
        if typ == "tag":
            hits += sc.lines("", "<tag %s>" % sc.mask(short)[:60], tag_text(top, ref))
    return hits


def leak_scan(repo, mode, remote=None, push_args=None):
    """mode 'unpushed', 'history' or 'worktree'. Returns (hits, note); hits None = could not run.
    push_args: the words after `git push` (refspecs, --tags), to check the refs it names."""
    try:
        top = toplevel(repo)
        if not top:
            return None, "not a git repository: %s" % repo
        sc = Scanner(top)
        if mode in ("unpushed", "history"):
            if mode == "unpushed":
                excl, label = scan_base(top, remote)
            else:
                excl, label = [], "the whole history"
            args = push_args or []
            notes = mode == "history" or any("refs/notes" in a for a in args)  # notes are pushed only by name
            revs = ["HEAD", "--branches", "--tags"] + (["--glob=refs/notes/*"] if notes else []) + excl
            limit = MAX_DIFF_BYTES if mode == "unpushed" else MAX_HISTORY_BYTES
            patch = git_out(top, "log", "-p", "--cc", "--no-color", "--no-ext-diff", "--no-textconv",
                            "--unified=0", "--format=%x00%H", *revs, limit=limit)
            hits = sc.patch(patch, reader(top, "commit"))
            own = None
            if mode == "unpushed":
                own = set(git_out(top, "log", "--format=%H", "HEAD", "--branches", "--tags",
                                  "--not", "--remotes", limit=limit).split())
            mh, shas = meta_hits(sc, top, revs, own)
            hits += mh
            args = push_args or []
            every = mode == "history" or any(a in ("--tags", "--all", "--mirror", "--follow-tags") for a in args)
            names = set()
            specs = push_positionals(args)[1:]  # the first one is the remote
            if not specs or any(x.lstrip("+").split(":")[0] == "HEAD" for x in specs):
                r = git(top, "symbolic-ref", "-q", "--short", "HEAD")
                if r.returncode == 0:
                    names.add(r.stdout.decode(errors="replace").strip())  # the branch a plain push sends
            for spec in specs:
                for part in spec.lstrip("+").split(":"):
                    if part:
                        names.add(part)
                        hits += sc.lines("", "<push refspec>", part)
            hits += ref_hits(sc, top, None if every else shas, names)
            n = len(shas)
            if mode == "history":
                note = "%d commit(s) in the whole history scanned" % n
            else:
                note = ("%d commit(s) not on %s scanned" % (n, label)) if n else ("no commits that are not already on %s" % label)
        else:
            r = git(top, "diff", "HEAD", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=0")
            if r.returncode != 0:  # no commits yet
                r = git(top, "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=0")
            if r.returncode != 0:
                return None, "git failed: %s" % r.stderr.decode(errors="replace").strip()[:200]
            patch = r.stdout.decode(errors="replace") + "\n" + untracked_patch(top)
            hits = sc.patch(patch, reader(top, "disk"))
            hits += identity_hits(sc, top)
            note = "uncommitted and untracked files scanned"
        return hits, note + sc.note()
    except ScanError as e:
        return None, str(e)
    except subprocess.TimeoutExpired:
        return None, "git timed out after %d s" % GIT_TIMEOUT


def identity_hits(sc, top, author=None, extra=(), tagger_only=False):
    """The author and committer the next commit (or tagger the next tag) would record. extra: the
    identity a command sets for itself (GIT_AUTHOR_EMAIL=..., -c user.email=...)."""
    hits = []
    for label, var in (("<author>", "GIT_AUTHOR_IDENT"), ("<committer>", "GIT_COMMITTER_IDENT")):
        if tagger_only and label == "<author>":
            continue
        if label == "<author>" and author:
            hits += sc.lines("", label, author)
            continue
        r = git(top, "var", var)
        if r.returncode == 0:
            hits += sc.lines("", label, ident(r.stdout.decode(errors="replace")))
    for e in extra:
        hits += sc.lines("", "<author>", e)
    return hits


def text_scan(text, label="text", cwd=None):
    """One text (a tracker post, release notes). Returns (hits, note); hits None = could not run."""
    try:
        top = toplevel(cwd or os.getcwd())
        sc = Scanner(top)
        return sc.lines("", label, text), "text scanned" + sc.note()
    except ScanError as e:
        return None, str(e)
    except subprocess.TimeoutExpired:
        return None, "git timed out after %d s" % GIT_TIMEOUT


def fmt_hits(hits):
    lines = []
    for c, p, l, n in hits[:MAX_REPORT]:
        where = p if l == 0 else "%s:%d" % (p, l)
        lines.append("%s %s [%s]" % (c or "worktree", where, n))
    if len(hits) > MAX_REPORT:
        lines.append("... %d more" % (len(hits) - MAX_REPORT))
    return "\n".join(lines)


# ---------------------------------------------------------------- outward text (P8b)

HEREDOC = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\n(.*?)^[ \t]*\2[ \t]*$",
                     re.S | re.M)
OUTWARD_RX = re.compile(r"\bgit\b|\bgh\b")  # aliases (git ci) can name a commit
REDIRECT = re.compile(r"^[<>&]+-?$")
WRAPPERS = {"sudo", "env", "time", "nice", "nohup", "command", "exec", "xargs", "timeout", "stdbuf", "ionice",
            "flock", "setsid", "unbuffer", "chronic"}
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "fi", "done", "time"}
# commands whose words are text, not a command they run: `echo git tag v3`, `grep "git commit"`
TEXT_CMDS = {"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "ack", "sed", "awk", "cat", "less", "more",
             "head", "tail", "man", "which", "type", "whereis", "help", "apropos", "jq", "tr", "wc", "sort"}
GIT_KINDS = ("commit", "tag", "merge", "notes", "commit-tree")
GIT_LONG_TAKES = {"--message", "--file", "--template", "--author", "--reuse-message", "--reedit-message",
                  "--fixup", "--squash", "--cleanup", "--date", "--trailer", "--pathspec-from-file",
                  "--local-user", "--sort", "--contains", "--no-contains", "--points-at", "--merged",
                  "--no-merged", "--format", "--color", "--column", "--strategy", "--strategy-option",
                  "--ref", "--into-name"}
GIT_SHORT_TAKES = {"commit": "mFtCc", "tag": "mFu", "merge": "mFsX", "notes": "mFcC", "commit-tree": "mFp"}
GIT_SHORT_OPTIONAL = {"commit": "Su", "tag": "n", "merge": "S", "notes": "", "commit-tree": "S"}
# item 28 (D-01): git takes any unique prefix of a subcommand's long option (`--mess` for `--message`, `--tag`
# for `--tags`), and the guard reads options by their full names. A short form of an option the guard reads,
# or of one that takes the next word (it would move which word is read as a path, tag name or remote), is
# denied: spell it in full. Git's own global options take no prefixes; gh takes none.
GIT_READ_LONG = {
    "commit": {"--message", "--file", "--template", "--trailer", "--author", "--all", "--include", "--only",
               "--dry-run", "--pathspec-from-file", "--interactive", "--patch"},
    "tag": {"--message", "--file", "--list", "--delete", "--verify", "--annotate", "--sign", "--local-user"},
    "merge": {"--message", "--file", "--abort", "--quit"},
    "notes": {"--message", "--file"},
    "commit-tree": set(),
    "push": {"--tags", "--all", "--mirror", "--follow-tags"} | {o for o in PUSH_OPTS_WITH_ARG if o.startswith("--")},
}


def abbreviated_option(kind, names):
    """(the first long option in names that is a short form of one the guard reads, the options it may stand
    for), or None. An exact name is never one."""
    full = GIT_READ_LONG[kind] | (set() if kind == "push" else GIT_LONG_TAKES)
    for n in names:
        if n.startswith("--") and len(n) > 2 and n not in full:
            could = sorted(f for f in full if f.startswith(n))
            if could:
                return n, could
    return None


def push_option_names(args):
    """The option words of `git push` (the part before `=`), the values of options that take one left out."""
    out, k = [], 0
    while k < len(args):
        a = args[k]
        if a == "--":
            break
        if a in PUSH_OPTS_WITH_ARG:
            k += 1
        elif a.startswith("-"):
            out.append(a.partition("=")[0])
        k += 1
    return out


def abbreviated_deny(what, found):
    return ("devproc (P8b): `%s` uses `%s`, git's short form of %s: git takes any unique prefix of a long "
            "option, but the guard reads options by their full names, so its checks would miss it. Spell the "
            "option in full." % (what, found[0], " or ".join("`%s`" % f for f in found[1])))
# gh commands that only read. Every other gh command (group and action) asks: it writes, or may write,
# to a shared place, and a new gh write is asked by default rather than let through (P17).
GH_READ = {"pr": {"view", "list", "ls", "status", "diff", "checks", "checkout", "co"},
           "issue": {"view", "list", "ls", "status"},
           "release": {"view", "list", "download", "verify", "verify-asset"},
           "repo": {"view", "list", "clone"},
           "run": {"view", "list", "watch", "download"},
           "workflow": {"view", "list"},
           "gist": {"view", "list", "clone"},
           "label": {"list"}, "secret": {"list"}, "variable": {"list", "get"}, "cache": {"list"},
           "project": {"list", "view", "item-list", "field-list"},
           "ruleset": {"list", "view", "check"},
           "search": None, "help": None, "completion": None, "version": None, "status": None, "browse": None,
           "auth": {"status"}, "config": {"get", "list"}, "extension": {"list", "search", "browse"},
           "alias": {"list"}, "org": {"list"}, "codespace": {"list", "view"},
           "attestation": {"verify", "download"}}  # None: every action of the group only reads
# gh writes that change a branch on GitHub, the same outcome as a push
GH_PUSH = {("pr", "merge"), ("pr", "update-branch"), ("pr", "revert")}  # gh repo sync REPO: see gh_call_hits
GH_CREATE = ("create", "new")  # gh's own alias of create
# gh options a command line may use before its action word without taking the next word
GH_SWITCH = {"-h", "--help", "--version"}
GH_API_PUSH = re.compile(r"/pulls/[^/\s]+/(?:merge|update-branch)\b|/merges\b|/merge-upstream\b|/git/refs\b|"
                         r"/contents/|/branches/[^/\s]+/rename\b|"
                         r"\b(?:mergePullRequest|enablePullRequestAutoMerge|mergeBranch|createCommitOnBranch|"
                         r"updateRef|updateRefs|createRef)\b")
GH_TEXT = {"-t", "--title", "-b", "--body", "-n", "--notes", "-m", "--message", "--desc",
           "--description", "-f", "--raw-field", "--subject", "--trailer"}  # -d: gist and repo only, see gh_call_hits
GH_FILE = {"-F", "--body-file", "--notes-file", "--input"}
# gh options that take a value, so the value is not taken for a subcommand word
GH_TAKES = GH_TEXT | GH_FILE | {"--field", "-R", "--repo", "--target", "-l", "--label", "-a", "--assignee",
                                "-B", "--base", "-H", "--head", "-X", "--method", "-r", "--reviewer", "-p",
                                "--project", "-M", "--milestone", "--jq", "-q", "--template", "-T",
                                "--notes-start-tag", "--discussion-category", "-e", "--env", "--state"}
MCP_FORGE = re.compile(r"(?i)(^|[_-])(github|gitlab|bitbucket|gitea|codeberg|forgejo)([_-]|$)")
# a forge MCP tool that only reads: its last name part starts with one of these words. Every other forge
# tool asks (a new write tool is asked by default rather than let through).
MCP_READ = re.compile(r"(?i)^(get|list|search|read|view|fetch|show|query|find|describe|download|whoami)(?:[_-]|$)"
                      r"|[_-](read|get|list|search|view)$")  # also issue_read, pull_request_read
# a forge MCP write that changes a branch (merge, push, a file commit or delete, a ref): asked as a push
MCP_PUSH_WORDS = {"merge", "push", "file", "files", "branch", "branches", "ref", "refs", "commit", "commits"}
IDENTITY_ENV = re.compile(r"^(GIT_(AUTHOR|COMMITTER)_(NAME|EMAIL)|EMAIL)=(.*)$", re.S)
IDENTITY_CFG = re.compile(r"^(user|author|committer)\.(name|email)=(.*)$", re.S)


def split_heredocs(text, cwd):
    """(text with every here-document body removed, the bodies git or gh may send). That is a
    here-document on a line that runs git or gh (`git commit -F - <<EOF`, `-m "$(cat <<EOF ...)"`),
    or one a variable keeps for a later call (`MSG=$(cat <<EOF ...)`). One that writes a file (`cat > f <<EOF`) is recorded in WRITTEN, so a
    later `-F f` in the same command reads it; any other (`python3 - <<EOF`) is not commit text."""
    bodies, out, pos = [], [], 0
    WRITTEN.clear()
    for m in HEREDOC.finditer(text):
        start = text.rfind("\n", 0, m.start()) + 1
        line = text[start:m.start()] + text[m.end(2):m.start(3)]
        # git or gh reads it, or a variable keeps it for a later call (`MSG=$(cat <<EOF`, `read -d '' MSG <<EOF`)
        if re.search(r"\b(git|gh)\b|\b[A-Za-z_][A-Za-z0-9_]*=[\"']?\$\(|^\s*read\b", line):
            bodies.append(m.group(3))
        else:
            w = re.search(r"(?<![<>&\d])>>?[ \t]*([^\s;&|<>]+)|\btee[ \t]+(?:-a[ \t]+)?([^\s;&|<>]+)", line)
            if w:
                dest = (w.group(1) or w.group(2)).strip("'\"")
                WRITTEN[os.path.normpath(os.path.join(cwd, os.path.expanduser(dest)))] = m.group(3)
        out.append(text[pos:m.start(3)])
        pos = m.end()
    out.append(text[pos:])
    return "".join(out), bodies


def clean_rest(rest):
    """(the words of a command without its redirections, here-string texts it reads on stdin)."""
    out, stdin, k = [], [], 0
    while k < len(rest):
        a = rest[k]
        nxt = rest[k + 1] if k + 1 < len(rest) else None
        if a.isdigit() and nxt is not None and REDIRECT.match(nxt):
            k += 1
            continue
        if REDIRECT.match(a):
            if a == "<<<" and nxt is not None:
                stdin.append(nxt)
            k += 2
            continue
        out.append(a)
        k += 1
    return out, stdin


def cmd_start(toks):
    """Index of the git, gh, shell or eval word a simple command runs, or None. Shell keywords
    (`if`, `then`, `{`, `!`), assignments and wrappers with their options (`sudo -u bob`,
    `nice -n 10`) may come first; a text command (`echo git tag`) runs none."""
    i = 0
    while i < len(toks) and (toks[i] in KEYWORDS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[i])):
        i += 1
    if i >= len(toks) or base(toks[i]) in TEXT_CMDS:
        return None
    for k in range(i, len(toks)):
        b = base(toks[k])
        if b in ("git", "git.exe", "gh") or b in SHELLS or toks[k] == "eval":
            return k
        if k > i and b in TEXT_CMDS:
            return None  # `env echo git commit`: the wrapper runs a text command
        if k > i and base(toks[i]) not in WRAPPERS:
            return None  # the command is something else; its later words are its arguments
    return None


def find_calls(text, cwd, depth=0, how="local", earlier=False):
    """git commit, tag, merge and notes calls and gh calls: list of (kind, dir, args, how, identity,
    stdin). kind is one of GIT_KINDS, "gh", or "unparsed" when the text cannot be split into commands.
    identity: what the command sets for the author (env, -c user.email=...); stdin: here-strings."""
    if depth > 4:
        return []
    segs = segments(text)
    if segs is None:
        return [("unparsed", cwd, [], "unsure", [], [])] if OUTWARD_RX.search(text) else []
    found = []
    anywhere = earlier or any(changes_config(s) for s in segs if isinstance(s, list))  # backticks run first
    for inner in re.findall(r"`([^`]*)`", text):
        found += find_calls(inner, cwd, depth + 1, how, anywhere)
    cur, stack = cwd, []
    for seg in segs:
        if seg == "(":
            stack.append(cur)
            continue
        if seg == ")":
            cur = stack.pop() if stack else cwd
            continue
        toks = seg
        prior, earlier = earlier, earlier or changes_config(toks)  # item 28 (D-03)
        lead = [t for t in toks if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t)]
        if lead and lead[0] in ("cd", "pushd"):
            dest = lead[1] if len(lead) > 1 and not lead[1].startswith("-") else "~"
            cur = os.path.normpath(os.path.join(cur, os.path.expanduser(dest)))
            continue
        seg_how = "remote" if lead and base(lead[0]) in REMOTE_RUNNERS else how
        env_git = any(re.match(r"^GIT_(DIR|WORK_TREE|COMMON_DIR)=", t) for t in toks)
        i = cmd_start(toks)
        if i is None:
            continue
        t, b = toks[i], base(toks[i])
        idn = [m.group(4) for m in map(IDENTITY_ENV.match, toks[:i]) if m]
        if b in ("git", "git.exe"):
            sub, repo, gitdir, rest = git_subcommand(toks, i, cur)
            for k in range(i + 1, len(toks) - 1):
                if toks[k] == "-c":
                    m = IDENTITY_CFG.match(toks[k + 1])
                    if m:
                        idn.append(m.group(3))
                if toks[k] == sub:
                    break
            if sub and not is_git_command(sub):
                if own_config(toks, i, prior):  # item 28 (D-03): an alias the command sets or reads itself, unread
                    if seg_how != "remote":
                        found.append(("commit", repo, rest, "unsure", idn, []))
                    continue
                exp, _ = alias_chain(sub, repo)  # follows an alias of an alias
                if exp and exp[0] in GIT_KINDS:
                    sub, rest = exp[0], exp[1:] + rest
            if sub in GIT_KINDS:
                rest, stdin = clean_rest(rest)
                h = "unsure" if seg_how == "local" and (env_git or gitdir) else seg_how
                found.append((sub, repo, rest, h, idn, stdin))
        elif b == "gh":
            rest, stdin = clean_rest(toks[i + 1:])
            found.append(("gh", cur, rest, seg_how, [], stdin))
        elif b in SHELLS:
            script = shell_script(toks, i)
            if script is not None:
                found += find_calls(script, cur, depth + 1, seg_how, prior)
        elif t == "eval" and i + 1 < len(toks):
            found += find_calls(" ".join(toks[i + 1:]), cur, depth + 1, seg_how, prior)
    return found


def git_opts(kind, rest):
    """(list of (option, value or None), positionals) of a git commit, tag, merge or notes."""
    out, pos, k = [], [], 0
    takes, optional = GIT_SHORT_TAKES[kind], GIT_SHORT_OPTIONAL[kind]
    while k < len(rest):
        a = rest[k]
        if a == "--":
            pos += rest[k + 1:]
            break
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if eq:
                out.append((name, val))
            elif name in GIT_LONG_TAKES and k + 1 < len(rest):
                out.append((name, rest[k + 1]))
                k += 1
            else:
                out.append((name, None))
        elif a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                c = a[j]
                if c in takes:
                    v = a[j + 1:]
                    if not v and k + 1 < len(rest):
                        v = rest[k + 1]
                        k += 1
                    out.append(("-" + c, v))
                    break
                if c in optional:
                    out.append(("-" + c, a[j + 1:] or None))
                    break
                out.append(("-" + c, None))
                j += 1
        else:
            pos.append(a)
        k += 1
    return out, pos


STDIN_PATHS = ("-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0")
WRITTEN = {}  # path -> text a here-document in the same command writes to it (`cat > msg <<EOF`)


def read_text(path, cwd, stdin):
    """A message or notes file; "-" (or /dev/stdin) is stdin: the here-documents and here-strings.
    A file a here-document in the same command writes is read from that here-document. None when
    it cannot be read, also stdin from a pipe, which the hook cannot see."""
    if path in STDIN_PATHS:
        return "\n".join(stdin) if stdin else None
    full = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
    if full in WRITTEN:
        return WRITTEN[full]
    return read_file(path, cwd)


def git_call_hits(kind, repo, rest, stdin, idn):
    """Scan what a git commit, tag, merge or notes call records. Returns (hits, note, what) or None
    when the call records nothing (a listing); hits None = could not run."""
    opts, pos = git_opts(kind, rest)
    names = {o for o, _ in opts}
    if kind == "tag" and (not pos or names & {"-l", "--list", "-d", "--delete", "-v", "--verify"}):
        return None
    if kind == "commit" and "--dry-run" in names:
        return None
    if kind == "notes" and not (pos and pos[0] in ("add", "append", "edit")):
        return None
    if kind == "merge" and not names & {"-m", "--message", "-F", "--file"}:
        return None  # merges other commits, which a push scans; no text of its own
    what = "git %s" % kind
    try:
        top = toplevel(repo)
        if not top:
            raise ScanError("not a git repository, or a folder that does not exist yet")
        sc = Scanner(top)
        hits, author = [], None
        for o, v in opts:
            if v is None:
                continue
            if o in ("-m", "--message", "--trailer"):
                hits += sc.lines("", "<message>", v)
            elif o in ("-F", "--file") or (kind == "commit" and o in ("-t", "--template")):
                body = read_text(v, repo, stdin)
                if body is None:
                    raise ScanError("cannot read the message given with %s (a file that is missing, or "
                                    "stdin from a pipe)" % o)
                hits += sc.lines("", "<message file>", body)
            elif o == "--author":
                author = v
        if not names & {"-F", "--file"}:
            for b in stdin:  # here-documents and here-strings the call reads: `-m "$(cat <<EOF ...)"`
                hits += sc.lines("", "<here-document>", b)
        if kind == "tag":
            hits += sc.lines("", "<tag name>", pos[0])
            annotated = names & {"-a", "--annotate", "-s", "--sign", "-u", "--local-user", "-m", "--message",
                                 "-F", "--file"}
            if annotated:
                hits += identity_hits(sc, top, None, idn, tagger_only=True)
        elif kind == "commit":
            every = names & {"-a", "--all", "-i", "--include", "-o", "--only"} or pos
            mode = "disk" if every else "index"
            r = git(top, "diff", "HEAD" if every else "--cached", "--no-color", "--no-ext-diff",
                    "--no-textconv", "--unified=0")
            if r.returncode != 0:  # no commits yet
                r = git(top, "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=0")
                mode = "index"
            if r.returncode != 0:
                raise ScanError("git diff failed: %s" % r.stderr.decode(errors="replace").strip()[:200])
            if len(r.stdout) > MAX_DIFF_BYTES:
                raise ScanError("the change is larger than %d MB" % (MAX_DIFF_BYTES // 2**20))
            hits += sc.patch(r.stdout.decode(errors="replace"), reader(top, mode))
            hits += identity_hits(sc, top, author, idn)
        elif kind in ("merge", "commit-tree"):
            hits += identity_hits(sc, top, None, idn)
        return hits, "%s scanned%s" % ({"commit": "message, staged changes and identity",
                                        "tag": "tag name, message and tagger", "merge": "message and identity",
                                        "commit-tree": "message and identity",
                                        "notes": "note text"}[kind], sc.note()), what
    except ScanError as e:
        return None, str(e), what
    except subprocess.TimeoutExpired:
        return None, "git timed out after %d s" % GIT_TIMEOUT, what


def gh_call_hits(cwd, rest, stdin):
    """Scan the text a gh command sends. Returns (hits, note, what, publishes) or None when it
    only reads and sends no text devproc knows of; hits None = could not run. publishes: False (reads),
    "push" (changes a branch on GitHub), "nohead" (gh pr create without --head: gh may push the
    branch itself) or "publish" (any other write)."""
    words, k, unsure = [], 0, False
    while k < len(rest):
        a = rest[k]
        if a.startswith("-"):
            if len(words) < 2 and "=" not in a and a not in GH_TAKES and a not in GH_SWITCH:
                unsure = True  # gh may take the next word as this option's value: the action word is not sure
            k += 2 if ("=" not in a and a in GH_TAKES) else 1
            continue
        words.append(a)
        k += 1
    if not words:
        return None
    group, action = words[0], (words[1] if len(words) > 1 else "")
    # one word (gh status, gh pr) only reads or prints help, unless it is a user's gh alias: those ask
    reads = (group in GH_READ and (GH_READ[group] is None or action in GH_READ[group] or not action)
             and not unsure) or "--help" in rest or "-h" in rest
    publishes = False if reads else "push" if (group, action) in GH_PUSH else "publish"
    if (group, action) == ("repo", "sync") and len(words) > 2:
        publishes = "push"  # gh repo sync OWNER/REPO updates that repository on GitHub
    if group == "pr" and action in GH_CREATE and not reads and not any(  # in gh api, -H is --header
            a in ("-H", "--head") or a.startswith("--head=") or (a.startswith("-H") and len(a) > 2)
            for a in rest):
        publishes = "nohead"
    # close -c/--comment takes the comment text (in gh pr review, --comment is a switch)
    closing = action == "close" and group in ("pr", "issue")
    what = "gh " + " ".join(words[:2])
    texts = []
    method, fields = None, []
    try:
        k = 0
        while k < len(rest):
            a = rest[k]
            name, eq, val = a.partition("=") if a.startswith("--") else (a, "", "")
            if not eq and (name in GH_TAKES or (name == "-d" and group in ("gist", "repo"))
                           or (closing and name in ("-c", "--comment"))):
                val = rest[k + 1] if k + 1 < len(rest) else ""
                k += 1
            k += 1
            if group == "api":
                if name in ("-X", "--method"):
                    method = val.upper()
                elif name.startswith("-X") and len(name) > 2:
                    method = name[2:].upper()
                if name in ("-f", "--raw-field", "-F", "--field", "--input"):
                    fields.append(val)
            if name in GH_TEXT or (name == "-d" and group in ("gist", "repo")) or (
                    closing and name in ("-c", "--comment")):
                texts.append(("<%s>" % name.lstrip("-"), val))
            elif group == "pr" and (name in ("-H", "--head") or (name.startswith("-H") and len(name) > 2)):
                texts.append(("<head>", val if name in ("-H", "--head") else name[2:]))  # a branch name
            elif name in ("-F", "--field") and group == "api":
                key, _, v = val.partition("=")
                if v.startswith("@"):
                    body = read_text(v[1:] if v != "@-" else "-", cwd, stdin)
                    if body is None:
                        raise ScanError("cannot read a field file (missing, or stdin from a pipe)")
                    texts.append(("<field file>", body))
                    fields.append(body)
                else:
                    texts.append(("<field>", val))
            elif name in GH_FILE:
                body = read_text(val, cwd, stdin)
                if body is None:
                    raise ScanError("cannot read the text given with %s (a file that is missing, or stdin "
                                    "from a pipe)" % name)
                texts.append(("<%s>" % name.lstrip("-"), body))
                if group == "api":
                    fields.append(body)  # --input: the request body, e.g. a graphql mutation
        if group == "api":
            # gh api sends a POST when it has fields, unless -X GET; a graphql call writes only with a mutation
            if words[1] == "graphql":
                writes = any(re.search(r"\bmutation\b", f) for f in fields)
            else:
                writes = method not in (None, "GET") or (bool(fields) and method is None)
            publishes = False if not writes else (
                "push" if any(GH_API_PUSH.search(x) for x in [words[1]] + fields) else "publish")
        if group == "release" and action in ("create", "edit") and len(words) > 2:
            texts.append(("<tag name>", words[2]))
        texts += [("<here-document>", b) for b in stdin]
        if not texts and not publishes:
            return None
        sc = Scanner(toplevel(cwd))
        hits = []
        for label, t in texts:
            hits += sc.lines("", label, t)
        if group == "api":
            # in an API call (its fields, query, input) a node id is the board's address, not published text
            hits = [h for h in hits if h[3] != "board-node-id"]
        return hits, "%d text(s) scanned%s" % (len(texts), sc.note()), what, publishes
    except ScanError as e:
        return None, str(e), what, publishes
    except subprocess.TimeoutExpired:
        return None, "git timed out after %d s" % GIT_TIMEOUT, what, publishes


def json_strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from json_strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from json_strings(x)


ALLOW_HINT = ("A false alarm: only the owner adds a narrow \"privacyAllow\" entry (check, match or paths, and a "
              "reason) to .claude/devproc/config.json. Never change git config, the identity or devproc's config "
              "to pass a check.")
IDENTITY_HINT = ("The hit is the git identity (<author>/<committer>): the owner either switches to a noreply "
                 "address or allows theirs once, e.g. {\"check\": \"email\", \"paths\": [\"<author>\", "
                 "\"<committer>\"], \"reason\": \"...\"} under privacyAllow.")


def privacy_deny(what, hits, note):
    ident_hit = any(p in ("<author>", "<committer>") for _, p, _, _ in hits)
    return ("devproc (P8b privacy): %s would record or publish private data (%d hit(s); %s):\n%s\n"
            "Leave it out or use made-up values (example.com, /home/user, tail0000.ts.net). %s%s"
            % (what, len(hits), note, fmt_hits(hits), ALLOW_HINT, (" " + IDENTITY_HINT) if ident_hit else ""))


NO_TASK_ASK = ("devproc (work in a task): this commit is in a devproc folder with no open task "
               "(.claude/devproc/CURRENT names none, or its TASK.md is not open), so its decisions, baseline and "
               "evidence are not recorded. Open one with /devproc:start, or resume a parked one, before committing.")


# TASK.md's "- Status: open|parked ...|closed ..." line; also written "Status:", "-   Status:", "**Status:**"
TASK_STATUS = re.compile(r"(?im)^[ \t]*(?:[-*][ \t]*)?\**status(?::\**|\**[ \t]*:)[ \t]*\**[ \t]*([a-z]+)")


def no_open_task(repo):
    """True when the repo's top level (or its main checkout) has devproc and no open task: CURRENT missing
    or empty, its TASK.md missing, or its Status line not open. A TASK.md without a Status line (made
    before 0.2.5) counts as open. A CURRENT that is not a plain folder name counts as none. False when the
    folder has no devproc."""
    r = git(repo, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    lines = r.stdout.decode(errors="replace").splitlines() if r.returncode == 0 else []
    if len(lines) != 2:
        return False
    roots = [lines[0], os.path.dirname(lines[1])]  # the top level, then a linked worktree's main checkout
    for root in roots:
        dp = os.path.join(root, ".claude", "devproc")
        if not os.path.isfile(os.path.join(dp, "config.json")):
            continue
        try:
            with open(os.path.join(dp, "CURRENT"), encoding="utf-8", errors="replace") as f:
                name = f.read().strip()
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                return True
            with open(os.path.join(dp, "tasks", name, "TASK.md"), encoding="utf-8", errors="replace") as f:
                task = f.read()
        except (OSError, ValueError):
            return True
        m = TASK_STATUS.search(task)
        return m is not None and m.group(1).lower() != "open"
    return False


# Unattended mode (see scripts/unattended.py): the owner's mandate lets the task's one branch be pushed to
# origin, and its pull request opened, without an ask. The agent may not write the mandate (a tripwire: the
# agent runs as the same user, so a disguised script could still write it; what it could gain is bounded
# to that one branch, still leak-scanned, and a PR the owner reviews).
MANDATE_WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
# the command (since 0.2.16 `devproc`; `devproc-unattended` is its old name, kept one release) and its script
MANDATE_PROGS = ("devproc", "devproc-unattended", "unattended.py")
# the command's subcommands the agent may run: status reads; pause only switches down (to step-gated); push, pr
# and ship only in the exact form mandate_cmd checks
MANDATE_AGENT_SUBS = ("status", "pause", "push", "pr", "ship", "gate")
# the owner's switch files in .claude/devproc/: unattended and autonomous mode, the record of a pause, and the
# one-time pass for a push the owner clicked (item 25)
SWITCH_FILES = ("UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS", "RELEASEPASS")
# item 36 (D-01): the record of the tasks the owner's close click closed, written by the choice-prompt hook only;
# protected like the switch files, never deleted as stale
CLOSED_FILE = "CLOSED"
PROTECTED_FILES = SWITCH_FILES + (CLOSED_FILE,)
# one-time passes from the owner's click: a push (item 25), a tracker post (item 35) or the GitHub release of a
# commit+push click (item 49), 10 minutes each
PASS_FILES = ("PUSHPASS", "POSTPASS", "RELEASEPASS")
# the only push a pass lets through: git push <remote> <ref> [<ref> ...], no options, nothing else in the command
PLAIN_PUSH = re.compile(r"git push ([A-Za-z0-9_][A-Za-z0-9._-]*)((?: [A-Za-z0-9_][A-Za-z0-9._/-]*)+)")
PROG_TEXT = re.compile(r"devproc-unattended|unattended\.py|(?<![\w./-])devproc(?![\w./-])")
# commands that only read the files they name (a redirect onto the mandate is still refused)
MANDATE_READERS = {"grep", "rg", "cat", "head", "tail", "less", "more", "ls", "stat", "file", "wc", "diff", "cmp",
                   "sha256sum", "md5sum", "jq", "echo", "printf", "test", "[", "[[", "read"}
MANDATE_GIT_READS = {"grep", "log", "show", "diff", "status", "blame", "ls-files"}  # git commands that only read
# the switch run as text fed to a shell or interpreter: a pipe into one, or a here-document one reads
SWITCH_TEXT = re.compile(r"(?:devproc-unattended|unattended\.py|(?<![\w./-])devproc)['\"]?\s*[,\s]\s*['\"]?"
                         r"(?:on|off|--hook)\b")
FED_TO_SHELL = re.compile(r"\|\s*(?:\S*/)?(?:bash|sh|zsh|dash|ksh|python[0-9.]*)\b|(?:^|[;&|(\n]\s*)(?:\S*/)?"
                          r"(?:bash|sh|zsh|dash|ksh|python[0-9.]*)\b[^\n]*<<")
# a mandate only ever names a branch outside this list (unattended.py refuses the same names)
MANDATE_REFUSED_BRANCHES = ("main", "master", "develop", "dev", "trunk", "gh-pages", "prod", "production", "staging",
                            "release")
OWN_SWITCHES = {name: os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", name))
                for name in ("devproc", "devproc-unattended")}
MANDATE_DENY = ("devproc (modes): only the owner switches autonomous or unattended mode on, by picking it in a "
                "choice prompt with the header Mode (/devproc:mode). The agent may read the state (devproc status), "
                "switch the task down to step-gated (devproc pause \"<reason>\"), write a gate line (devproc gate "
                "\"<text>\"), and use `devproc ship`, `push` and `pr`, but not write, move or remove .claude/devproc/UNATTENDED, AUTONOMOUS, PAUSED, PUSHPASS, "
                "POSTPASS, RELEASEPASS (the owner's push, post and release passes) or CLOSED (the tasks the owner's "
                "close click closed), or run any other subcommand or the hook.")


def mandate_stale(dp, name="UNATTENDED"):
    """True when dp (a .claude/devproc folder) holds the switch file `name` (UNATTENDED, AUTONOMOUS or PAUSED)
    and it no longer belongs to the current, open task: CURRENT is missing, empty or names another task, that
    task's TASK.md is missing or its Status is not open, or the file cannot be read. A checkout on another
    branch does not make it stale."""
    path = os.path.join(dp, name)
    if not os.path.lexists(path):
        return False
    try:
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
        if name in PASS_FILES and not (isinstance(m, dict) and isinstance(m.get("expires"), int)
                                       and time.time() <= m["expires"]):
            return True  # a push or post pass lasts 10 minutes
        with open(os.path.join(dp, "CURRENT"), encoding="utf-8", errors="replace") as f:
            name = f.read().strip()
        with open(os.path.join(dp, "tasks", name, "TASK.md"), encoding="utf-8", errors="replace") as f:
            st = TASK_STATUS.search(f.read())
    except (OSError, ValueError):
        return True
    if not isinstance(m, dict) or not name or m.get("task") != name:
        return True
    if st is not None and st.group(1).lower() != "open":
        # item 36 (D-01): the close click closes the task at once; its own post pass stays for its posts
        if path.endswith(os.sep + "POSTPASS") and m.get("closes") is True:
            try:
                return name not in closed_tasks(os.path.join(dp, CLOSED_FILE))
            except (OSError, ValueError):
                return True
        return True
    return False


# item 33 (D-02): the mode a switch file holds, and TASK.md's Mode line (unattended.py's MODE_LINE)
MODE_SWITCHES = {"UNATTENDED": "unattended", "AUTONOMOUS": "autonomous"}
MODE_LINE = re.compile(r"(?m)^([ \t]*[-*][ \t]*\**Mode\**[ \t]*:\**[ \t]*)[^\n]*$")


def end_mode_line(dp, name):
    """item 33 (D-02): a mode switch burnt because its task was parked, closed or left ends that task's mode for
    good, so its TASK.md's Mode line says step-gated from now on: a resumed task then gets no lost-switch note.
    Only a line that names the switch's own mode is changed; anything unexpected changes nothing."""
    mode = MODE_SWITCHES.get(name)
    if mode is None:
        return
    try:
        with open(os.path.join(dp, name), encoding="utf-8") as f:
            m = json.load(f)
        task = m.get("task") if isinstance(m, dict) else None
        # review round 3: one folder name, never a path (an absolute name would drop the start of the compare below)
        if not isinstance(task, str) or not task or "/" in task:
            return
        # S-1 (review round 2, D-03): the task's folder must be itself under the real tasks/ folder (no link on the
        # way, no "..", no name that leaves it), and TASK.md no link, of a size a TASK.md has
        tdir = os.path.join(dp, "tasks", task)
        if os.path.realpath(tdir) != os.path.join(os.path.realpath(dp), "tasks", task):
            return
        path = os.path.join(tdir, "TASK.md")
        # round 3: opened without following a link, also one swapped in after a check, and checked on that one open
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            # before fdopen; a folder fails there, a pipe reads empty (no Mode line): only the size is checked here
            st = os.fstat(fd)
            if st.st_size > 1024 * 1024:
                os.close(fd)
                return
            f = os.fdopen(fd, encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with f:
            text = f.read()
        lm = MODE_LINE.search(text)
        words = lm.group(0)[len(lm.group(1)):].split() if lm else []
        # unattended.py's lost_switch reads the word the same way (review round 2)
        if not words or words[0].strip("`*_.,;:").lower() != mode:
            return
        text = (text[:lm.start()] + lm.group(1) + "step-gated  (%s ended at %s: the task was parked, closed or not "
                "current)" % (mode, datetime.datetime.now().astimezone().isoformat(timespec="seconds"))
                + text[lm.end():])
        import tempfile  # here, not at the top: only a burn needs it, every tool call loads this file
        # a new temp file (never a name an agent could plant a link at) renamed over TASK.md
        fd, tmp = tempfile.mkstemp(prefix=".TASK.md.", suffix=".devproc-tmp", dir=tdir)
        try:
            os.fchmod(fd, stat.S_IMODE(st.st_mode))  # round 3: TASK.md keeps its mode (mkstemp makes 0600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)  # the new temp file only
            raise
    except (OSError, ValueError):
        pass


def burn_stale_mandate(dp):
    """Delete a stale switch file (UNATTENDED, AUTONOMOUS, PAUSED, an expired PUSHPASS, POSTPASS or RELEASEPASS),
    so a task that is closed or parked and later set back to open does not get it back: the owner switches the mode on again."""
    for name in SWITCH_FILES:
        if mandate_stale(dp, name):
            try:  # item 33 (D-02); never in the way of the burn itself (review round 2)
                end_mode_line(dp, name)
            except Exception:  # noqa: BLE001
                pass
            try:
                os.remove(os.path.join(dp, name))
            except OSError:
                pass


def pass_git(cwd, *args):
    """git's stdout as text, or None; without GIT_* variables (as unattended.py runs it, so both see the same)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=GIT_TIMEOUT, env=env)
    return r.stdout.strip() if r.returncode == 0 else None


def pass_fingerprint(cwd):
    """unattended.py's fingerprint(): git's config (every scope, branch.* left out) and the hooks git would run."""
    h = hashlib.sha256()
    for line in sorted((pass_git(cwd, "config", "--list", "--show-scope") or "").splitlines()):
        if not line.split("\t", 1)[-1].lower().startswith("branch."):
            h.update(line.encode() + b"\n")
    hooks = pass_git(cwd, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    if hooks and os.path.isdir(hooks):
        for name in sorted(os.listdir(hooks)):
            p = os.path.join(hooks, name)
            if name.endswith(".sample") or not os.path.isfile(p):
                continue
            h.update(b"hook " + name.encode() + b"\n")
            with open(p, "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def pass_full_ref(cwd, name):
    """unattended.py's full_ref(): refs/heads/<name> or refs/tags/<name> (or the full name), else None."""
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9._/-]*$", name) or ".." in name or name.endswith((".lock", "/")):
        return None
    if name.startswith("refs/"):
        names = [name] if name.startswith(("refs/heads/", "refs/tags/")) else []
    else:
        names = ["refs/heads/" + name, "refs/tags/" + name]
    found = [n for n in names if pass_git(cwd, "rev-parse", "--verify", "-q", n)]
    return found[0] if len(found) == 1 else None


def push_pass_allow(cmd, cwd):
    """The allow reason when the owner's one-time push pass (.claude/devproc/PUSHPASS, written by the Push click
    hook) is for exactly this plain push, now: the pass is deleted first. Else None: the push asks as before."""
    m = PLAIN_PUSH.fullmatch(cmd)
    if not m:
        return None
    dp = devproc_dir_up(cwd)
    if not dp:
        return None
    path = os.path.join(dp, "PUSHPASS")
    # an expired pass or another task's was deleted by burn_stale_mandate at the start of this call; one it could
    # not delete cannot be removed below either, so it lets nothing through
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        p = json.load(f)
    refs = {}
    nxt = p.get("next")
    if nxt:  # commit + push (item 35): one new commit with the clicked tree, its only parent the clicked commit
        names = m.group(2).split()
        tag = nxt.get("tag")  # item 49: and the tag named in the click, an annotated tag on that commit
        if len(names) != (2 if tag else 1) or pass_full_ref(cwd, names[0]) != nxt.get("ref"):
            return None
        sha = pass_git(cwd, "rev-parse", "--verify", "-q", nxt["ref"])
        if (not sha or pass_git(cwd, "rev-parse", "--verify", "-q", sha + "^{tree}") != nxt.get("tree")
                or (pass_git(cwd, "rev-list", "--parents", "-n", "1", sha) or "").split() != [sha, nxt.get("parent")]):
            return None
        if tag and (pass_full_ref(cwd, names[-1]) != tag or pass_git(cwd, "cat-file", "-t", tag) != "tag"
                    or pass_git(cwd, "rev-parse", "--verify", "-q", tag + "^{commit}") != sha):
            return None
    for name in ([] if nxt else m.group(2).split()):
        full = pass_full_ref(cwd, name)
        if full is None:
            return None
        refs[full] = pass_git(cwd, "rev-parse", "--verify", "-q", full)
    common = pass_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    # the push URLs come from git's config, which the fingerprint covers (every scope)
    if (p.get("remote") != m.group(1) or p.get("refs") != refs or not common
            or os.path.realpath(common) != p.get("repo")
            or pass_fingerprint(cwd) != p.get("fingerprint")):
        return None
    try:
        os.remove(path)  # once: a pass that cannot be removed lets nothing through
    except OSError:
        return None
    return ("devproc: push approved by the owner's Push click at %s (a one-time pass, now used; leak scan clean)."
            % p.get("at"))


# item 49, security finding S-1: a pass compares words, and the tokenizer reads a newline as a space while the shell
# ends a command there; so the command a pass lets through is one line of plain words (no `$`, backticks, quotes,
# globs) and single spaces, nothing else (it replaces the word-by-word check of review round 1 of item 35)
PASS_LINE = re.compile(r"[A-Za-z0-9_./-]+(?: [A-Za-z0-9_./-]+)*")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def post_pass_allow(cmd, cwd):
    """The allow reason when the owner's one-time post pass (.claude/devproc/POSTPASS, written by the Post click
    hook, item 35) is for exactly this tracker post, now: `python3 -I <devproc's own tracker.py> post <id> <file>
    --sha256 <hex>` alone, in plain words, run from the project's root, the item and the file's sha256 as clicked, the config
    unchanged since the click. The pass is deleted first. Else None: the post asks as before."""
    # review round 1 (S-1): only plain words (no `$`, backticks, globs, spaces: what the guard checks is what the
    # shell runs; a chain, pipe or redirect adds words the count below refuses), and python3 exactly, with -I
    if not PASS_LINE.fullmatch(cmd.strip()):  # S-1: one line, plain words (a newline ends the shell's command)
        return None
    toks = tokenize(cmd.strip())
    if not toks or toks[:2] != ["python3", "-I"]:
        return None
    toks = toks[:1] + toks[2:]
    # item 42 (D-01): `--done` last, for an item the click set Done (its task shipped)
    done = len(toks) == 8 and toks[7] == "--done"
    if done:
        toks = toks[:7]
    if len(toks) != 7 or toks[2] != "post" or toks[5] != "--sha256" or not re.fullmatch(r"[0-9a-f]{64}", toks[6]):
        return None
    own = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker.py"))
    if os.path.realpath(os.path.join(cwd, toks[1])) != own:
        return None
    dp = devproc_dir_up(cwd)
    if not dp or os.path.realpath(dp) != os.path.realpath(os.path.join(cwd, ".claude", "devproc")):
        return None  # tracker.py reads the config of the folder it runs in: the one the pass pinned
    path = os.path.join(dp, "POSTPASS")
    # an expired pass or another task's was deleted by burn_stale_mandate at the start of this call
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        p = json.load(f)
    # item 42 (D-01): one click may pass several posts, one per item, each once; an older pass holds one post
    posts = p.get("posts") if isinstance(p, dict) and isinstance(p.get("posts"), list) else (
        [{"id": p.get("id"), "sha256": p.get("sha256"), "done": False}] if isinstance(p, dict) else [])
    entry = next((e for e in posts if isinstance(e, dict) and e.get("id") == toks[3]
                  and e.get("sha256") == toks[6] and bool(e.get("done")) == done), None)
    if (entry is None or sha256_file(os.path.join(cwd, toks[4])) != toks[6]
            or sha256_file(os.path.join(dp, "config.json")) != p.get("config")):
        return None
    rest = [e for e in posts if e is not entry]
    try:  # once per post: a pass that cannot be removed or rewritten lets nothing through
        os.remove(path)
        if rest:
            write_pass(dp, path, dict(p, posts=rest))
    except OSError:
        return None
    return ("devproc: tracker post%s approved by the owner's Post click at %s (a one-time pass for item %s, now used; "
            "tracker.py scans the text and checks the file's sha256)." % (" and Done" if done else "", p.get("at"),
                                                                          toks[3]))


def write_pass(dp, path, data):
    """Write a pass file again with the posts left (item 42): a new temp file in the devproc folder, renamed over
    the path, so a link planted there is replaced, never followed."""
    import tempfile  # here, not at the top: only a pass with posts left needs it, every tool call loads this file
    fd, tmp = tempfile.mkstemp(prefix=".POSTPASS.", suffix=".devproc-tmp", dir=dp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def release_pass_allow(cmd, cwd):
    """The allow reason when the owner's one-time release pass (.claude/devproc/RELEASEPASS, written by a commit+push
    click that named the tag and the notes, item 49) is for exactly this release: `gh release create <tag>
    --verify-tag --notes-file <file>` alone, in plain words, run from the project's root; the tag an annotated tag on
    a commit with the clicked tree and parent, and the same tag object on the pushed remote, the repo's only remote
    (gh picks the repo itself: review round 1, S3); no GH_REPO or GH_HOST; the file a regular file (no symlink) with
    the clicked sha256; git's config unchanged since the click. The pass is deleted first. Else None: the release
    asks as before. gh reads the notes file after this check: a change in that moment is not seen."""
    if not PASS_LINE.fullmatch(cmd.strip()):  # S-1: one line, plain words (a newline ends the shell's command)
        return None
    toks = tokenize(cmd.strip())
    if (not toks or len(toks) != 7
            or toks[:3] != ["gh", "release", "create"] or toks[4:6] != ["--verify-tag", "--notes-file"]):
        return None
    if os.environ.get("GH_REPO") or os.environ.get("GH_HOST"):  # gh would publish to another repo or host
        return None
    if toks[6] in STDIN_PATHS or toks[6].startswith("-"):  # gh reads stdin for "-", not the file checked here
        return None
    notes = os.path.join(cwd, toks[6])
    try:
        st = os.lstat(notes)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):  # a symlink or a FIFO could give the checks other bytes than gh reads
        return None
    dp = devproc_dir_up(cwd)
    own = os.path.realpath(os.path.join(cwd, ".claude", "devproc"))  # gh reads the repo of the folder it runs in
    if not dp or os.path.realpath(dp) != own:
        return None
    path = os.path.join(dp, "RELEASEPASS")
    # burn_stale_mandate deleted an expired pass or another task's when this call started; a symlink is refused
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        p = json.load(f)
    # the privacy scan reads the first 2 MiB of a file (read_file): a larger file was not scanned whole
    if (not isinstance(p, dict) or p.get("tag") != toks[3] or st.st_size > 2 * 1024 * 1024
            or sha256_file(notes) != p.get("notes")):
        return None
    ref = "refs/tags/" + toks[3]
    sha = pass_git(cwd, "rev-parse", "--verify", "-q", ref + "^{commit}")
    common = pass_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if (pass_fingerprint(cwd) != p.get("fingerprint") or not common or os.path.realpath(common) != p.get("repo")
            or not sha or pass_git(cwd, "cat-file", "-t", ref) != "tag"
            or pass_git(cwd, "rev-parse", "--verify", "-q", sha + "^{tree}") != p.get("tree")
            or (pass_git(cwd, "rev-list", "--parents", "-n", "1", sha) or "").split() != [sha, p.get("parent")]):
        return None
    remote = p.get("remote")
    if (not remote or (pass_git(cwd, "remote") or "").split() != [remote]
            or pass_git(cwd, "config", "--get-regexp", r"^remote\..*\.gh-resolved$") is not None):
        return None  # gh's repo is not surely the pushed remote
    # last, once git's config is as clicked (review round 2): the remote's tag is this tag object. ls-remote matches
    # a pattern at the end of a name (refs/tags/a/refs/tags/v1 too): only the line naming exactly this ref counts
    env = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", "-C", cwd, "ls-remote", "--tags", remote, ref], capture_output=True, text=True,
                       timeout=GIT_TIMEOUT, env=env, stdin=subprocess.DEVNULL, start_new_session=True)  # no tty prompt
    lines = r.stdout.splitlines() if r.returncode == 0 else []
    found = [ln.split("\t")[0] for ln in lines if ln.split("\t")[-1] == ref]
    if found != [pass_git(cwd, "rev-parse", ref)]:
        return None
    try:
        os.remove(path)  # once (release): a pass that cannot be removed lets nothing through
    except OSError:
        return None
    return ("devproc: GitHub release approved by the owner's Push click at %s (a one-time pass, now used; the notes "
            "file is the clicked one, the privacy scan ran clean)." % p.get("at"))


def devproc_dir_up(cwd):
    """The nearest .claude/devproc folder (with config.json) at or above cwd, or in the main checkout of the
    linked worktree cwd is in, without running git; or None."""
    d = os.path.realpath(cwd)
    while True:
        dp = os.path.join(d, ".claude", "devproc")
        if os.path.isfile(os.path.join(dp, "config.json")):
            return dp
        if os.path.isfile(os.path.join(d, ".git")):  # a linked worktree: "gitdir: <main>/.git/worktrees/<name>"
            try:
                with open(os.path.join(d, ".git"), encoding="utf-8", errors="replace") as f:
                    m = re.match(r"gitdir:\s*(.+?)[/\\]\.git[/\\]worktrees[/\\]", f.read())
            except OSError:
                m = None
            if m:
                dp = os.path.join(os.path.realpath(os.path.join(d, m.group(1))), ".claude", "devproc")
                return dp if os.path.isfile(os.path.join(dp, "config.json")) else None
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


UNATTENDED_COMMIT = ("devproc (unattended mode): commit refused: %s. In unattended mode a commit records exactly "
                     "what a clean /devproc:verify checked: every check exit 0 in the task's latest "
                     "run/verify-*/checks.tsv, and the files as that run's tree.txt recorded them at its start "
                     "(`guard.py --tree-state .`). The order: first stage the task's changes with explicit paths, "
                     "then run verify (so tree.txt records the files as they will be committed, new files included), "
                     "fix what is red, then commit "
                     "(a new file staged after verify changes what tree.txt recorded, and the commit is refused).")
NOT_DEVPROC = ":(exclude).claude/devproc"  # devproc's own task state and evidence change after a verify by design
PARTIAL_COMMIT = {"-o", "--only", "-i", "--include", "--pathspec-from-file", "-p", "--patch", "--interactive"}


def tree_state(top):
    """A hash of what a commit could record: HEAD, every tracked file's difference from HEAD in the work tree, and
    the names of untracked files git does not ignore (the gate refuses a commit while any is left, so a name that
    verify saw and that is gone at commit time is what counts), devproc's own state (.claude/devproc/) left out.
    None if git fails."""
    head = git(top, "rev-parse", "-q", "--verify", "HEAD^{commit}")
    if head.returncode != 0:  # no commit yet: the empty tree, in the repo's own hash (SHA-1 or SHA-256)
        head = git(top, "hash-object", "-t", "tree", os.devnull)
    base = head.stdout.decode(errors="replace").strip()
    diff = git(top, "diff", base, "--binary", "--no-color", "--no-ext-diff", "--no-textconv",
               "--ignore-submodules=none", "--", ".", NOT_DEVPROC)
    new = git(top, "ls-files", "-z", "--others", "--exclude-standard", "--", ".", NOT_DEVPROC)
    if head.returncode != 0 or diff.returncode != 0 or new.returncode != 0:
        return None
    h = hashlib.sha256(base.encode() + b"\0" + diff.stdout + b"\0")
    for rel in sorted(p for p in new.stdout.split(b"\0") if p):
        h.update(b"untracked\0" + rel + b"\0")
    return "tree-state v1 " + h.hexdigest()


def unattended_commit_gate(repo, kind, rest):
    """In unattended mode (the current, open task has the owner's mandate), a deny reason unless the commit records
    exactly what the task's latest verify run checked and that run is clean (every check 0, or - when not
    configured, at least one 0); else None. Outside unattended mode: None. `git merge` and `git commit-tree`
    record commits no verify checked: denied in unattended mode."""
    r = git(repo, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    lines = r.stdout.decode(errors="replace").splitlines() if r.returncode == 0 else []
    if len(lines) != 2:
        return None
    for root in (lines[0], os.path.dirname(lines[1])):
        dp = os.path.join(root, ".claude", "devproc")
        if not os.path.isfile(os.path.join(dp, "config.json")):
            continue
        if not os.path.lexists(os.path.join(dp, "UNATTENDED")) or mandate_stale(dp):
            return None
        opts, pos = git_opts(kind, rest)
        names = {o for o, _ in opts}
        if (kind == "commit" and "--dry-run" in names) or (kind == "merge" and names & {"--abort", "--quit"}):
            return None
        if kind != "commit":
            return UNATTENDED_COMMIT % ("`git %s` records a commit no verify checked; use git commit" % kind)
        if pos or names & PARTIAL_COMMIT:
            return UNATTENDED_COMMIT % ("a commit of some paths or hunks only (paths, -o, -i, --pathspec-from-file, "
                                        "-p, --interactive) leaves out what verify checked; an abbreviated long "
                                        "option such as --mess makes its value look like a path: spell options in full")
        # git takes any unique prefix of a long option: --pathspec-from=, --patc, --interac, --onl, --incl
        cut = sorted(n for n in names if n.startswith("--") and len(n) > 2 and n not in PARTIAL_COMMIT
                     and any(p.startswith(n) for p in PARTIAL_COMMIT))
        if cut:
            return UNATTENDED_COMMIT % ("%s may be git's short form of a partial-commit option (-o, -i, "
                                        "--pathspec-from-file, -p, --interactive): spell long options in full" % cut[0])
        try:
            with open(os.path.join(dp, "CURRENT"), encoding="utf-8", errors="replace") as f:
                name = f.read().strip()
            run = os.path.join(dp, "tasks", name, "run")
            # the latest run is the one whose checks.tsv was written last, whatever its folder is called
            runs = [(os.path.getmtime(os.path.join(run, d, "checks.tsv")), d) for d in os.listdir(run)
                    if d.startswith("verify-") and os.path.isfile(os.path.join(run, d, "checks.tsv"))]
        except OSError:
            runs = []
        if not runs:
            return UNATTENDED_COMMIT % "no verify run with a checks.tsv in this task yet"
        latest = max(runs)[1]
        try:
            with open(os.path.join(run, latest, "checks.tsv"), encoding="utf-8", errors="replace") as f:
                rows = [ln.split("\t") for ln in f.read().splitlines() if ln.strip()]
        except OSError:
            rows = []
        codes = [(row[0], row[1].strip() if len(row) > 1 else "") for row in rows]
        red = [n for n, c in codes if c not in ("0", "-")]
        if red or not any(c == "0" for _, c in codes):
            return UNATTENDED_COMMIT % ("the latest verify (%s) is not clean: %s"
                                        % (latest, ", ".join(red) or "no check ran"))
        try:
            with open(os.path.join(run, latest, "tree.txt"), encoding="utf-8", errors="replace") as f:
                recorded = f.read().strip()
        except OSError:
            recorded = ""
        if not recorded:
            return UNATTENDED_COMMIT % ("the latest verify (%s) has no tree.txt" % latest)
        # first the reasons that name a path: an untracked file, or a path git does not compare with its file
        new = git(lines[0], "ls-files", "-z", "--others", "--exclude-standard", "--", ".", NOT_DEVPROC)
        untracked = [p for p in new.stdout.decode(errors="replace").split("\0") if p] if new.returncode == 0 else []
        if untracked:
            return UNATTENDED_COMMIT % ("%s is untracked: verify saw it, the commit would leave it out. Add it only "
                                        "if this task made it and it belongs to the change; never delete a file you "
                                        "did not make. Otherwise ask the owner what to do with it: this question asks "
                                        "in unattended mode too (it is not auto-taken), and never edit "
                                        ".git/info/exclude yourself" % untracked[0])
        flags = git(lines[0], "ls-files", "-v", "-z", "--", ".", NOT_DEVPROC)
        if flags.returncode != 0:
            return UNATTENDED_COMMIT % "git ls-files -v failed: the assume-unchanged and skip-worktree flags were not read"
        top = os.fsencode(lines[0])
        for entry in flags.stdout.split(b"\0"):  # bytes: a path that is not UTF-8 must still be found on disk
            tag, rel = entry[:1], entry[2:]
            # assume-unchanged (lower-case tag) or skip-worktree with the file present: the index, not the file
            # verify ran on, is what the commit records, and git diff does not show the difference. A skip-worktree
            # path with no file (a sparse checkout) is left as it is in HEAD and the index: nothing to compare
            if rel and (tag.islower() or (tag == b"S" and os.path.lexists(os.path.join(top, rel)))):
                return UNATTENDED_COMMIT % ("%s is marked assume-unchanged or skip-worktree: the commit could record "
                                            "content verify did not run on. Never clear the flag yourself (it often "
                                            "keeps the owner's local edits out of git); ask the owner, also in "
                                            "unattended mode" % rel.decode(errors="replace"))
        if tree_state(lines[0]) != recorded:
            return UNATTENDED_COMMIT % ("files changed after the latest verify (%s) started" % latest)
        if not names & {"-a", "--all"} and git(lines[0], "diff", "--quiet", "--no-ext-diff", "--no-textconv",
                                                 "--ignore-submodules=none", "--", ".", NOT_DEVPROC).returncode != 0:
            return UNATTENDED_COMMIT % ("changes not staged: the commit would leave out what verify checked "
                                        "(git add them, or git commit -a)")
        return None
    return None


def mandate_branch(repo):
    """The task branch a valid unattended mandate allows here, or None. Valid: the mandate names the task that
    CURRENT names, that task is open, its branch is the task folder's name without the date, it is not a
    default branch, and the checkout is on it."""
    r = git(repo, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    lines = r.stdout.decode(errors="replace").splitlines() if r.returncode == 0 else []
    if len(lines) != 2:
        return None
    for root in (lines[0], os.path.dirname(lines[1])):
        dp = os.path.join(root, ".claude", "devproc")
        if not os.path.isfile(os.path.join(dp, "config.json")):
            continue
        try:  # a stale mandate was already deleted by decide() (devproc_dir_up also finds a worktree's main)
            with open(os.path.join(dp, "UNATTENDED"), encoding="utf-8") as f:
                m = json.load(f)
            with open(os.path.join(dp, "CURRENT"), encoding="utf-8", errors="replace") as f:
                name = f.read().strip()
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                return None
            with open(os.path.join(dp, "tasks", name, "TASK.md"), encoding="utf-8", errors="replace") as f:
                st = TASK_STATUS.search(f.read())
        except (OSError, ValueError):
            return None
        branch = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name)
        if (not isinstance(m, dict) or m.get("task") != name or m.get("branch") != branch
                or branch in MANDATE_REFUSED_BRANCHES or (st is not None and st.group(1).lower() != "open")):
            return None
        # the mandate is for this repo and for origin's push URL as it was at switch-on
        if not m.get("repo") or m.get("repo") != os.path.realpath(lines[1]):
            return None
        u = git(repo, "remote", "get-url", "--push", "--all", "origin")
        if not m.get("pushurl") or u.returncode != 0 or u.stdout.decode(errors="replace").split() != [m.get("pushurl")]:
            return None
        h = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
        return branch if h.returncode == 0 and h.stdout.decode(errors="replace").strip() == branch else None
    return None


def switch_runs(cmd, cwd, depth=0):
    """Each place the command runs the switch or its script: a list of (segment, k) where segment[k] is the
    program word (for an interpreter, the script). Here-document bodies, quoted words and single-quoted text
    are not commands; a backquote or $( ) outside single quotes is. A command that cannot be parsed and
    names the switch counts as a run: [(None, None)]."""
    if depth > 4:
        return [(None, None)] if PROG_TEXT.search(cmd) else []
    if FED_TO_SHELL.search(cmd) and SWITCH_TEXT.search(cmd):
        return [(None, None)]
    stripped, _ = split_heredocs(cmd, cwd)
    out = []
    unq = re.sub(r"'[^']*'", "''", stripped)
    for inner in re.findall(r"`([^`]*)`", unq) + re.findall(r"\$\(([^()]*)\)", unq):
        out += switch_runs(inner, cwd, depth + 1)
    segs = segments(stripped)
    if segs is None:
        return out + ([(None, None)] if PROG_TEXT.search(stripped) else [])
    for seg in segs:
        if seg in ("(", ")"):
            continue
        k, interp = 0, False
        while k < len(seg):
            t, b = seg[k], base(seg[k])
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t) or t in KEYWORDS:
                k += 1
            elif b in SHELLS and shell_script(seg, k) is not None:
                out += switch_runs(shell_script(seg, k), cwd, depth + 1)
                break
            elif b in WRAPPERS or b in SHELLS or re.match(r"^python[0-9.]*$", b):
                interp = interp or b in SHELLS or b.startswith("python")
                k += 1
                while k < len(seg) and (seg[k].startswith("-") or re.match(r"^[0-9.]+[smhd]?$", seg[k])
                                        or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", seg[k])):
                    if re.fullmatch(r"-[A-Za-z]*munattended", seg[k]):  # python -munattended (the module form)
                        out.append((seg, k))
                    k += 1
            elif interp and b == "unattended":  # python -m unattended: the script as a module
                out.append((seg, k))
                break
            else:
                # a script a shell or interpreter runs may be named through $( ) or a variable (`devproc` only
                # as a whole name: paths such as .claude/devproc/... are not the command)
                if b in MANDATE_PROGS or (interp and (any(p in t for p in ("devproc-unattended", "unattended.py"))
                                                      or PROG_TEXT.fullmatch(b))):
                    out.append((seg, k))
                break
    return out


def switch_sub(seg, k):
    """The subcommand after the program word (options skipped), or None."""
    return next((a for a in seg[k + 1:] if not a.startswith("-")), None)


def release_title_at(cwd, ghrepo, version):
    """The release title `devproc ship --release` gives (unattended.py release_title): the plugin's name at HEAD,
    else the GitHub repo's name; the ask shows it and the privacy scan reads it."""
    name = (ghrepo or "").rsplit("/", 1)[-1] or "release"
    for p in ("plugin/.claude-plugin/plugin.json", ".claude-plugin/plugin.json"):
        r = git(cwd, "show", "HEAD:" + p)
        if r.returncode == 0:
            try:
                n = json.loads(r.stdout.decode(errors="replace")).get("name")
            except (ValueError, AttributeError):
                n = None
            name = n if isinstance(n, str) and re.match(r"^[A-Za-z0-9._-]+$", n) else name
            break
    return "%s %s" % (name, version)


PLAIN_NAME_RX = re.compile(r"[A-Za-z0-9._/-]{1,60}")


def plain_name(s):
    """A branch, base or version for the ask's first line: as is when it is a plain name, else quoted and cut short,
    so text the agent chose cannot read as the guard's own words (item 73)."""
    if PLAIN_NAME_RX.fullmatch(s):
        return s
    one = " ".join(s.split())
    return json.dumps(one[:60] + ("..." if len(one) > 60 else ""))


def ask_headline(gist):
    """The first line of an ask for devproc ship, push or pr (item 73): the gist in the form of the agent's
    EXPECTED APPROVAL line, since a phone shows the ask's text but not the chat line before it."""
    return "EXPECTED APPROVAL: %s.\n" % gist


def mandate_cmd(cmd, cwd):
    """The decision for `devproc push|pr|ship` (or its old name devproc-unattended): one ask that says what goes where (D-10: the push and
    the pull request always need the owner's go, also in unattended mode), a deny on a leak or a privacy hit, or
    None for a --dry-run, which only prints the command. "skip" when the command does not run them."""
    runs = [(seg, k) for seg, k in switch_runs(cmd, cwd)
            if seg is not None and switch_sub(seg, k) in ("push", "pr", "ship")]
    if not runs:
        return "skip"
    head = "devproc (P17, unattended mode): "
    segs = segments(split_heredocs(cmd, cwd)[0]) or []
    seg, k = runs[0]
    word = seg[0] if seg else ""
    own = set(OWN_SWITCHES.values())
    if (len(runs) != 1 or len(segs) != 1 or k != 0
            or not (word in OWN_SWITCHES or ("/" in word and os.path.realpath(os.path.join(cwd, word)) in own))):
        return ("ask", head + "run `devproc ship ...` (or `push`, or `pr ...`) alone, as a plain "
                "command (no prefix, wrapper, other path or other command). It needs the owner's explicit go.")
    # Claude Code puts plugin bin/ folders after the session's PATH, which is the PATH this hook sees: a
    # devproc found there would run instead of this plugin's
    found = shutil.which(word) if word in OWN_SWITCHES else None
    if found and os.path.realpath(found) != OWN_SWITCHES[word]:
        return ("ask", head + "another %s comes first on PATH (%s). It needs the owner's explicit "
                "go." % (word, found))
    branch = mandate_branch(cwd)
    if not branch:
        return ("ask", head + "no valid unattended mandate here (the owner switches it on; the task must be open "
                "and the checkout on its branch). It needs the owner's explicit go.")
    try:
        with open(os.path.join(devproc_dir_up(cwd) or "", "UNATTENDED"), encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError):
        m = {}
    dry = "--dry-run" in seg[2:]
    sub, args = switch_sub(seg, k), [a for a in seg[2:] if a != "--dry-run"]
    if sub == "push" and args:
        return ("ask", head + "`devproc push` takes no arguments. It needs the owner's explicit go.")
    if sub in ("push", "ship"):
        hits, note = leak_scan(cwd, "unpushed", "origin", ["origin", branch])
        if hits is None:
            return ("ask", head + "leak scan could NOT run (%s). It needs the owner's explicit go." % note)
        if hits:
            return ("deny", "devproc (P8): push blocked. leak scan found %d hit(s) (%s):\n%s\nRemove them from "
                    "the commits (made-up values for private data). %s" % (len(hits), note, fmt_hits(hits),
                                                                         ALLOW_HINT))
    push_text = ("push the branch %s to %s (origin's push URL when unattended mode was switched on). Leak scan "
                 "clean (%s)" % (branch, m.get("pushurl") or "origin", note)) if sub in ("push", "ship") else ""
    if sub == "push":
        if dry:
            return None
        return ("ask", ask_headline("devproc push: push %s to origin" % plain_name(branch)) + head + push_text
                + ". The push needs the owner's explicit go, also in unattended mode.")
    take = {"--title", "--body-file", "--base"}
    words, k2, title = ["gh", "pr", "create", "--head", branch], 0, ""
    merge, version, notes, base = False, None, None, "main"
    while k2 < len(args):
        a = args[k2]
        if a in take and k2 + 1 < len(args):
            words += [a, args[k2 + 1]]
            title = args[k2 + 1] if a == "--title" else title
            base = args[k2 + 1] if a == "--base" else base
            k2 += 2
        elif a == "--draft":
            k2 += 1
        elif sub == "ship" and a == "--merge":  # items 39 + 41: the end of the task in the same one ask
            merge = True
            k2 += 1
        elif sub == "ship" and a in ("--release", "--notes") and k2 + 1 < len(args):
            version, notes = (args[k2 + 1], notes) if a == "--release" else (version, args[k2 + 1])
            k2 += 2
        elif sub == "ship":  # the one ask must name all ship does: a form it cannot read is refused, not asked
            return ("deny", head + "`devproc ship` takes --title T, --body-file F, --base B, --draft, --merge and "
                    "--release V --notes N only, each option and its value as two words (not %s)."
                    % json.dumps(a[:60]))
        else:
            return ("ask", head + "`devproc %s` takes --title, --body-file, --base and --draft only. "
                    "It needs the owner's explicit go." % sub)
    # item 73 (review 1): the pull request goes to --base, or with --merge to the base the merge fast-forwards
    # (unattended.py adds it); else gh opens it to the repo's default branch, which the guard does not know
    pr_to = ("to %s" % plain_name(base)) if merge or "--base" in words[5::2] else "to the repo's default branch"
    if (version or notes) and not (version and notes and merge):
        return ("deny", head + "`devproc ship --release V` needs --notes N and --merge too.")
    if merge and "--draft" in args:
        return ("deny", head + "`devproc ship --merge` merges now: a draft pull request is not ready to merge.")
    rel_title = ""
    if version:
        rel_title = release_title_at(cwd, m.get("ghrepo"), version)
    pdeny, _ = outward(" ".join(shlex.quote(w) for w in words), cwd)
    if not pdeny and notes:
        pdeny, _ = outward(" ".join(shlex.quote(w) for w in ["gh", "release", "create", "v" + (version or ""),
                                                             "--title", rel_title, "--notes-file", notes]), cwd)
    if pdeny:
        return ("deny", "\n".join(pdeny))
    if dry:
        return None
    # the agent writes the title: quoted, one line and cut short, so it cannot read as the guard's own words
    shown = " ".join(title.split())
    shown = json.dumps(shown[:100] + ("..." if len(shown) > 100 else ""))
    pr_text = ("open the pull request of %s on %s (title, as the agent wrote it: %s). Privacy scan of its text: "
               "clean" % (branch, m.get("ghrepo") or "origin's repo", shown))
    if sub == "ship":
        end = ""
        # item 73: the gist first, in the EXPECTED APPROVAL form, since a phone shows this text but not the chat
        gist = "devproc ship: push %s, open its PR %s" % (plain_name(branch), pr_to)
        if merge:
            r = git(cwd, "rev-parse", "--verify", "-q", "HEAD")
            sha = r.stdout.decode(errors="replace").strip()[:12] if r.returncode == 0 else "HEAD"
            shown_base = json.dumps(base)  # whole: devproc refuses any name but [A-Za-z0-9._/-]
            end += ("; then MERGE: fast-forward %s on origin to %s (a plain push, no force: the remote takes it only "
                    "as a fast-forward)" % (shown_base, sha))
            gist += ", merge %s to %s" % (plain_name(base), sha)
        if version:
            shown_v = json.dumps(" ".join(version.split())[:40])
            shown_n = json.dumps(" ".join(notes.split())[:120])
            gist += ", release v%s" % plain_name(version)
            end += ("; then RELEASE: tag v%s at that commit, push the tag, and create the GitHub release titled %s "
                    "with the notes file %s (privacy scan of the title and notes: clean)"
                    % (shown_v.strip('"'), json.dumps(rel_title[:120]), shown_n))
        return ("ask", ask_headline(gist) + head + push_text + "; then " + pr_text + end + ". All of it needs the "
                "owner's explicit go, once, also in unattended mode.")
    return ("ask", ask_headline("devproc pr: open the PR of %s %s" % (plain_name(branch), pr_to))
            + head + pr_text + ". The pull request needs the owner's explicit go, also in unattended mode.")


# review round 1 of item 35 (S-1): spellings that name a protected file without writing its name plainly
SWITCH_NAME_RX = re.compile(r"(?:^|/)(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|POSTPASS|RELEASEPASS|CLOSED)[^/\s]*$")
SWITCH_CODE_RX = re.compile(r"devproc/(?:UNATTENDED|AUTONOMOUS|PAUSED|PUSHPASS|POSTPASS|RELEASEPASS|CLOSED)")
CURRENT_NAME_RX = re.compile(r"(?:^|/)CURRENT[)`]*$")
CURRENT_CODE_RX = re.compile(r"devproc/CURRENT")
# commands that print a path they are given: inside a substitution their output becomes another command's argument
SUBST_PRINTERS = {"echo", "printf", "ls", "find", "realpath", "readlink", "basename", "dirname", "xargs"}
DYNAMIC_PART = re.compile(r"[$*?\[\]{}`]")  # a variable, substitution, glob or brace the shell expands
# a cd into the devproc folder itself (not a task folder below it)
WORKS_IN_DEVPROC = re.compile(r"(?:^|[;&|(\s])(?:cd|pushd)\s+[^\s;&|]*devproc/?(?=$|[\s;&|)])")
# any redirect with `>` writes (`>`, `>>`, `>|`, `&>`, `>&`, `<>`); only a bare `<` or `<<<` reads (review round 3)
WRITE_REDIRECT = re.compile(r">")
SHELL_KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"}


def mentions(cmd, *words):
    """True when the command, with quotes and backslashes taken out (dev""proc, CUR''RENT), contains a word."""
    plain = cmd.replace("'", "").replace('"', "").replace("\\", "")
    return any(w in plain for w in words)


def in_devproc_folder(cwd):
    return os.path.realpath(cwd).endswith(os.sep + os.path.join(".claude", "devproc"))


def first_word(seg):
    """The command a segment runs: assignments and shell keywords (do, then, ...) left out."""
    words = [t for t in seg if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t) and t not in SHELL_KEYWORDS]
    return words
EMBEDDED_SUBST = re.compile(r"(?:\$\(|`)\s*([^\s`)]+)")


def protected_hits(cmd, cwd, name_rx, code_rx):
    """For a Bash command: a list of (segment, indexes of the tokens that may name a protected file, a reason the
    segment cannot be read as a plain read or None); None when the quoting cannot be parsed. A token may name one
    when its last part matches name_rx, or when that part holds a variable, glob or brace and the token is inside
    .claude/devproc/ (or the command works in that folder). A segment inside $( ) or with backticks whose command
    prints a path (echo, printf, ls ...) hands that path to another command: it is never a plain read."""
    segs = segments(split_heredocs(cmd, cwd)[0])
    if segs is None:
        return None
    in_dp = in_devproc_folder(cwd) or bool(WORKS_IN_DEVPROC.search(cmd))
    out, stack, prev = [], [], None
    for seg in segs:
        if seg == "(":
            stack.append(bool(prev) and prev[-1].endswith(("$", "<", ">")))
            continue
        if seg == ")":
            if stack:
                stack.pop()
            continue
        prev = seg
        named = []
        for i, t in enumerate(seg):
            if i > 0 and seg[i - 1] in INTERPRETER_CODE_FLAGS and code_rx.search(t):
                named.append(i)  # code after -c/-e that names the file (python3 -c "open('…/CURRENT','w')")
                continue
            embedded = "$(" in t or "`" in t
            if re.search(r"\s", t) and not embedded:
                continue  # a message or other text, not a path
            folder, _, last = t.rstrip("/").rpartition("/")
            # a variable, glob or brace in a name right inside .claude/devproc/ (or in the folder the command works
            # in), not deeper (tasks/*/TASK.md is not a switch file)
            # `.claude/devproc/$` is the start of `$(…)PASS` inside the name; a bare `$` starts a substitution
            if name_rx.search(t) or (DYNAMIC_PART.search(last) and t != "$"
                                     and (folder.endswith(".claude/devproc") or (not folder and in_dp))):
                named.append(i)
        if not named:
            continue
        words = first_word(seg)
        first = base(words[0]) if words else ""
        why = None
        if any(stack) and first in SUBST_PRINTERS:
            why = "its path is printed inside $( ) for another command"
        for t in seg:
            m = EMBEDDED_SUBST.search(t)
            if m and base(m.group(1)) in SUBST_PRINTERS:
                why = "its path is printed inside a command substitution for another command"
        out.append((seg, named, why))
    return out


def mandate_write(tool, tin, cwd):
    """A deny reason when the agent would write, move or remove the mandate, or run the switch; else None."""
    if tool in MANDATE_WRITE_TOOLS:
        p = tin.get("file_path") or tin.get("notebook_path") or ""
        full = os.path.realpath(os.path.join(cwd, os.path.expanduser(p)))
        if os.path.basename(full).startswith(PROTECTED_FILES) and full.split(os.sep)[-3:-1] == [".claude", "devproc"]:
            return MANDATE_DENY
        return None
    if tool == "Bash":
        cmd = tin.get("command") or ""
        for seg, k in switch_runs(cmd, cwd):
            if seg is None or switch_sub(seg, k) not in MANDATE_AGENT_SUBS:
                return MANDATE_DENY
        # quotes can split a word (dev""proc) and a glob can stand for the folder (.claude/*/PUSHPASS)
        near = (mentions(cmd, "devproc", "UNATTENDED", "AUTONOMOUS", "PAUSED", "PUSHPASS", "POSTPASS", "RELEASEPASS",
                         CLOSED_FILE)
                or (os.sep + os.path.join(".claude", "devproc")) in os.path.realpath(cwd))
        if near:
            hits = protected_hits(cmd, cwd, SWITCH_NAME_RX, SWITCH_CODE_RX)
            if hits is None:
                return MANDATE_DENY
            for seg, named, why in hits:
                words = first_word(seg)
                first = base(words[0]) if words else ""
                sub = next((t for t in words[1:] if not t.startswith("-")), "") if first in ("git", "git.exe") else ""
                redirect = any(i > 0 and WRITE_REDIRECT.search(seg[i - 1]) for i in named)
                if redirect or why or not (first in MANDATE_READERS or sub in MANDATE_GIT_READS):
                    return MANDATE_DENY
    return None


# item 35 (D-01): a new task starts only after the old one is closed. The agent may run /devproc:start itself, so
# CURRENT is not written, moved or removed while the task it names is not closed (open, parked, or no Status line)
CURRENT_DENY = ("devproc (one task at a time): .claude/devproc/CURRENT names the task %s, which is %s. A new task "
                "starts, and a parked one resumes, only after that task is closed (/devproc:close): CURRENT is not "
                "written, moved or removed until then. Reading it is fine.")
INTERPRETER_CODE_FLAGS = ("-c", "-e", "-E", "--eval", "--command")


def current_held(dp):
    """(task, status) when dp's CURRENT names a task whose Status is not closed (a TASK.md without a Status line
    counts as open); ("?", "unreadable") when CURRENT exists but cannot be read; else None (no CURRENT, an empty
    or odd one, a task folder without TASK.md, a closed task)."""
    if not dp:
        return None
    path = os.path.join(dp, "CURRENT")
    if not os.path.lexists(path):
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            name = f.read().strip()
    except OSError:
        return ("?", "unreadable")
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    try:
        with open(os.path.join(dp, "tasks", name, "TASK.md"), encoding="utf-8", errors="replace") as f:
            st = TASK_STATUS.search(f.read())
    except OSError:
        return None
    status = st.group(1).lower() if st else "open"
    # item 36 (D-01): once the owner's close click has written the CLOSED record, only the record closes a task (an
    # edit of the Status line frees nothing); a project with no record yet reads the Status line, so a task closed
    # by an older devproc does not hold CURRENT
    record = os.path.join(dp, CLOSED_FILE)
    if os.path.lexists(record):
        try:
            closed = closed_tasks(record)
        except (OSError, ValueError):
            return (name, "not readable as closed (the CLOSED record cannot be read)")
        if name in closed and status == "closed":  # review round 2: a reopened task holds CURRENT again
            return None
        return (name, status if status != "closed" else "closed only by its Status line, not by the owner's click")
    return None if status == "closed" else (name, status)


def closed_tasks(path):
    """The task names in the CLOSED record (a JSON object: task name -> {at, head}). OSError, ValueError when it is
    a link, not a regular file or not such an object."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        f = os.fdopen(fd, encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return set(data)


def is_current_path(path):
    return os.path.basename(path) == "CURRENT" and path.split(os.sep)[-3:-1] == [".claude", "devproc"]


def current_write(tool, tin, cwd):
    """A deny reason when the agent would write, move or remove .claude/devproc/CURRENT while the task it names is
    not closed; else None. Reads (cat, grep, git log ...) pass."""
    if tool in MANDATE_WRITE_TOOLS:
        p = tin.get("file_path") or tin.get("notebook_path") or ""
        joined = os.path.abspath(os.path.join(cwd, os.path.expanduser(p)))
        for full in (joined, os.path.realpath(joined)):
            if is_current_path(full):
                held = current_held(os.path.dirname(full))
                return CURRENT_DENY % held if held else None
        return None
    if tool != "Bash":
        return None
    cmd = tin.get("command") or ""
    # quotes can split the name (CUR''RENT) or the folder (dev""proc), a glob can stand for the folder
    if not mentions(cmd, "devproc", "CURRENT") and (os.sep + os.path.join(".claude", "devproc")) not in os.path.realpath(cwd):
        return None
    up = devproc_dir_up(cwd)
    if FED_TO_SHELL.search(cmd) and "CURRENT" in cmd:  # code fed to a shell or interpreter (a heredoc too)
        held = current_held(up)
        if held:
            return CURRENT_DENY % held
    hits = protected_hits(cmd, cwd, CURRENT_NAME_RX, CURRENT_CODE_RX)
    if hits is None:  # quoting devproc cannot read: refused while a task holds CURRENT
        held = current_held(up)
        return CURRENT_DENY % held if held else None
    for seg, named, why in hits:
        held = None
        for i in named:
            d = os.path.dirname(os.path.abspath(os.path.join(cwd, os.path.expanduser(seg[i]))))
            # a folder that is not a real devproc folder ($PWD/..., a glob): the one the command runs under
            mine = d.split(os.sep)[-2:] == [".claude", "devproc"] and os.path.lexists(os.path.join(d, "CURRENT"))
            held = held or current_held(d if mine else up)
        if not held:
            continue
        words = first_word(seg)
        first = base(words[0]) if words else ""
        sub = next((t for t in words[1:] if not t.startswith("-")), "") if first in ("git", "git.exe") else ""
        redirect = any(i > 0 and WRITE_REDIRECT.search(seg[i - 1]) for i in named)
        # code after -c/-e is refused because no interpreter is a reader; `grep -e devproc/CURRENT` only reads
        if redirect or why or not (current_reader(words) or sub in MANDATE_GIT_READS):
            return CURRENT_DENY % held
    return None


# item 36: a plain read of CURRENT that was refused, `T=$(< CURRENT)`, passes. No interpreter is a reader: awk and
# sed readers were built and dropped (S-1, D-02: gawk's @include "inplace"; S-2, D-05: sed -n "$p" with a w script)
def current_reader(words):
    """True when a segment that names CURRENT only reads it."""
    if words and base(words[0]) in MANDATE_READERS:
        return True
    return words[:1] == ["(<"] and len(words) == 2  # bash's `$(< FILE)`, as an assignment's value too


def outward(cmd, cwd):
    """(deny reasons, ask reasons) for git commit/tag/merge/notes and gh calls in a Bash command."""
    deny, ask = [], []
    if not OUTWARD_RX.search(cmd):
        return deny, ask
    stripped, bodies = split_heredocs(cmd, cwd)
    for kind, d, rest, how, idn, stdin in find_calls(stripped, cwd):
        if how == "remote":
            continue
        if how == "unsure":
            ask.append("devproc (P8b privacy): a commit, tag or gh call devproc cannot read "
                       "(quoting, GIT_DIR or --git-dir, or a git alias the command sets or reads itself with -c, "
                       "--config-env or GIT_CONFIG*): privacy scan NOT run; check its text by hand.")
            continue
        stdin = stdin + bodies
        if kind == "gh":
            r = gh_call_hits(d, rest, stdin)
            if r is None:
                continue
            hits, note, what, publishes = r
        else:
            if kind in ("commit", "merge", "commit-tree"):  # before the listing check: a merge without -m commits too
                gate = unattended_commit_gate(d, kind, rest)
                if gate and gate not in deny:
                    deny.append(gate)
            short = abbreviated_option(kind, [o for o, _ in git_opts(kind, rest)[0]])
            if short:  # item 28: before the scan, which reads options by their full names
                deny.append(abbreviated_deny("git %s" % kind, short))
                continue
            r = git_call_hits(kind, d, rest, stdin, idn)
            if r is None:
                continue
            (hits, note, what), publishes = r, False
            if kind == "commit" and NO_TASK_ASK not in ask and no_open_task(d):
                ask.append(NO_TASK_ASK)
        if publishes == "nohead":
            deny.append("devproc (P17): `gh pr create` without --head may push the current branch itself, "
                        "outside the git push gate and its scan. Push the branch first (git push -u origin "
                        "<branch>, on the owner's go), then run gh pr create --head <branch>.")
        if hits is None:
            ask.append("devproc (P8b privacy): privacy scan of `%s` could NOT run (%s); check it by hand."
                       % (what, note))
        elif hits:
            deny.append(privacy_deny("`%s`" % what, hits, note))
        elif publishes == "push":
            ask.append("devproc (P17): `%s` changes a branch on GitHub, the same as a push: it needs the "
                       "owner's explicit go, every time. Privacy scan of its text: clean (%s)." % (what, note))
        elif publishes == "publish":
            ask.append("devproc (P17): `%s` publishes or changes something on GitHub without a push: it needs the "
                       "owner's explicit go. Privacy scan of its text: clean (%s)." % (what, note))
    return deny, ask


def mcp_forge(tool, tin, cwd):
    """A GitHub/GitLab MCP tool that writes: scan every string it sends. None when not one."""
    parts = tool.split("__")
    if len(parts) < 3 or not MCP_FORGE.search(parts[1]) or MCP_READ.search(parts[-1]):
        return None
    hits, note = text_scan("\n".join(json_strings(tin)), "<%s input>" % parts[-1], cwd)
    if hits is None:
        return ("ask", "devproc (P8b privacy): privacy scan of `%s` could NOT run (%s); check it by hand."
                % (tool, note))
    if hits:
        return ("deny", privacy_deny("`%s`" % tool, hits, note))
    if MCP_PUSH_WORDS & set(re.split(r"[_-]", parts[-1].lower())):
        return ("ask", "devproc (P17): `%s` changes a branch or its files on the forge, the same as a push: "
                       "it needs the owner's explicit go, every time. Privacy scan of its text: clean." % tool)
    return ("ask", "devproc (P17): `%s` publishes or changes something on the forge: it needs the owner's "
                   "explicit go. Privacy scan of its text: clean." % tool)


# ---------------------------------------------------------------- other PermissionRequest hooks (item 25, D-01)
# In an interactive session a PermissionRequest hook's "allow" also answers the guard's own asks (push, gh writes,
# DB writes): found live in item 25. devproc registers none (D-16); it warns about any that is registered.
def foreign_permission_hooks(target):
    """PermissionRequest hooks in the settings files Claude Code reads for target and in
    the plugins those settings enable: a list of 'where: matcher' lines. Raises OSError/ValueError when a file
    that exists cannot be read; any other error (a file of an unexpected shape) also means the check did not run:
    callers catch every exception and never read it as "found"."""
    home = os.path.expanduser("~")
    files = [os.path.join(home, ".claude", "settings.json"), os.path.join(home, ".claude", "settings.local.json"),
             os.path.join(target, ".claude", "settings.json"), os.path.join(target, ".claude", "settings.local.json"),
             "/etc/claude-code/managed-settings.json",
             "/Library/Application Support/ClaudeCode/managed-settings.json"]
    found, enabled = [], set()

    def load(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def scan(hooks, where):
        for entry in (hooks or {}).get("PermissionRequest") or []:
            found.append("%s: matcher %s" % (where, entry.get("matcher", "*") if isinstance(entry, dict) else "?"))

    for f in files:
        if os.path.lexists(f):  # a broken link counts as unreadable, not as absent
            s = load(f)
            scan(s.get("hooks"), f)
            enabled |= {k for k, v in (s.get("enabledPlugins") or {}).items() if v}
    inst = os.path.join(home, ".claude", "plugins", "installed_plugins.json")
    if enabled and os.path.lexists(inst):
        plugins = load(inst).get("plugins") or {}
        for pid in sorted(enabled):
            for rec in plugins.get(pid) or []:
                if rec.get("projectPath") and os.path.realpath(rec["projectPath"]) != os.path.realpath(target):
                    continue
                path, where = rec.get("installPath") or "", "plugin %s" % pid
                hook_files = [os.path.join(path, "hooks", "hooks.json")]
                pj = os.path.join(path, ".claude-plugin", "plugin.json")
                if os.path.lexists(pj):
                    h = load(pj).get("hooks")
                    if isinstance(h, dict):  # hooks written inline in plugin.json
                        scan(h.get("hooks", h), where)
                    elif h is not None:  # a path, or a list of paths, to hook files, relative to the plugin
                        hook_files += [os.path.join(path, p) for p in ([h] if isinstance(h, str) else h)]
                for hf in hook_files:
                    if os.path.lexists(hf):
                        scan(load(hf).get("hooks"), where)
    return found


FOREIGN_NOTE = ("devproc: another PermissionRequest hook is registered (%s). In an interactive session such a hook "
                "can answer allow for calls devproc's guard asks the owner about (push, gh writes, DB writes). Tell "
                "the owner now, once.")
FOREIGN_FAILED = ("devproc: the check for PermissionRequest hooks could NOT run (%s). Such a hook can answer allow "
                  "for calls devproc's guard asks the owner about. Tell the owner now, once.")


SESSION_VERSION = "session-version"  # in .claude/devproc/: the devproc version the last session start here saw
VERSION_NOTE = ("devproc is now %s (%s): before devproc work, read the skill /devproc:usage (how to use each "
                "command) and re-read the rules in .claude/rules/devproc/; both can change between versions. Tell "
                "the owner in one line.")


def version_note(dp):
    """Once per devproc version per folder (item 32): the note to read the usage guide and the rules again, or None.
    Records the version after saying it; a failure to read or record it is said, never fatal."""
    p = os.path.join(dp, SESSION_VERSION)
    try:  # a regular file only: a link is not followed (its target's text stays out), a FIFO cannot hang the start
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(0, "not a regular file")
            with os.fdopen(fd, encoding="utf-8", errors="replace") as f:
                fd = None
                old = re.sub(r"[^0-9A-Za-z.+-]", "", f.read(200))[:40] or "unknown (an empty or unreadable record)"
        finally:
            if fd is not None:
                os.close(fd)
    except FileNotFoundError:
        old = None
    except OSError as e:
        old = "unknown: %s could not be read, %s" % (SESSION_VERSION, e.strerror or "a link or not a regular file")
    if old == VERSION:
        return None
    note = VERSION_NOTE % (VERSION, "was %s" % old if old else "first session here since install")
    import tempfile  # here, not at the top: only a session start needs it, every tool call loads this file
    try:  # a new file renamed over the path: a link there is replaced, never followed. The temp name ends like
        # the installer's own temp files, so an uninstall after a killed start removes it as a temp file
        fd, tmp = tempfile.mkstemp(prefix=".session-version.", suffix=".devproc-tmp", dir=dp)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(VERSION + "\n")
            os.replace(tmp, p)
        except BaseException:
            os.unlink(tmp)
            raise
    except OSError as e:
        note += " (could not record that this was said: %s; the note comes again at the next start)" % e.strerror
    return note


def session_start_main():
    notes, dp = [], None
    try:
        event = json.loads(sys.stdin.read() or "{}")
        cwd = (event.get("cwd") if isinstance(event, dict) else None) or os.getcwd()
        dp = devproc_dir_up(cwd)
        if not dp:
            return 0
        found = foreign_permission_hooks(os.path.dirname(os.path.dirname(dp)))
        if found:
            notes.append(FOREIGN_NOTE % "; ".join(found))
    except Exception as e:
        notes.append(FOREIGN_FAILED % str(e)[:200])
    if dp:
        try:
            n = version_note(dp)
            if n:
                notes.append(n)
        except Exception as e:
            notes.append("devproc: the version check at session start could not run (%s)." % str(e)[:200])
    if notes:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": "\n".join(notes)}}))
    return 0


# ---------------------------------------------------------------- hook

def emit(decision, reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason}}))


def decide(event):
    """Return (decision, reason) or None."""
    tool = event.get("tool_name") or ""
    tin = event.get("tool_input") or {}
    cwd = event.get("cwd") or os.getcwd()

    guarded = mandate_write(tool, tin, cwd) or current_write(tool, tin, cwd)
    if guarded:
        return ("deny", guarded)
    try:  # every call: a mandate whose task is no longer the current, open one is deleted
        dp = devproc_dir_up(cwd)
        if dp:
            burn_stale_mandate(dp)
    except Exception:
        pass
    if tool == "Bash":
        mc = mandate_cmd(tin.get("command") or "", cwd)
        if mc != "skip":
            return mc
    if tool.startswith("mcp__"):
        forge = mcp_forge(tool, tin, cwd)
        if forge:
            return forge
        parts = tool.split("__")
        if not any(MCP_DB_NAME.search(p) for p in parts[1:]):
            return None
        blob = json.dumps(tin)
        hit = SQL_WRITE.search(blob) or MONGO_WRITE.search(blob)
        if hit:
            return ("ask", "devproc (P18): `%s` input contains `%s`. Shared databases are "
                    "read-only by default; a write needs a written, scoped approval."
                    % (tool, hit.group(0).strip().split("(")[0].upper()))
        return None

    if tool != "Bash":
        return None
    cmd = tin.get("command") or ""
    if not QUICK.search(cmd):
        return None

    deny, ask = [], []
    pushes = find_pushes(cmd, cwd)
    for repo, remote, how, pargs in pushes:
        if how == "remote":
            ask.append("push runs on another machine or container: leak scan NOT run")
            continue
        if how == "unsure":
            ask.append("push spelling devproc cannot pin to a repo (GIT_DIR, --git-dir, or quoted text): "
                       "leak scan NOT run")
            continue
        if how == "alias":
            ask.append("push through a git alias devproc cannot read (a shell alias `!...`, git options before "
                       "push, or an alias the command may set or read itself: -c, --config-env, GIT_CONFIG*, "
                       "GIT_DIR, --git-dir): it may push; leak scan NOT run")
            continue
        short = abbreviated_option("push", push_option_names(pargs))
        if short:  # item 28: the scan reads --tags, --all, --mirror, --follow-tags and the remote by full names
            deny.append(abbreviated_deny("git push", short))
            continue
        hits, note = leak_scan(repo, "unpushed", remote, pargs)
        if hits is None:
            ask.append("leak scan could NOT run (%s)" % note)
        elif hits:
            deny.append("leak scan found %d hit(s) (%s):\n%s\n"
                        "Remove them from the commits (made-up values for private data). %s%s"
                        % (len(hits), note, fmt_hits(hits), ALLOW_HINT,
                           (" " + IDENTITY_HINT) if any(p in ("<author>", "<committer>") for _, p, _, _ in hits)
                           else ""))
        else:
            ask.append("leak scan clean: %s" % note)

    db = find_db(cmd, cwd)
    try:
        pdeny, pask = outward(cmd, cwd)
    except Exception as e:  # keep a push deny found above; never block on a guard bug
        pdeny, pask = [], ["devproc guard error in the privacy scan (%s: %s); check the text by hand."
                           % (type(e).__name__, e)]

    if deny or pdeny:
        return ("deny", "\n".join((["devproc (P8): push blocked.\n" + "\n".join(deny)] if deny else []) + pdeny))
    # the owner's Push click (item 25): only a plain push (push_pass_allow matches the whole command) whose leak
    # scan ran clean
    if len(pushes) == 1 and len(ask) == 1 and ask[0].startswith("leak scan clean"):
        try:
            allowed = push_pass_allow(cmd, cwd)
        except Exception:  # a pass that cannot be read lets nothing through
            allowed = None
        if allowed:
            return ("allow", allowed)
    parts = []
    if ask:
        parts.append("devproc (P17): git push needs the owner's explicit go, every time. "
                     + "; ".join(ask) + ".")
    if db:
        parts.append("devproc (P18): looks like a DB write or migration: " + "; ".join(sorted(set(db)))
                     + ". Shared databases are read-only by default; a write needs a written, "
                     "scoped approval with a pre-image and a verify step.")
    parts += pask
    # the owner's commit+push click that named the tag and the notes (item 49, D-01): exactly the clicked GitHub
    # release, alone, its privacy scan clean, nothing else asking
    if (not pushes and not ask and not db and len(pask) == 1
            and pask[0].startswith("devproc (P17): `gh release create` publishes")
            and "Privacy scan of its text: clean" in pask[0]):
        try:
            allowed = release_pass_allow(cmd, cwd)
        except Exception:  # a pass or file that cannot be read lets nothing through
            allowed = None
        if allowed:
            return ("allow", allowed)
    if TRACKER_POST.search(cmd) and not parts:  # the owner's Post click (item 35): exactly the clicked post, alone
        try:
            allowed = post_pass_allow(cmd, cwd)
        except Exception:  # a pass or file that cannot be read lets nothing through
            allowed = None
        if allowed:
            return ("allow", allowed)
    if TRACKER_POST.search(cmd):
        parts.append("devproc: tracker.py post publishes to the tracker: it needs the owner's go, every time "
                     "(tracker.py scans the text first and refuses on a hit).")
    if parts:
        return ("ask", "\n".join(parts))
    return None


def hook_main():
    raw = sys.stdin.read()
    try:
        event = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(event, dict):
        return 0
    try:
        d = decide(event)
    except Exception as e:  # never block ordinary work on a guard bug
        cmd = json.dumps(event.get("tool_input") or {})
        if QUICK.search(cmd):
            emit("ask", "devproc guard error (%s: %s); asking to be safe." % (type(e).__name__, e))
        return 0
    if d:
        emit(*d)
    return 0


def cli_scan(mode, repo):
    hits, note = leak_scan(os.path.abspath(repo), mode)
    if hits is None:
        print("devproc leak scan: could NOT run: %s" % note)
        return 2
    if hits:
        print("devproc leak scan: %d hit(s), %s\n%s" % (len(hits), note, fmt_hits(hits)))
        return 1
    print("devproc leak scan: clean, %s" % note)
    return 0


def cli_text(path):
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            with open(path, errors="replace") as f:
                text = f.read()
    except OSError as e:
        print("devproc leak scan: could NOT run: cannot read %s (%s)" % (path, e.strerror))
        return 2
    hits, note = text_scan(text, "text" if path == "-" else os.path.basename(path))
    if hits is None:
        print("devproc leak scan: could NOT run: %s" % note)
        return 2
    if hits:
        print("devproc leak scan: %d hit(s), %s\n%s" % (len(hits), note, fmt_hits(hits)))
        return 1
    print("devproc leak scan: clean, %s" % note)
    return 0


ISO_TIME = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)"
GATE_TIME = re.compile(r"^- (?:(%s)|\(no time recorded\))(?:\s|$)" % ISO_TIME)
ROW_TIME = re.compile(r"^(?:(%s)|\(no time recorded\))(?:\s|$)" % ISO_TIME)
# lines only 0.2.23 writes: from the first of them on, every Gates line must be the hook's or `devproc gate`'s
NEW_GATE = re.compile(r"; the owner's answer, recorded by the hook\)$|\(written by the agent: devproc (?:gate|pause)\)$")
MADE_GATE = re.compile(r"recorded by the hook(?:; .*)?\)$|\(written by the agent: devproc (?:gate|pause)\)$")
# a Gates line `devproc gate "amends line 38: ..."` (or "amends lines 10-14: ...") wrote: the lines it names are
# accounted for (append-only); only earlier lines, and at most AMENDS_SPAN of them in one range
AMEND_LINE = re.compile(r"^- %s amends lines? (\d+)(?:-(\d+))?: .*\(written by the agent: devproc gate\)$" % ISO_TIME)
AMENDS_SPAN = 50
# item 52 (0.2.40): `devproc gate "amends D-03: ..."` names a ruling by its id, which a row inserted above never moves:
# every earlier `### D-03` or `- D-03` head line is accounted for
AMEND_RULING = re.compile(r"^- %s amends (D-\d+): .*\(written by the agent: devproc gate\)$" % ISO_TIME)
RULING_ID = re.compile(r"^(?:###|-) (D-\d+)\b")
GATES_NOTE = "One line per "  # the template's own description line under "## Gates"


def check_decisions(path):
    """Item 43 (D-02, D-03): in a task made from 0.2.23's template (its Expected-changes date column says
    "date-time"), every Gates line; in an older task, the Gates lines from the first one in 0.2.23's form on. Each
    must be a "- " line (any other non-blank line but the template's "One line per ..." is red) that starts with a full date-time with offset (as `date -Iseconds` prints it), be written by
    the hook, by `devproc gate` or by `devproc pause` (never by hand), and not be later than now. In 0.2.23's table,
    every Expected-changes row's date is such a date-time or "(no time recorded)", and not later than now; an older
    table is not checked. An earlier line named by a later Gates line `devproc gate "amends line N: ..."` wrote is
    accounted for (the file is append-only), and so is an earlier ruling head named by `amends D-nn: ...` (item 52). Returns the problems, one line each; raises OSError when the file
    cannot be read."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    amended, sec, by_id = set(), "", {}
    for k, line in enumerate(lines, 1):
        if line.startswith("## "):
            sec = line[3:].strip().lower()
            continue
        m = AMEND_LINE.match(line) if sec.startswith("gates") else None
        if m:
            a, b = int(m.group(1)), int(m.group(2) or m.group(1))
            if a <= b < k and b - a < AMENDS_SPAN:  # an earlier line, never itself, a later one or a huge range
                amended.update(range(a, b + 1))
        r = AMEND_RULING.match(line) if sec.startswith("gates") else None
        if r:
            by_id[r.group(1)] = max(by_id.get(r.group(1), 0), k)  # the last amend of that id: heads above it count
    for n, line in enumerate(lines, 1):
        h = RULING_ID.match(line)
        if h and n < by_id.get(h.group(1), 0):
            amended.add(n)
    problems, section, row, date_col, strict, new_table = [], "", 0, -1, False, False
    now = datetime.datetime.now().astimezone()

    def future(stamp, where):
        if not stamp:
            return
        try:
            t = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            problems.append("%s: not a real date-time: %s" % (where, stamp))
            return
        if t.tzinfo is None:  # never a crash: the offset itself is the time pattern's check
            t = t.astimezone()
        if t > now + datetime.timedelta(minutes=1):
            problems.append("%s: a time in the future: %s" % (where, stamp))

    def cells_of(line):  # a cell may hold an escaped pipe
        return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]

    for n, line in enumerate(lines, 1):
        if line.startswith("## "):
            section, row = line[3:].strip().lower(), 0
            # a task made from 0.2.23's template: every Gates line is checked, from the top (the table comes first)
            strict = strict or (section.startswith("gates") and new_table)
            continue
        where = "%s:%d" % (os.path.basename(path), n)
        if section.startswith("gates") and line.strip():
            strict = strict or bool(NEW_GATE.search(line))
            if not strict or n in amended:  # D-03: an older task's lines before 0.2.23's first one are not checked
                continue
            if not line.startswith("- "):  # a numbered, quoted, table, plain or other list line: never a gate line
                if not line.startswith(GATES_NOTE):
                    problems.append("%s: a line in Gates not in the `- ` form `devproc gate` writes: %s"
                                    % (where, line[:80]))
                continue
            m = GATE_TIME.match(line)
            if not m or not m.group(1):
                problems.append("%s: a gate line without a full date-time from `date -Iseconds`: %s"
                                % (where, line[:80]))
            elif not MADE_GATE.search(line):
                problems.append("%s: a gate line written by hand (write it with `devproc gate`): %s"
                                % (where, line[:80]))
            else:
                future(m.group(1), where)
        elif section.startswith("expected changes") and line.startswith("|"):
            row += 1
            cells = cells_of(line)
            if row == 1:  # the header: the column whose name starts with "date"
                date_col = next((k for k, c in enumerate(cells) if c.lower().startswith("date")), len(cells) - 1)
                # D-03: only the 0.2.23 table, whose column says "date-time"; an older "date" column is not checked
                new_table = 0 <= date_col < len(cells) and cells[date_col].lower().startswith("date-time")
                continue
            if row == 2 or n in amended or not new_table:  # its |---| line, a row a later gate line accounts for
                continue
            cell = cells[date_col] if 0 <= date_col < len(cells) else ""
            m = ROW_TIME.match(cell)
            if not m:
                problems.append("%s: an Expected-changes row's date is not a full date-time from "
                                "`date -Iseconds`: %s" % (where, cell[:60]))
            elif m.group(1):
                future(m.group(1), where)
    problems.extend(ruling_before_click(lines, amended, os.path.basename(path)))
    return problems


# the forms tasks use: `### D-nn (<time>): q` with `- Answer (quoted): "X"` (the skill's), `- D-nn (<time>): ...
# Owner's answer: "X"`, `- D-nn (<time>) topic ... Owner: "X"` and `- D-nn <time> (topic): "X"` (review round 5)
RULING_HEAD = re.compile(r"^(###|-) D-\d+ \(?(%s)\)?" % ISO_TIME)
RULING_ANSWER = re.compile(r"(?:Answer \(quoted\)|Owner's answer|Owner|\)): \"([^\"\n]+)\"")
# a click the hook recorded: its first quoted value, right after the gate's name, is the label (never a text in the
# question it quotes: round 5)
GATE_CLICK = re.compile(r"^- (%s) [^\"\n]*?: (?:typed: )?\"(.*?)\" \(.*; the owner's answer, recorded by the hook\)$"
                        % ISO_TIME)


def ruling_before_click(lines, amended, name):
    """A-040 (item 33, rule M-06): a ruling with a full date-time that quotes the owner's answer is written after
    that answer: when the hook recorded the click (a Gates line with the same label), at least one such line must be
    no later than the ruling's time. A ruling whose answer no hook line quotes (typed, auto-taken, older) is not
    judged; one a later `devproc gate "amends line N: ..."` or `"amends D-nn: ..."` names is accounted for."""
    clicks, section = [], ""
    for line in lines:
        if line.startswith("## "):
            section = line[3:].strip().lower()
            continue
        m = GATE_CLICK.match(line) if section.startswith("gates") else None
        if m:
            try:
                clicks.append((datetime.datetime.fromisoformat(m.group(1)), m.group(2)))
            except ValueError:
                pass
    problems = []
    for n, line in enumerate(lines, 1):
        h = RULING_HEAD.match(line)
        if not h or n in amended:
            continue
        a = RULING_ANSWER.search(line)
        k = n
        # the answer on a line of its own, within this entry only (round 5): under a `### ` head, up to the next
        # heading or `- D-nn` entry; under a `- ` head, its indented lines only
        while a is None and k < len(lines):
            nxt = lines[k]
            if (h.group(1) == "-" and not nxt[:1].isspace()) or nxt.startswith(("## ", "### ", "- D-")):
                break
            a = RULING_ANSWER.search(nxt)
            k += 1
        if a is None:
            continue
        try:
            t = datetime.datetime.fromisoformat(h.group(2))
        except ValueError:
            continue
        times = [c for c, label in clicks if label == a.group(1)]
        if times and min(times) > t:
            problems.append("%s:%d: a ruling timed before the owner's click it quotes (%s; the hook recorded it at "
                            "%s): write `devproc gate \"amends %s: <the time of the answer>\"`"
                            % (name, n, h.group(2), min(times).isoformat(), line.split()[1]))
    return problems


def cli_decisions(path):
    try:
        problems = check_decisions(path)
    except (OSError, UnicodeDecodeError) as e:
        print("devproc: DECISIONS.md could NOT be read: %s" % e)
        return 2
    for p in problems:
        print("BAD  %s" % p)
    print("devproc decision times: %s" % ("%d problem(s)" % len(problems) if problems else "clean"))
    return 1 if problems else 0


SPACING = re.compile(r"\s+")
HUNK_HEAD = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def check_spacing(top):
    """Item 59 (D-01, D-02, A-046): the lines of `git diff HEAD` (staged and unstaged, devproc's own state left out)
    that changed only inside their spacing, as (path, line number in the new file, removed text, added text): in one
    hunk, an added line whose text with all spacing removed equals a removed line's, while the two still differ with
    their ends stripped, such as `moved = [` to `moved =[`. A change of indentation or trailing spacing alone is no
    hit, so a re-indented block passes. A renamed file is compared with its old name (review round 1). A file git
    treats as binary (by its bytes, or a `-diff` or `binary` attribute) is not read. Raises ScanError when git
    fails."""
    head = git(top, "rev-parse", "-q", "--verify", "HEAD^{commit}")
    if head.returncode != 0:  # no commit yet: every line is new, nothing to compare with
        return []
    # review round 1: the user's config must not fuse hunks (diff.interHunkContext) or turn rename detection off; a
    # quoted name (core.quotePath, or a quote, backslash or control character in it) is unquoted below. Round 2: nor
    # send the diff through an external tool or a textconv filter, nor change the a/ b/ prefixes (diff.dstPrefix)
    out = git_out(top, "diff", head.stdout.decode(errors="replace").strip(), "-U0", "--src-prefix=a/",
                  "--dst-prefix=b/", "--inter-hunk-context=0", "--no-color", "--no-ext-diff", "--no-textconv",
                  "--find-renames",
                  "--ignore-submodules=all", "--", ".", NOT_DEVPROC)
    hits, path, removed, added, in_hunk, n = [], "", [], [], False, 0

    def flush():
        old = {}
        for r in removed:
            old.setdefault(SPACING.sub("", r), []).append(r)
        for k, a in added:
            key = SPACING.sub("", a)
            r = next((r for r in old.get(key, []) if r.strip() != a.strip()), None)
            if r is not None:
                hits.append((path, k, r, a))
        del removed[:], added[:]

    for raw in out.split("\n"):
        if raw.startswith("diff --git "):
            flush()
            in_hunk = False
            i = raw.rfind(" b/")
            path = raw[i + 3:] if i >= 0 else ""
        elif not in_hunk and raw.startswith("+++ "):
            p = c_unquote(raw[4:].rstrip("\t"))
            if p != "/dev/null":
                path = p[2:] if p.startswith("b/") else p
        elif raw.startswith("@@"):
            flush()
            m = HUNK_HEAD.match(raw)
            in_hunk, n = m is not None, int(m.group(1)) if m else 0
        elif in_hunk and raw.startswith("-"):
            removed.append(raw[1:])
        elif in_hunk and raw.startswith("+"):
            added.append((n, raw[1:]))
            n += 1
    flush()
    return hits


C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def c_unquote(p):
    """A path git wrote in C quotes (a name with a quote, a backslash or a control character; octal bytes) as
    text; any other path as it is."""
    if len(p) < 2 or p[0] != '"' or p[-1] != '"':
        return p
    out, s, i = bytearray(), p[1:-1], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] in C_ESCAPES:
            out.append(C_ESCAPES[s[i + 1]])
            i += 2
        elif s[i] == "\\" and re.match(r"[0-7]{3}", s[i + 1:i + 4]):
            out.append(int(s[i + 1:i + 4], 8))
            i += 4
        else:
            out += s[i].encode("utf-8", "replace")
            i += 1
    return out.decode("utf-8", "replace")


def spacing_allowed(path):
    """D-03: the first cells of the Expected-changes rows in a task's DECISIONS.md whose change cell (the second)
    starts with "spacing" (review round 1: a row that only mentions spacing allows nothing): a file such a cell
    names may change only in its spacing. Raises OSError, UnicodeDecodeError."""
    allowed, section, row = [], "", 0
    with open(path, encoding="utf-8") as f:
        for line in f.read().splitlines():
            if line.startswith("## "):
                section, row = line[3:].strip().lower(), 0
            elif line.startswith("|") and section.startswith("expected changes"):
                row += 1
                cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
                if row > 2 and len(cells) > 1 and cells[1].lower().startswith("spacing"):
                    allowed.append(cells[0])
    return allowed


def cli_spacing(a):
    """/devproc:verify's `spacing` check: exit 0 clean, 1 a line changed only in its spacing that no
    Expected-changes row allows, 2 could not run."""
    try:
        top = toplevel(a[0])
        if not top:
            print("devproc spacing check: could NOT run: not a git repo, or git failed")
            return 2
        hits = check_spacing(top)
        allowed = spacing_allowed(a[1]) if len(a) == 2 else []
    except (ScanError, OSError, UnicodeDecodeError, subprocess.SubprocessError) as e:
        print("devproc spacing check: could NOT run: %s" % e)
        return 2
    bad = 0
    for path, k, old, new in hits:
        named = re.compile(r"(?<![\w./-])%s(?![\w./-])" % re.escape(path))
        ok = any(named.search(cell) for cell in allowed)
        bad += not ok
        shown = re.sub(r"[\x00-\x1f\x7f]", lambda c: "\\x%02x" % ord(c.group(0)), path)  # round 2: no forged line
        print("%s %s:%d: only its spacing changed: %r -> %r%s" % ("ALLOW" if ok else "BAD ", shown, k,
              old.strip()[:80], new.strip()[:80], " (an Expected-changes row allows it)" if ok else ""))
    print("devproc spacing check: %s" % ("%d line(s) changed only in their spacing" % bad if bad else "clean"))
    return 1 if bad else 0


def cli_main(a):
    """The command line and the hooks. guard.py run as a script calls it; so does launch.py (item 47), which
    imports this module so Python reads its compiled bytecode. Always ends with sys.exit."""
    if len(a) == 2 and a[0] == "--check-decisions":  # /devproc:verify: item 43
        sys.exit(cli_decisions(a[1]))
    if len(a) in (2, 3) and a[0] == "--check-spacing":  # /devproc:verify: item 59
        sys.exit(cli_spacing(a[1:]))
    if a[:1] == ["--version"]:
        print(VERSION); sys.exit(0)
    if a == ["--session-start"]:  # the SessionStart hook: a note when another PermissionRequest hook is registered,
        # and once per devproc version the note to read /devproc:usage and the rules again
        sys.exit(session_start_main())
    if len(a) == 2 and a[0] == "--foreign-permission-hooks":
        try:
            found = foreign_permission_hooks(os.path.realpath(a[1]))
        except Exception as e:  # a file that cannot be read or has an unexpected shape: not run, never "found"
            print("devproc: the hook settings could NOT be read: %s" % e)
            sys.exit(2)
        for line in found:
            print("another PermissionRequest hook: %s" % line)
        sys.exit(1 if found else 0)
    if len(a) == 2 and a[0] in ("--scan-worktree", "--scan-unpushed", "--scan-history"):
        sys.exit(cli_scan(a[0][7:], a[1]))
    if len(a) == 2 and a[0] == "--scan-text":
        sys.exit(cli_text(a[1]))
    if len(a) == 2 and a[0] == "--tree-state":  # /devproc:verify saves this as tree.txt, first thing
        top = toplevel(a[1])
        state = tree_state(top) if top else None
        if state is None:
            sys.stderr.write("devproc: tree state could NOT be read (not a git repo, or git failed)\n")
            sys.exit(2)
        print(state)
        sys.exit(0)
    if a:
        sys.stderr.write("usage: guard.py [--version | --scan-worktree DIR | --scan-unpushed DIR | "
                         "--scan-history DIR | --scan-text FILE | --tree-state DIR | --check-decisions FILE | "
                         "--check-spacing DIR [DECISIONS.md] | "
                         "--foreign-permission-hooks DIR "
                         "| --session-start]\n"
                         "  with no arguments it runs as the PreToolUse hook: one event (JSON) on stdin\n")
        sys.exit(2)
    sys.exit(hook_main())


if __name__ == "__main__":
    cli_main(sys.argv[1:])
