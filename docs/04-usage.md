# Using devproc: commands and arguments

The usage guide ships with the plugin, so every installed folder has the version it runs:
[`plugin/skills/usage/SKILL.md`](../plugin/skills/usage/SKILL.md). In a session, the agent reads it as the skill
`/devproc:usage`; the owner can type `/devproc:usage` too.

It covers each slash command (who runs it, exact arguments, an example such as
`/devproc:start gate0-inputs Light 9`, what it does), the `devproc` command, the choice prompts devproc reads
(Mode, Mandate, Push, commit + push, Post), the feedback log (how to turn it on, when entries are written, that nothing is sent), and what to do
after an install or upgrade. `tests/usage-test.py` checks it names every skill and every `devproc` subcommand.
