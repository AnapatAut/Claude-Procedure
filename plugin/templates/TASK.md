# Task: {{TITLE}}

- Created: {{DATE}}
- Profile: {{PROFILE}}  (Light, Standard or Heavy; move up when a "scale up" sign appears, never down)
- Mode: step-gated  (step-gated asks every step; autonomous skips the gates its mandate covers, with the mandate below filled in; unattended only when the owner switched it on)
- Ticket: {{TICKET}}
- Status: open  (open; parked YYYY-MM-DD: reason; closed YYYY-MM-DDTHH:MM:SS+HH:MM at SHA)

## Scope
What changes, and what must not.

## Units
Each unit: inventory, change, verify, close.
1.

## Baseline plan
What is captured before the first edit, and the command that captures it.

## Temporary code
Each `TEMP-REMOVE` marker: file, reason, removed in which step. Empty before close.

## Mandate (autonomous and unattended runs only)
- Range:
- Retry budget: 2 fix attempts per red check
- Commits need a word: yes (unattended: no, after a clean verify)
- Push or merge on GitHub: never without a go (unattended: `devproc ship` asks once for push + pull request; when the Range names merge and release, the same one ask also covers the fast-forward of main, the tag and the GitHub release; never a merge on GitHub)
- Extra stops:
