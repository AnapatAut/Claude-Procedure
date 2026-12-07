---
name: mode
description: Change the current devproc task's mode (step-gated, autonomous, unattended) at any time. Only the owner starts it; the switch happens on the owner's own answer to the Mode question.
argument-hint: "[step-gated|autonomous|unattended]"
disable-model-invocation: true
---

Change the mode of the current devproc task. Argument (optional): `$ARGUMENTS`.

1. Read `.claude/devproc/CURRENT` and that task's `TASK.md`. No open task: say so and stop (modes belong to a task; `/devproc:start` opens one).
2. Run `devproc status` and show the current mode (and a pause, with its reason, if there is one).
3. If the owner may pick autonomous or unattended and the mandate's `Range:` line in `TASK.md` is empty (or the owner wants a new range), ask the Mandate question in the same prompt as the Mode question (step 4), as a named pair (skill `/devproc:decision`): header exactly `Mandate`, 2-3 sets, the Recommended one first: the rest of the task, such as `All units to close ask · retries 2 · no extra stops` (with `· merge` and `· release` when the task ends with them), unless the reading finds a unit that is not clean. The owner may type another range ("units 1-3", "the whole task"); a typed answer that does not name a range switches nothing (the hook says so). The hook writes the owner's answer to the `Range:` line before it switches; step-gated ignores it.
4. Ask the Mode question: header exactly `Mode`, exactly these labels (a hook reads the answer and does the switch): `Step-gated (devproc)`, `Autonomous (devproc)`, `Unattended (devproc)`. Read the task as the Mode question in skill `/devproc:decision` says and put one line each in the question on whether autonomous and unattended are clean for this task, and why. The Recommended one comes first: the argument's mode when the reading says it is clean; else, and with no argument, the cleanest mode for the task (step-gated when unsure). When the argument's mode is not clean, say what blocks it in its description. Say what each does:
   - step-gated: every step, question and decision asks;
   - autonomous: the step gates the mandate covers are not asked; questions, decisions and the stop list still ask;
   - unattended: as autonomous, and the Recommended option is taken for questions and decisions (recorded), except the hard stops; push and pull request ask once at the end (`devproc ship`).
5. Report what the hook says (it sets `TASK.md`'s `Mode:` line and a gate line in `DECISIONS.md`). If it says it could not switch, or the mode is unchanged, say why; for an empty Range ask the pair again (steps 3 and 4).
6. Never write `.claude/devproc/UNATTENDED`, `AUTONOMOUS` or `PAUSED` yourself: only the owner's answer switches a mode on. To switch down by yourself (something feels wrong mid-run), the agent runs `devproc pause "<reason>"` instead; that never switches up.
