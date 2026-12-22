---
name: tmux2rex
description: Move tmux sessions into Rex (the Superlogical terminal multiplexer)
  with the tmux2rex CLI - same windows, pane layout and folders, each pane's
  recent scrollback, and every Claude Code / Codex session's resume command
  waiting, unsubmitted, at its prompt. Use when the user wants to migrate,
  move, port or copy tmux sessions to Rex, rebuild a tmux layout in Rex, or
  resume tmux agents in Rex panes; also for building on another machine's
  Rex and for starting the queued commands afterwards. Also covers rexsnap:
  saving which agent runs in each Rex pane and resuming them after a Rex
  server restart or crash.
---

# tmux2rex: tmux sessions into Rex, passively

`tmux2rex` reads tmux (never changes it), saves an archive, and rebuilds
the sessions in Rex. Nothing is launched by the rebuild: each pane's agent
or program command is typed at its prompt **inside single quotes**, so
Enter only prints "command not found". The user (or `tmux2rex start`)
runs them later, at a quiet point. tmux keeps running untouched, so
moving back is free.

## Install

```bash
uv tool install tmux2rex          # or: pipx install tmux2rex
tmux2rex --version
```

Needs Python 3.11+, tmux, `lsof`, and the `rex` CLI on PATH. On macOS the
Rex app ships the CLI inside its server bundle; if `rex` is missing, link
it:

```bash
R="$HOME/Library/Application Support/com.superlogical.rex/RexServer"
ln -s "$R/Versions/Current/Rex Server.app/Contents/MacOS/rex" ~/.local/bin/rex
```

To run one by hand, the user can delete the outer quotes only when the
command has no quotes of its own; otherwise point them at `tmux2rex start`
or the command shown in the report (embedded quotes appear escaped).

## The workflow (always in this order)

1. **Scan, read-only.** Ask which tmux sessions; scan only those.
   ```bash
   tmux2rex scan --sessions work,docs      # omit --sessions for all
   ```
   It prints the archive path, pane/agent counts, and any pane it cannot
   resume (`NOT RESUMABLE ...`, exit code 1). Never guess for those; tell
   the user.
2. **Show the report.** `tmux2rex report ARCHIVE --open` writes
   `ARCHIVE/report.html`: per pane, what runs there, the command that will
   wait at its prompt, and the saved tail. Let the user skim it.
3. **Dry run.** `tmux2rex build ARCHIVE --sessions work --plan` prints the
   exact `rex` commands. Check the session names do not already exist in
   Rex (`rex ls`); build refuses to overwrite one.
4. **Build.** `tmux2rex build ARCHIVE --sessions work`. Result per session:
   blocks == panes and the number of commands typed; `ok` must be true.
   Read a few panes back (`rex capture -s work -b BLOCK --trim`) to show the
   user the quoted commands.
5. **Start, only when asked**, and only after the user has exited the tmux
   copies:
   ```bash
   tmux2rex start ARCHIVE work --dry-run        # what would run
   tmux2rex start ARCHIVE work --only voxtype   # just matching commands
   tmux2rex start ARCHIVE work                  # everything queued
   ```
   `start` runs a command only in the block `build` typed it into, and only
   while that line is untouched (an edited, commented-out, submitted or
   cancelled line is left alone). It skips anything still running (same
   session id or name, an open Codex rollout, the same program command
   line) and says why. Two panes that both ran the same program in tmux
   both get it started again, as before. Two copies of one agent session conflict - never
   work around that. Commands with control characters are never typed;
   the pane gets a comment pointing at the report instead.

## What gets queued

- **Live Claude Code**: `claude --resume <id>`, from
  `<config dir>/sessions/<pid>.json` (looked up in `~/.claude`,
  `~/.claude-*`, `$CLAUDE_CONFIG_DIR`, and configured accounts).
- **Live Codex**: `codex resume <id>`. Older TUIs hold their rollout open;
  newer ones go through a shared background server that holds them, and
  tmux2rex matches by the TUI's `resume ID` / `fork ID` argument, else the
  pane's folder, else the folder in Codex's status line. Ambiguity is
  reported, not guessed. Subagent threads are never resumed.
- **Live Pi**: `pi --session <id>`, matched by the screen's messages, then
  by the session name in Pi's title. Otherwise reported, never guessed.
- Permission flags carry over (`--dangerously-skip-permissions`,
  `--permission-mode`, `--yolo`, `-s`, `-a`, `--full-auto`).
- **Exited sessions**: an idle pane whose scrollback ends with Claude's
  "Resume this session with: claude --resume NAME" (or Codex's "To
  continue this session, run codex resume ID") gets that resume queued,
  with the flags of the command that started it. Only the exit message in
  the last few lines counts, never a command mentioned elsewhere.
- **Other programs** (servers, watchers, `ssh host`): their exact
  arguments (read from the OS, quoting intact), run from the pane's folder.
  If the exact arguments cannot be read, the pane ran a pipeline, or the
  program's input or output was redirected, the command is shown for the
  user to check and `start` will not run it. Environment variables set
  only for that command are not captured; say so for servers.
- Shells that only ever showed empty prompts keep just their folder.

## Accounts and wrappers

A non-default agent home resumes as `env CLAUDE_CONFIG_DIR=<home> claude
...` (or `env CODEX_HOME=<home> codex`), the default home as
`env -u CLAUDE_CONFIG_DIR claude ...` (or `env -u CODEX_HOME codex`).
`env` skips shell functions and aliases that would force another account,
and works from any shell. If the user has wrapper commands for accounts,
put them in `~/.config/tmux2rex/config.toml`:

```toml
tail_lines = 100                    # scrollback lines replayed per pane

[accounts]
"~/.claude-work" = "claude-work"   # resume this home's sessions with it
"~/.codex-work"  = "codex-work"

[scrollback]                        # command for hints of exited sessions
claude = "claude-work"
```

## Another machine

Scan where tmux runs, build where Rex should host the sessions:

1. `tmux2rex scan --sessions X --out /tmp/x` on machine A.
2. Copy the archive to machine B at any path (`scp -r /tmp/x B:/tmp/x`).
3. On B: `tmux2rex build /tmp/x`. The panes' folders and the agent
   sessions must exist on B; copying agent session files is a separate
   step. Check first.
4. Run `tmux2rex start` on B too: its still-running checks look at the
   local machine only, so it refuses a remote `--server`.

## Things that go wrong

- **Codex "model not supported" right after resuming** in Rex: the shared
  Codex background server is older than the CLI. Check
  `codex app-server daemon version`; fix with
  `codex app-server daemon update && codex app-server daemon restart`
  (this disconnects running Codex TUIs, so ask first).
- **A program that needs macOS permissions** (dictation tools, global
  hotkeys, accessibility) worked in tmux because the terminal app had the
  permission. In Rex the program runs under Rex: grant Accessibility /
  Input Monitoring / Microphone to Rex (and its server bundle) in System
  Settings, then restart the program.
- **Copying from a Codex pane** copies to the clipboard of the machine
  Codex runs on: Option-drag to make a Rex selection, then Cmd-C.
- **Prompt never appeared** (build lists the pane): nothing was typed
  there. Rerun nothing; type the pane's command from the report by hand,
  or pass `--prompt REGEX` matching the shell prompt on the next build.
- Rex's own saved-session restore (newer builds) brings back layouts and
  folders after a Rex restart, but not running programs; tmux2rex archives
  keep the resume commands, so keep them.

## Rules

- Never send keys to, rename, or kill tmux sessions or panes.
- The archive and report contain scrollback, which may hold secrets: keep
  them local, never upload or publish them.
- Never run a queued agent command while its tmux copy is open.
- Resume agents at quiet points: resuming restores the conversation, not
  in-flight subagents or background jobs.

## rexsnap: resume agents after a Rex server restart or crash

Rex restores tabs, splits and folders after a server restart, but each pane
comes back as a fresh shell. Before a planned restart run `rexsnap save`
(read-only). Afterwards run `rexsnap restore --dry-run`, show the user what
would resume where, then `rexsnap restore`. `rexsnap restore --queue` instead
leaves each command quoted at its pane's prompt, for the user to check; a
later plain `rexsnap restore` runs the exact ones. It types each resume command only
into an idle shell, skips sessions that still run, and rebuilds a session
from the saved layout if the server lost it. A scheduled `rexsnap save` (launchd or a
systemd timer) covers crashes; restore then picks the newest snapshot from
before the server's last start. Never restart a Rex server
yourself: a restart ends every program in it, so that is the user's call.

