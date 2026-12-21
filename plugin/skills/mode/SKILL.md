---
name: mode
description: Change the current devproc task's mode (step-gated, autonomous, unattended) at any time. Only the owner starts it; the switch happens on the owner's own answer to the Mode question.
argument-hint: "[step-gated|autonomous|unattended]"
disable-model-invocation: true
---

Change the mode of the current devproc task. Argument (optional): `$ARGUMENTS`.

1. Read `.claude/devproc/CURRENT` and that task's `TASK.md`. No open task: say so and stop (modes belong to a task; `/devproc:start` opens one).
2. Run `devproc status` and show the current mode (and a pause, with its reason, if there is one).
3. A Mode click alone keeps a Range already in `TASK.md`, and on an empty Range means the whole task to the close ask (the hook writes `Whole task to close ask · retries 2 · no extra stops`, never merge or release). So ask the Mandate question in the same prompt as the Mode question (step 4), as a named pair (skill `/devproc:decision`), only when the owner may pick autonomous or unattended and the range should be another one: the owner wants a new range, the rest of the task is not clean, or it ends with merge and release. Header exactly `Mandate`, 2-3 sets, the Recommended one first: the rest of the task (with merge and release when the task ends with them), unless the reading finds a unit that is not clean. The labels name only what differs (since 0.2.42, item 65): the question text says the default once (the whole task to the close ask, 2 retries, no extra stops), and the labels are, on a task branch, `Merge + release`, `Merge, no release`, `PR only, I review`; on main `Release`, `No release`; with units when the range stops early (`Units 1-3`) (skill `/devproc:decision`). The owner may type another range ("units 1-3", "the whole task"); a typed answer that does not name a range switches nothing (the hook says so). The hook writes the owner's answer to the `Range:` line before it switches; step-gated ignores it.
4. Ask the Mode question: header exactly `Mode`, exactly these labels (a hook reads the answer and does the switch): `Step-gated (devproc)`, `Autonomous (devproc)`, `Unattended (devproc)`. Read the task as the Mode question in skill `/devproc:decision` says. Keep the question short: a CAPS line, the task in one line and `Recommended: <mode>, because <one reason>`; whether autonomous and unattended are clean for this task, and why, goes in their options' descriptions. The Recommended one comes first: the argument's mode when the reading says it is clean; else, and with no argument, the cleanest mode for the task (step-gated when unsure). When the argument's mode is not clean, say what blocks it in its description. Say what each does:
   - step-gated: every step, question and decision asks;
   - autonomous: the step gates the mandate covers are not asked; questions, decisions and the stop list still ask;
   - unattended: as autonomous, and the Recommended option is taken for questions and decisions (recorded), except the hard stops; push and pull request ask once at the end (`devproc ship`).
5. Report what the hook says (it sets `TASK.md`'s `Mode:` line and a gate line in `DECISIONS.md`). If it says it could not switch, or the mode is unchanged, say why and ask again (steps 3 and 4). If it says the Range was empty and is now the default, say so.
6. Never write `.claude/devproc/UNATTENDED`, `AUTONOMOUS` or `PAUSED` yourself: only the owner's answer switches a mode on. To switch down by yourself (something feels wrong mid-run), the agent runs `devproc pause "<reason>"` instead; that never switches up.
