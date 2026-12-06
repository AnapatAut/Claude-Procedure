#!/usr/bin/env python3
"""Check the usage guide (plugin/skills/usage/SKILL.md) against the plugin it ships in (item 32).

usage: usage-test.py [PLUGIN_DIR]     (default: ../plugin next to this file)

Facts are read from the plugin itself, never typed here: the skill folders and their frontmatter
(argument-hint, disable-model-invocation), the `devproc` subcommands in unattended.py's main(),
and the Mode, Mandate and Push words in unattended.py. The guide must have a table row per skill naming
`/devproc:<name>`, "owner only" exactly for the owner-only skills, and the skill's argument-hint (or
"none"); every `devproc <subcommand>`; every Mode label, the Mandate header, the Push header and label.
Then it plants defects in a copy of the guide text (a row removed, an owner mark swapped, a hint
changed, a subcommand or label dropped) and each must be reported. Exit 0 = all checks and every
planted defect caught; 1 = a mismatch or a planted defect not caught; 2 = usage.
"""
import os
import re
import sys


def frontmatter(path):
    text = open(path, encoding="utf-8").read()
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip().strip('"')
    return out


def facts(plugin):
    sdir = os.path.join(plugin, "skills")
    skills = {}
    for name in sorted(os.listdir(sdir)):
        p = os.path.join(sdir, name, "SKILL.md")
        if os.path.isfile(p):
            fm = frontmatter(p)
            skills[name] = {"owner": fm.get("disable-model-invocation") == "true", "hint": fm.get("argument-hint", "")}
    src = open(os.path.join(plugin, "scripts", "unattended.py"), encoding="utf-8").read()
    m = re.search(r'argv\[0\] not in \(([^)]*)\)', src)
    subs = re.findall(r'"([a-z]+)"', m.group(1)) if m else []
    labels = re.search(r'LABELS = \{"([^"]+)": "step-gated", "([^"]+)": "autonomous", LABEL', src)
    label = re.search(r'^LABEL = "([^"]+)"', src, re.M)
    words = [re.search(r'^%s = "([^"]+)"' % k, src, re.M)
             for k in ("HEADER", "MANDATE_HEADER", "POST_HEADER", "POST_LABEL", "PUSH_HEADER", "PUSH_LABEL")]
    prompts = ([labels.group(1), labels.group(2)] if labels else []) + ([label.group(1)] if label else [])
    prompts += [w.group(1) for w in words if w]
    return skills, subs, prompts, (labels and label and all(words) and m) is not None


def check(guide, skills, subs, prompts):
    problems = []
    rows = {}
    for line in guide.splitlines():
        m = re.match(r"\|\s*`/devproc:([a-z-]+)`\s*\|(.*)$", line)
        if m:
            rows[m.group(1)] = m.group(2)
    for name, f in skills.items():
        row = rows.get(name)
        if row is None:
            problems.append("no table row for /devproc:%s" % name)
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", row)]
        who, args, example, what = (cells + ["", "", "", ""])[:4]
        if not example.startswith("`/devproc:%s" % name):
            problems.append("/devproc:%s: the example %r does not start with the command" % (name, example))
        if len(what) < 8:
            problems.append("/devproc:%s: no \"what it does\" text: %r" % (name, what))
        if f["owner"] != (who == "owner only"):
            problems.append("/devproc:%s: who is %r, the skill is %s" % (
                name, who, "owner-only" if f["owner"] else "model-invocable"))
        hint = f["hint"].replace("|", "\\|")
        if hint and "`%s`" % hint not in args:
            problems.append("/devproc:%s: arguments %r do not show the argument-hint `%s`" % (name, args, hint))
        if not hint and not args.startswith("none"):
            problems.append("/devproc:%s: no argument-hint, the arguments cell should say none: %r" % (name, args))
    for name in sorted(set(rows) - set(skills)):
        problems.append("table row for /devproc:%s, which is not a skill of this plugin" % name)
    for s in subs:
        if not re.search(r"`devproc %s\b" % re.escape(s), guide):
            problems.append("devproc subcommand %r not in the guide" % s)
    for p in prompts:
        if "`%s`" % p not in guide:
            problems.append("prompt word `%s` not in the guide" % p)
    for must, why in (("## Feedback", "the feedback section"), ('`"feedback": {"enabled": true}`', "how to turn feedback on"),
                      ("Nothing is sent anywhere", "that the feedback log is never sent")):
        if must not in guide:
            problems.append("guide lacks %s (%s)" % (why, must))
    return problems


def main(argv):
    if len(argv) > 1:
        print(__doc__)
        return 2
    plugin = os.path.abspath(argv[0] if argv else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin"))
    gpath = os.path.join(plugin, "skills", "usage", "SKILL.md")
    if not os.path.isfile(gpath):
        print("usage-test: no guide at %s" % gpath)
        return 1
    skills, subs, prompts, complete = facts(plugin)
    if not complete or len(skills) < 2 or len(subs) < 2:
        print("usage-test: could not read the plugin's facts (skills %d, subcommands %d, labels found: %s)"
              % (len(skills), len(subs), complete))
        return 1
    guide = open(gpath, encoding="utf-8").read()
    fails = 0
    problems = check(guide, skills, subs, prompts)
    for p in problems:
        print("BAD  %s" % p)
    fails += len(problems)
    print("%s  guide vs plugin: %d skills, %d devproc subcommands, %d prompt words" % (
        "ok " if not problems else "BAD", len(skills), len(subs), len(prompts)))
    # planted defects: each change to the guide text must be reported
    owner = next(n for n, f in skills.items() if f["owner"])
    agent = next(n for n, f in skills.items() if not f["owner"] and f["hint"])
    plants = [
        ("a skill's row removed", re.sub(r"(?m)^\| `/devproc:%s`.*\n" % agent, "", guide)),
        ("an owner-only skill marked agent", re.sub(r"(?m)^(\| `/devproc:%s` \|) owner only" % owner, r"\1 agent", guide)),
        ("an agent skill marked owner only", re.sub(r"(?m)^(\| `/devproc:%s` \|) agent" % agent, r"\1 owner only", guide)),
        ("an argument-hint changed", guide.replace("`%s`" % skills[agent]["hint"].replace("|", "\\|"), "`<x>`", 1)),
        ("a devproc subcommand dropped", re.sub(r"`devproc %s\b" % subs[-1], "`devproc zz", guide)),
        ("a Mode label changed", guide.replace("`%s`" % prompts[1], "`Autonomous`")),
        ("the Push label changed", guide.replace("`%s`" % prompts[-1], "`Push`")),
        ("the Mandate header changed", guide.replace("`%s`" % prompts[-5], "`Mandat`")),
        ("the Post label changed", guide.replace("`%s`" % prompts[-3], "`Post`")),
        ("a row's \"what it does\" emptied", re.sub(r"(?m)^(\| `/devproc:%s` \|.*\|) [^|]+ \|$" % agent, r"\1  |", guide)),
        ("a row's example names another command", re.sub(r"(?m)^(\| `/devproc:%s` \|[^|]*\|[^|]*(?:\\\|[^|]*)*\|) `/devproc:%s" % (agent, agent), r"\1 `/devproc:zz", guide)),
        ("the feedback section removed", guide.replace("## Feedback", "## Notes")),
        ("how to turn feedback on removed", guide.replace('`"feedback": {"enabled": true}`', "`feedback`")),
        ("a row for a skill that does not exist", guide.replace("| `/devproc:%s`" % agent, "| `/devproc:zz` | agent | none | x |\n| `/devproc:%s`" % agent, 1)),
    ]
    for name, text in plants:
        caught = text != guide and check(text, skills, subs, prompts) != problems
        print("%s  planted: %s" % ("ok " if caught else "BAD", name))
        fails += 0 if caught else 1
    print("usage-test: %s" % ("all checks passed" if not fails else "%d failure(s)" % fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
