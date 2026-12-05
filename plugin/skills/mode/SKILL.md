---
name: mode
description: Change the current devproc task's mode (step-gated, autonomous, unattended) at any time. Only the owner starts it; the switch happens on the owner's own answer to the Mode question.
argument-hint: "[step-gated|autonomous|unattended]"
disable-model-invocation: true
---

Change the mode of the current devproc task. Argument (optional): `$ARGUMENTS`.

1. Read `.claude/devproc/CURRENT` and that task's `TASK.md`. No open task: say so and stop (modes belong to a task; `/devproc:start` opens one).
2. Run `devproc status` and show the current mode (and a pause, with its reason, if there is one).
3. If the owner will need a mandate (autonomous or unattended: the argument names one, or the owner may pick one) and the mandate's `Range:` line in `TASK.md` is empty: ask, one choice prompt each, with likely values offered (the owner types any other): the range (what the run may do, where it stops), the retry budget (default 2 fix attempts per red check), whether commits need a word, extra stops. Write them in the mandate section from the owner's answers.
4. Ask the Mode question: the choice prompt, header exactly `Mode`, exactly these labels (a hook reads the answer and does the switch): `Step-gated (devproc)`, `Autonomous (devproc)`, `Unattended (devproc)`. The argument's mode first and marked "(Recommended)"; with no argument, the current mode first. Say what each does:
   - step-gated: every step, question and decision asks;
   - autonomous: the step gates the mandate covers are not asked; questions, decisions and the stop list still ask;
   - unattended: as autonomous, and the Recommended option is taken for questions and decisions (recorded), except the hard stops; push and pull request ask once at the end (`devproc ship`).
5. Report what the hook says (it sets `TASK.md`'s `Mode:` line and a gate line in `DECISIONS.md`). If it says it could not switch, or the mode is unchanged, say why; for an empty Range go back to step 3.
6. Never write `.claude/devproc/UNATTENDED`, `AUTONOMOUS` or `PAUSED` yourself: only the owner's answer switches a mode on. To switch down by yourself (something feels wrong mid-run), the agent runs `devproc pause "<reason>"` instead; that never switches up.
