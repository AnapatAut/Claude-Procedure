---
name: mistake
description: Log a mistake in .claude/devproc/MISTAKES.md and apply the recurrence ladder. Use as soon as you notice you made a mistake (wrong claim, skipped check, wrong file, broken rule), or the user points one out.
argument-hint: "<what happened>"
---

Log the mistake: `$ARGUMENTS`.

1. File: `.claude/devproc/MISTAKES.md`.
2. Find the rule it breaks in "## Rules". None fits: add a new rule line `M-nn: <rule> - bites when <situation>`.
3. Append one ledger row: the next `A-nnn` id (`python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/mistakes.py" --next-id`), the date, the task folder name from `.claude/devproc/CURRENT`, the rule id, what happened in one sentence, the status (`[OPEN]` until fixed; `[FIXED — verified]` only with the command that proves it). A row that updates an earlier one (its fix verified, a correction) starts its text with `Verification of A-nnn:`, `Status of A-nnn:` or `Correction of A-nnn:`: it sets that row's current status, and is no repeat of the same rule. A new occurrence of a mistake, even the same one again, is always a row of its own, never written as a follow-up.
4. After the row is appended, count the rule's rows: `python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/mistakes.py" --rule M-nn` prints the rule's original rows, this one included, and the step due (never count by hand). Exit 1: it names a ledger problem (a row it cannot read, a duplicate id, a rule missing from "## Rules"); the count beside it is not to be trusted: tell the owner, and fix what an appended row or a rule line can fix. A follow-up row of the same rule needs no ladder step: the script does not count it. For any other row, the earlier rows, that count less one:
   - 0: done.
   - 1 (first repeat): in this same step, automate it (script, test, check) or add a named line to `.claude/rules/devproc/30-work.md`. Say which.
   - 2 or more: the step cannot close until the owner acknowledges this row. Say so in the presentation, then ask with the choice prompt (skill `/devproc:decision`), for example "ack A-nnn (Recommended)" and "ack, and automate it now". The chosen label is the written acknowledgement: record it as a gate line in `DECISIONS.md`.
5. Never edit or delete an earlier row; corrections are new rows.
