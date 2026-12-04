<!-- Seeded by devproc. This project owns this file: edit it as the project's procedure evolves. -->
# Procedure: control modes and stop list

- Default mode is step-gated: explain the step, get approval, apply, verify, present, STOP. "Proceed" means apply, verify and present. It never means commit.
- Owner questions (a ruling; a go for a step, apply, commit, push, close; profile, mode, park): ask with the host's choice tool when it has one (Claude Code: AskUserQuestion), one per prompt, one by one, never as free text at the end of a message. The recommended option comes first, marked "(Recommended)": the best option that is clean and safe. Open values (ids, a command, a reason): offer likely values; the owner types any other. A dismissed prompt or a message that does not answer the question is no answer: do not go on. Shape and recording: skill `/devproc:decision`.
- Autonomous runs happen only under a written mandate in `TASK.md` naming: the range, the stop list, the retry budget (default 2 fix attempts per red check), whether commits need a word. Push, or a merge on GitHub, never happens without a go. Never run an autonomous run in `bypassPermissions` mode: it drops Claude Code's own prompts (the guard's asks still come); use the default or `auto` mode. Gates the mandate covers are not asked; the stops below are.
- Stop at once, in both modes, on:
  1. a security finding (record it first; continue only if the mandate says so and it does not touch the code being changed);
  2. any write to a shared or production database;
  3. push, a merge on GitHub, deploy, or setting a tracker item to Done;
  4. new behaviour a user would see that is not on the allowed-differences list;
  5. a check still red after the retry budget;
  6. a product question nobody has ruled on;
  7. an environment failure (out of memory or disk, service down).
- Independent review (agent `devproc-reviewer`) on Standard and Heavy profiles: run it on the exact diff before recommending a commit or push, and again after every fix round, on the new diff. Its blockers and should-fixes are fixed or ruled on before the recommendation. On Light it is optional.
- Scope: a topic outside the current task is recorded (out of scope, with an owner) but its file changes wait for their own task. Apply only the changes the owner ruled on; nothing else rides along in an approved batch.
- Work in a task: before changing tracked files, open one with `/devproc:start` (or resume a parked one), so its decisions, baseline and evidence are recorded. Questions, reviews and discussion need none. The devproc hook asks on a `git commit` while no task is open.
- One task at a time: before starting or suggesting a new task, name the current one (`.claude/devproc/CURRENT`) and its `Status:` line in `TASK.md`. An open task is closed (`/devproc:close`) or parked with a written reason first; `/devproc:start` checks this. A parked task resumes, once the current one is closed or parked, by setting its line back to `open` and writing its folder name to `CURRENT`.
- Choices too small to put to the owner (a name, formatting, an internal helper's shape): take the recommended option and record it in the close. Anything on the stop list, a ruling, or a go is never one of these.
- Every step ends with the presentation (skill `/devproc:present`): diff hunks, check results with exit codes, mistakes made, SAFE / CORRECT / SECURE one line each, manual test steps with full URLs, decisions needed (each with a recommended option), out-of-scope finds with an owner or "none". The turn ends with the choice prompts for those decisions and for the next step, as its last thing.
