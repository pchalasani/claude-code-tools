# Plugin Changelog

## 2026-12-22

### safety-hooks 1.16.1

- fix: with Git 2.56, whose `-h` exits 0 instead of 129, every `git restore`
  and `git clean` was refused, even `git restore --staged`

### safety-hooks 1.16.0

The version had not been raised since 1.15.2, so none of these changes
reached installed plugins until now.

- feat: block Git commands that discard uncommitted work: `git reset --hard`,
  `git clean` without a dry run, and `git restore` or `git checkout --` over
  edited files. Restoring a deleted or unchanged file from the index is
  allowed (#268)
- fix: the uncommitted-changes warning no longer suggests `git restore` (#311)
- fix: `rm` is found behind wrappers such as `sudo` and `env` (#249)
- fix: fewer false alarms when a quoted search or heredoc text only mentions a
  guarded command (#198, #248)
- fix: tool names are compared case-insensitively (#197)
- fix: the hooks run on Python 3.9 (#259)

## 2026-10-12

### dynamic-workflow 0.2.3

- fix: the github-wake skill now matches the released CLI (issue #224)
  - Codex replies arrive through Codex's native `codex queue`; the
    `codex-dynamic` requirement is gone
  - documents `--codex-home` and account-directory discovery, and that a
    reply reaches a busy session when its current turn ends

## 2026-08-23

### safety-hooks 1.15.2

- fix: env-file guard no longer blocks ordinary globs (issue #178)
  - `find . -name '*.ts'`, `grep --include='*.py'`, `rg -g '*.rs'`, and
    `find . -path '*/dist/*'` were denied because a bare `*` was allowed
    to spell out the literal `.env`; a glob now names a dotenv only when
    literal text or non-`*` wildcards help spell the `.env` core
  - mixed spellings (`*env`, `*nv`, `*[e]nv`, `*e?v`) still block;
    `*.local` is a documented accepted trade-off
  - `find` negation (`! -path X`, `-not -name X`) is now honoured as an
    exclusion, with fail-closed handling for double negation,
    disjunctions (`-o`/`-or`/`,`), and `!` operands of
    `-printf`/`-fprintf`
  - reported in issue #178 by @tudorsss

## 2026-08-20

### safety-hooks 1.15.1

- fix: block pathspecs that stage the repository root by another name
  - `git add ./`, `git add :/`, `git add :(top)`, `git add ""`, and absolute
    paths containing the working directory all stage what the blocked
    `git add .` stages, and are now blocked with it
  - paths below the root (`sub/`, `./sub`, `:/sub`, `:(top)sub`) and
    exclusions (`:!file`) are unaffected
  - reported by the Codex reviewer on PR #174

## 2026-08-20

### safety-hooks 1.15.0

- feat: `CCTOOLS_ALLOW_GIT=1` allows `git commit` in every session
  - the session-scoped `/tmp` allow flag no longer has to survive for commits
    to work, which it did not: macOS reaps `/tmp` after a few days, so a
    long-lived session started prompting again partway through its life
  - `>allow-git off` writes a session-scoped deny flag that overrides the
    environment variable, so one session can opt back into prompts
  - `>allow-git status` reports which of the three is in effect
- change: `git add` of explicitly named paths never asks for approval
  - blanket staging (`git add -A`, `git add .`, `git add *`) stays blocked,
    including behind `env -C`, `env -S`, and `GIT_DIR=` prefixes
  - `git add --pathspec-from-file` still asks, since the hook cannot read the
    path list it would stage
  - `>allow-git staging` is gone; staging is no longer gated

## 2026-07-16

### dynamic-workflow 0.2.1

- fix: document automatic `codex-dynamic` server-generation rollover
  - plugin and Codex upgrades no longer require a forced shared-server restart
  - existing sessions and callbacks remain connected to their original server

## 2026-07-13

### dynamic-workflow 0.2.0

- feat: add opt-in completion callbacks to the originating Codex thread
  - connect through Codex's supported shared app-server Unix socket
  - start a turn when the thread is idle or steer the active turn
  - confirm delivery with a stable client message ID before recording success
  - retry socket outages within a hard deadline without changing run status
  - expose callback state in `status --json` and support manual retry
  - keep the runtime dependency-free and require no MCP server

## 2026-07-12

### dynamic-workflow

- feat: add a Codex plugin for durable JavaScript agent workflows
  - direct `codex exec --json` workers with no MCP dependency
  - bounded fan-out, structured output, retries, and ordered results
  - durable cache, pause, resume, cancel, status, logs, and detached runs
  - restricted workflow context and read-only worker sandbox by default
  - explicit persisted authorization gate for write-capable sandboxes
  - supervisor deadlines and forced cancellation for runaway JavaScript
  - process-group cleanup and in-flight worker draining before terminal state
  - persisted engine ownership and split-brain-safe orphan recovery
  - process-start identity checks before signaling persisted process IDs
  - active worker cleanup after an unexpected engine crash
  - durable worker registration before prompt delivery
  - recoverable nonterminal state when cleanup cannot be confirmed
  - process-group draining after normal, failed, or canceled worker exits
  - conservative agent, retry, pipeline, prompt, and result limits
  - non-retryable context diagnostics and executed-source snapshots

## 2026-02-15

### safety-hooks

- feat: add `>allow-git` trigger to toggle staging/commit
  approval per session
  - `>allow-git` allows both staging modified files and commits
  - `>allow-git staging` / `>allow-git commit` for granular control
  - `>allow-git off` restores approval prompts
  - `>allow-git status` shows current state
  - Session-scoped via `session_id` from hook JSON input
  - Dangerous operations (`git add -A`, `git add .`,
    `git checkout --force`) remain always blocked
  - Implemented as a `UserPromptSubmit` hook (no race conditions)

## 2026-02-11

### aichat, voice, safety-hooks

- fix: use `if/then/else/fi` bash wrapper for all hook commands
  - Only missing hook files fail open (approve); runtime errors
    still propagate (fail closed)
  - Prevents silent safety bypass when python3 crashes
  - Addresses Codex review on PR #55

## 2026-02-04

### safety-hooks

- feat: enhanced rm_block_hook security - detect rm in pipes, backgrounds, and subshells
  - Enhanced `extract_subcommands()`: split on all operators (&&, ||, ;, |, &)
  - New `extract_subshell_commands()`: detects commands in $() and backticks
  - New `extract_all_commands()`: recursive extraction including nested subshells
  - 57 new tests covering all bypass attempts
- Credit to @fizz for the original fix for pipe/background operator bypass

## 2026-01-24

### voice

- feat: add `/voice:speak prompt <text>` to set custom voice summary instruction
- fix: add 100-word hard limit on summaries to prevent verbose output
- fix: restore TTS-friendly instruction (avoid file paths, UUIDs, hashes in spoken output)

## 2026-01-22

### voice

- feat: replace blocking stop hook with auto-summarizing approach
  - No more "Stop hook error" display - hook approves immediately
  - Uses headless Claude (Opus) to generate voice summaries
  - Concurrent text + audio via systemMessage and background TTS
- refactor: simplify voice summary prompt to intuitive framing
  - Removed 7 prescriptive rules, replaced with natural instruction
  - Better tone matching - mirrors user's casual/colorful language
  - Enforces 1-2 sentence max, never longer than original message
- fix: defensive bash wrapper - approves instead of blocking if hook file missing

### aichat

- fix: add defensive coding guardrails to UserPromptSubmit hook
  - Try/except wrapper - any exception silently passes through
  - Strict type checking - prompt must be non-empty string
  - Stricter pattern matching - exact match or followed by space
  - Case-insensitive comparison
- fix: defensive bash wrapper - approves instead of blocking if hook file missing

### tmux-cli

- docs: document `execute` as CLI command (was incorrectly listed as Python API only)
  - `tmux-cli execute "cmd" --pane=2` returns JSON with output and exit_code

## 2026-01-19

### voice

- feat: smarter interrupt handling with state tracking
  - User interrupts now trigger immediate re-prompting (not 30s cooldown)
  - Tracks `-running` (with PID), `-done`, and `-failed` states
  - Distinguishes user interrupts (should retry) from TTS failures (give up)
- fix: use session-aware flag files (SESSION_ID) to avoid cross-session conflicts
- fix: queue audio playback with mkdir lock to prevent overlapping voices
- fix: robust PID-based locking prevents hangs after interrupted playback
- refactor: stop hook directly instructs agent with explicit script path instead
  of relying on PostToolUse hooks (avoids race conditions)
- refactor: say script handles session tracking directly via `--session` flag

### tmux-cli

- feat: add `execute()` method for reliable exit code extraction (#42)
  - Returns `{"output": str, "exit_code": int}` for shell commands
  - Uses unique markers to capture command boundaries and exit status
  - 30-second default timeout (configurable), returns `exit_code=-1` on timeout
- feat: progressive expansion polling for scrollback capture
  - Starts with 100 lines, expands to [500, 2000, unlimited] if markers scroll off
- fix: marker parsing now finds echoed output instead of typed command text
- docs: add `execute()` documentation to tmux-cli-instructions.md

Credit to @ryancnelson for the original execute() proposal and implementation approach.

## 2026-01-18

### voice

- feat: add streaming audio playback for lower latency
- fix: add 30-second cooldown to stop hook to prevent API error loops caused by
  thinking block retry issues
- fix: prevent infinite loop in stop hook by tracking block attempts
