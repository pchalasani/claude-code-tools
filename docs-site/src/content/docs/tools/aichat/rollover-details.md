---
title: "Rollover Details"
description: >-
  How aichat rollover hands work from a full Claude Code or Codex session to a
  fresh one that links back to its parents.
---

`aichat rollover` is a command that hands work from a
Claude Code or Codex session to a fresh session, which
keeps links back to the earlier ones. This page explains
how it works, and how those links (the *lineage*) are
stored. To choose between rollover and the other ways to
continue a session, see [Resume](../resume/).

:::note[Installation]
Part of the `claude-code-tools` package.
See [Quick Start](../../../getting-started/) for
installation.
:::

## How rollover works

Rollover creates a fresh session and leaves the old ones
untouched, so the agent can still read them.
Here is the step-by-step flow:

```
  ┌─────────────────────────┐
  │  aichat resume          │  <-- User triggers
  │  or aichat search       │      rollover
  └───────────┬─────────────┘
              |
              v
  ┌────────────────────────────────────────┐
  │  1. TRACE LINEAGE                      │
  │     Follow parent_session_file         │
  │     pointers backwards                 │
  │                                        │
  │     ghi789 --> def456 --> abc123       │
  │                           (original)   │
  └────────────────────────────────────────┘
              |
              v
  ┌────────────────────────────────────────┐
  │  2. BUILD PROMPT                       │
  │     - Chronological list of all        │
  │       ancestor session files           │
  │     - Context rollover only:           │
  │       instructions to extract context  │
  └────────────────────────────────────────┘
              |
              v
  ┌────────────────────────────────────────┐
  │  3. CREATE NEW SESSION (jkl012)        │
  │     Runs headless with that prompt.    │
  │     - Quick: agent waits for you       │
  │     - Context: agent reads the old     │
  │       sessions and states where the    │
  │       work stands                      │
  └────────────────────────────────────────┘
              |
              v
  ┌────────────────────────────────────────┐
  │  4. INJECT METADATA                    │
  │     First line of jkl012.jsonl:        │
  │                                        │
  │     {                                  │
  │       "continue_metadata": {           │
  │         "parent_session_file":         │
  │           "/path/to/ghi789.jsonl",     │
  │         "parent_session_id":           │
  │           "ghi789-...",                │
  │         "continued_at":                │
  │           "2025-12-19T..."             │
  │       }                                │
  │     }                                  │
  └────────────────────────────────────────┘
              |
              v
  ┌────────────────────────────────────────┐
  │  5. RESUME INTERACTIVELY               │
  │     claude --resume jkl012             │
  │     Fresh context, full history access │
  └────────────────────────────────────────┘
```

## The result: a linked chain

After rollover, sessions form a linked list. Each
child points back to its parent
([see below](#parent-pointers)):

```
abc123.jsonl <-- def456.jsonl <-- ghi789.jsonl <-- jkl012.jsonl
(original)      (trimmed)        (rollover)       (NEW SESSION)
     |               |               |                  |
     └───────────────┴───────────────┴──────────────────┘
     Agent can read any ancestor on demand
```

The agent can follow this chain to find any prior
context, by reading the files itself or with the
`session-search` skill or the `session-searcher`
sub-agent (both available via the `aichat`
[plugin](../../../getting-started/plugins/)).

## Lineage injection

Derived sessions get up to two kinds of lineage text:

### Session lineage

A chronological listing of all ancestor sessions is
injected into the first user message of a rolled-over
or trimmed session. (The first trim of an original
session has only one ancestor, so it gets no listing.)
This gives the agent immediate visibility
into the full history chain:

- Which sessions came before
- The file path of each ancestor
- Whether each one was trimmed or rolled over

### Truncated-message pointers

When using **trim** or **smart-trim** (rather than
rollover), each truncated message carries a pointer to
its line in the parent session file. This means full
details can always be looked up if needed. For a
[paginated Codex session](../#paginated-codex-sessions)
the line counts through the whole chain of files, not
within one of them. A truncated
tool result ends like this:

```text
[...truncated - original content was 12,345 characters,
showing first 500. See line 42 of /path/to/parent.jsonl
for full content]
```

## Parent pointers

Every rolled-over session carries a `continue_metadata`
block in the first line of its JSONL file:

```json
{
  "continue_metadata": {
    "parent_session_file": "/path/to/parent.jsonl",
    "parent_session_id": "abc123-def456-...",
    "continued_at": "2025-12-19T14:30:00Z"
  }
}
```

A trimmed session carries a `trim_metadata` block
instead, whose `parent_file` field names the parent.

This metadata is used by:

- `aichat lineage` to trace the full chain
- `aichat find-original` to find the root session
- `aichat find-derived` to find sessions trimmed from a
  given one (it does not list rollovers)
- The search index to understand session relationships

## Quick vs. context rollover

There are two rollover modes. `aichat rollover` with no
options opens a menu where you pick one. The options
below skip that menu, though you may still be asked
which agent should take over.

### Quick rollover

```bash
aichat rollover abc123 --quick
```

Injects lineage pointers only. The new session starts
immediately with a fresh context window. The user can
then instruct the agent to pull specific context from
ancestor sessions as needed.

:::tip
Quick rollover is the most commonly used mode. It
starts fast and you retain full control over what
context the agent retrieves.
:::

### Context rollover

```bash
aichat rollover abc123  # then pick Resume with Context Recovery
```

The new session first runs headless: its agent uses
sub-agents to read the earlier sessions and states what
was being worked on and where it stands. The session then
opens interactively with that context already in it.

You can customize what gets extracted. This starts a
context rollover directly:

```bash
aichat rollover abc123 \
  -p "Focus on the database migration changes"
```

## Viewing lineage

Use `aichat lineage` to inspect the chain for any
session:

```bash
# Show lineage for a specific session
aichat lineage abc123-def456

# Show lineage for the latest session
aichat lineage

# Get lineage as JSON (for scripts)
aichat lineage abc123 --json
```
