"""``tmux2rex start``: run queued commands in a rebuilt Rex session.

A queued command is found by its exact quoted text at the end of a block,
so it is only ever run where ``build`` typed it, and only once (afterwards
the quotes are gone). Before running one, the machine's processes are
checked: a session that is still open in tmux (same session id, same name,
or for a program the same command line) is skipped, because two copies of
one agent session conflict.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess

from tmux2rex.agents import claude_homes, classify
from tmux2rex.build import Rex, exact_command, pending_command, quote
from tmux2rex.config import Config
from tmux2rex.procs import ProcessTable

# Room for a right-hand prompt (clock, git state) after the queued command.
RPROMPT_MAX = 48


def _claude_record_pids(cfg: Config, procs: ProcessTable) -> dict[str, list[int]]:
    """Live Claude processes by session id and by session name."""
    out: dict[str, list[int]] = {}
    for home in claude_homes(cfg):
        for rec in (home / "sessions").glob("*.json"):
            if not rec.stem.isdigit() or int(rec.stem) not in procs.cmd:
                continue
            if classify(procs.cmd[int(rec.stem)]) != "claude":
                continue
            try:
                data, _ = json.JSONDecoder().raw_decode(rec.read_text())
            except (OSError, ValueError):
                continue
            for k in ("sessionId", "name"):
                if data.get(k):
                    out.setdefault(str(data[k]), []).append(int(rec.stem))
    return out


def _holders(path: str) -> list[int]:
    """Pids that hold ``path`` open (lsof); empty if none or unknown."""
    r = subprocess.run(["lsof", "-t", path], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split() if x.isdigit()]


def still_running(
    e: dict, procs: ProcessTable, claude_pids: dict[str, list[int]] | None = None
) -> int | None:
    """Pid of a process that is still doing this pane's work, if any.

    Checks, in order: the original agent process (same pid, same command
    line); a live Claude session record for the same id or name; a process
    holding the Codex rollout open; any process whose arguments name the
    session; for programs, the same command line.
    """
    claude_pids = claude_pids or {}
    pid = e.get("agent_pid")
    if pid and pid in procs.cmd and procs.cmd[pid] == e.get("agent_cmdline"):
        return pid
    ref = e.get("session_id")
    if not ref and e.get("from_scrollback") and e.get("resume"):
        ref = shlex.split(e["resume"])[-1]  # the session name or id
    if ref:
        if claude_pids.get(ref):
            return claude_pids[ref][0]
        if e.get("rollout"):
            holders = [p for p in _holders(e["rollout"]) if p != os.getpid()]
            if holders:
                return holders[0]
        for p, line in procs.cmd.items():
            if ref in line.split() or (len(ref) > 20 and ref in line):
                if "tmux2rex" not in line:
                    return p
        return None
    if e.get("processes"):
        return next((p for p, c in procs.cmd.items() if c == e["processes"][0]), None)
    return None


def _last_line(rex: Rex, session: str, block: str) -> str:
    """A block's last non-blank line, soft-wrapped lines joined."""
    r = subprocess.run(
        rex.argv("capture", "-s", session, "-b", block, "--trim", "--unwrap"),
        capture_output=True,
        text=True,
    )
    lines = [x for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
    return lines[-1] if lines else ""


def find_blocks(tails: dict[str, str], cmd: str) -> list[str]:
    """Blocks where ``cmd``, quoted, is still the pending input at the prompt.

    ``tails`` holds each block's last non-blank line, with soft-wrapped
    lines joined. The quoted command must be on that line and end it, give
    or take a right-hand prompt set apart by spaces: a submitted, cancelled
    (Ctrl-C) or edited line no longer counts, because the shell has moved
    to a new line or the text changed.
    """
    q = quote(cmd)
    found = []
    for b, line in tails.items():
        i = line.rfind(q)
        if i < 0:
            continue
        rest = line[i + len(q) :]
        # Nothing follows, or a right-hand prompt does, set apart by spaces.
        # Text typed onto the line follows directly (or one space later).
        if not rest.strip() or (
            rest.startswith("  ")
            and len(rest.strip()) <= RPROMPT_MAX
            and "'" not in rest
        ):
            found.append(b)
    return found


def session_blocks(rex: Rex, session: str) -> list[str]:
    """Block ids of a Rex session.

    Raises:
        RuntimeError: If the session does not exist.
    """
    r = subprocess.run(
        rex.argv("block", "ls", "-s", session, "--json"), capture_output=True, text=True
    )
    if r.returncode:
        raise RuntimeError(f"no Rex session {session!r}: {r.stderr.strip()}")
    return [b["block_id"] for b in json.loads(r.stdout)["blocks"]]


def start(
    entries: list[dict],
    session: str,
    only: list[str],
    server: str | None,
    dry_run: bool,
    rex_bin: str = "rex",
    cfg: Config | None = None,
) -> dict:
    """Run the queued commands of one rebuilt session.

    Args:
        entries: The archive's pane entries for this tmux session.
        session: Rex session name (the tmux session's name).
        only: Run only commands containing one of these strings; all if empty.
        server: Rex server (``rex -S``).
        dry_run: Report what would run, run nothing.
        rex_bin: The rex executable.
        cfg: Settings (for the Claude homes to check); defaults if None.

    Returns:
        ``{"ran": True, "started": [...], "skipped": [...]}``; each skipped
        item says why.
    """
    rex = Rex(server=server, rex=rex_bin)
    tails = {b: _last_line(rex, session, b) for b in session_blocks(rex, session)}
    procs = ProcessTable.read()
    claude_pids = _claude_record_pids(cfg or Config(), procs)
    started, skipped = [], []
    for e in entries:
        cmd = pending_command(e)
        if not cmd or cmd.startswith("#"):
            continue
        if only and not any(o in cmd for o in only):
            continue
        if "\n" in cmd:
            skipped.append(
                {
                    "pane": e["key"],
                    "command": cmd,
                    "why": "multi-line command; check it and run it by hand",
                }
            )
            continue
        if not exact_command(e):
            skipped.append(
                {
                    "pane": e["key"],
                    "command": cmd,
                    "why": "its exact arguments are unknown; check it and "
                    "run it by hand",
                }
            )
            continue
        where = find_blocks(tails, cmd)
        if len(where) != 1:
            why = (
                "not waiting at any prompt (already started, or edited)"
                if not where
                else f"queued in {len(where)} blocks"
            )
            skipped.append({"pane": e["key"], "command": cmd, "why": why})
            continue
        pid = still_running(e, procs, claude_pids)
        if pid:
            skipped.append(
                {
                    "pane": e["key"],
                    "command": cmd,
                    "why": f"still running (pid {pid}); exit that copy first",
                }
            )
            continue
        if not dry_run:
            # Ctrl-U clears the quoted line, then the real command runs.
            rex("send", "-s", session, "-b", where[0], "\x15" + cmd + "\r")
        started.append({"pane": e["key"], "command": cmd, "block": where[0]})
    return {"ran": True, "dry_run": dry_run, "started": started, "skipped": skipped}
