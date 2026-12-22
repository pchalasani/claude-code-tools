# tmux2rex

Move your tmux sessions into [Rex](https://www.superlogical.com/rex), the
Superlogical terminal multiplexer, without losing your place:

- the same sessions, windows (tabs), pane layout, proportions and folders;
- each pane's recent scrollback replayed (100 lines by default);
- every **Claude Code**, **Codex** and **Pi** session's resume command, and
  every other program's command line, typed at its pane's prompt **in single
  quotes**, not run. Enter only prints "command not found".

tmux is only read, never changed, so going back costs nothing. You resume
each agent yourself, at a quiet point, or let `tmux2rex start` run the
queued commands once the tmux copies have exited.

## Install

```bash
uv tool install tmux2rex      # or: pipx install tmux2rex
```

Needs Python 3.11+, tmux, `lsof`, and the `rex` CLI on your PATH.

## Use

```bash
tmux2rex scan --sessions work,docs   # read-only; writes ./tmux2rex-<time>/
tmux2rex report ARCHIVE --open       # check every pane in a browser
tmux2rex build ARCHIVE --plan        # print the rex commands
tmux2rex build ARCHIVE               # rebuild in Rex, commands queued in quotes
tmux2rex start ARCHIVE work          # later: run them (skips what still runs)
```

The archive holds scrollback, which can contain secrets. Keep it local.

`rexsnap`, installed alongside, resumes your agents in their panes after a
Rex server restart or crash: `rexsnap save` before (or regularly), then
`rexsnap restore`.

To have a coding agent do it for you, install the `tmux2rex` skill
(`npx skills add pchalasani/claude-code-tools -s tmux2rex`, or the
`tmux2rex` plugin from this repo's marketplace) and ask it to move your
tmux sessions to Rex.

Full docs: <https://pchalasani.github.io/claude-code-tools/tools/tmux2rex/>
