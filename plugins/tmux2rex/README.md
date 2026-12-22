# tmux2rex plugin

Teaches your coding agent to move tmux sessions into
[Rex](https://www.superlogical.com/rex) with the
[**tmux2rex**](https://pchalasani.github.io/claude-code-tools/tools/tmux2rex/)
CLI: same layout and folders, recent scrollback, and each Claude Code or
Codex session's resume command waiting at its prompt.

This plugin ships one skill, `tmux2rex`. Ask your agent "move my tmux
session `work` to Rex" and it scans (read-only), shows you a report, does a
dry run, rebuilds the session in Rex, and starts the queued commands only
when you ask.

## Getting the skill

```bash
npx skills add pchalasani/claude-code-tools -s tmux2rex
```

Or, in Claude Code: `/plugin marketplace add pchalasani/claude-code-tools`,
then install `tmux2rex`.
