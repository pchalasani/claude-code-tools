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
import subprocess

from tmux2rex.build import Rex, pending_command, quote
from tmux2rex.procs import ProcessTable


def still_running(e: dict, procs: ProcessTable) -> int | None:
    """Pid of a process that is still doing this pane's work, if any."""
    if e.get("session_id"):
        needle = e["session_id"]
    elif e.get("from_scrollback") and e.get("resume"):
        needle = e["resume"].split()[-1].strip("'\"")  # the session name or id
    elif e.get("processes"):
        return next((p for p, c in procs.cmd.items() if c == e["processes"][0]), None)
    else:
        return None
    for pid, line in procs.cmd.items():
        if needle in line.split() or (len(needle) > 20 and needle in line):
            if "tmux2rex" not in line:
                return pid
    return None


def _squash(text: str) -> str:
    """Text without whitespace, so a command wrapped across lines matches."""
    return "".join(text.split())


def find_blocks(tails: dict[str, str], cmd: str) -> list[str]:
    """Blocks whose last lines (squashed) hold ``cmd``, quoted, at a prompt."""
    q = _squash(quote(cmd))
    return [b for b, t in tails.items() if q in t]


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
) -> dict:
    """Run the queued commands of one rebuilt session.

    Args:
        entries: The archive's pane entries for this tmux session.
        session: Rex session name (the tmux session's name).
        only: Run only commands containing one of these strings; all if empty.
        server: Rex server (``rex -S``).
        dry_run: Report what would run, run nothing.
        rex_bin: The rex executable.

    Returns:
        ``{"ran": True, "started": [...], "skipped": [...]}``; each skipped
        item says why.
    """
    rex = Rex(server=server, rex=rex_bin)
    tails = {
        b: _squash("\n".join((rex.capture(session, b) or "").splitlines()[-8:]))
        for b in session_blocks(rex, session)
    }
    procs = ProcessTable.read()
    started, skipped = [], []
    for e in entries:
        cmd = pending_command(e)
        if not cmd or cmd.startswith("#"):
            continue
        if only and not any(o in cmd for o in only):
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
        pid = still_running(e, procs)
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
