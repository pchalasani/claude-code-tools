"""``tmux2rex start``: run queued commands in a rebuilt Rex session.

``build`` records, per pane, the block it typed into and that block's last
line right after typing. A command is run only in that block and only if
the line is still exactly as left (digits aside, for clocks), so a queued
command that was edited, commented out, submitted or cancelled is never
run, and nothing runs twice. Before running one, the machine's processes are
checked: a session that is still open in tmux (same session id, same name,
or for a program the same command line) is skipped, because two copies of
one agent session conflict.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from tmux2rex.agents import claude_homes, classify
from tmux2rex.build import (
    Rex,
    exact_command,
    last_line,
    pending_command,
    quote,
    record_name,
)
from tmux2rex.config import Config
from tmux2rex.procs import ProcessTable, working_dirs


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


def _codex_rollouts(ref: str, cfg: Config) -> list[str]:
    """Rollout files of Codex session ``ref`` in any Codex home."""
    if not re.fullmatch(r"[0-9a-f-]{8,}", ref):
        return []
    home = Path.home()
    homes = [home / ".codex", *home.glob(".codex-*")]
    homes += [Path(h) for h in cfg.accounts if ".codex" in Path(h).name]
    if os.environ.get("CODEX_HOME"):
        homes.append(Path(os.environ["CODEX_HOME"]).expanduser())
    return [
        str(f)
        for h in homes
        for f in (h / "sessions").glob(f"*/*/*/rollout-*{ref}*.jsonl")
    ]


def _holders(path: str) -> list[int]:
    """Pids that hold ``path`` open (lsof); empty if none or unknown."""
    r = subprocess.run(["lsof", "-t", path], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split() if x.isdigit()]


def _session_ref(e: dict) -> str | None:
    """The agent session a pane's command resumes (id or name), if any."""
    if e.get("session_id"):
        return e["session_id"]
    if e.get("from_scrollback") and e.get("resume"):
        return shlex.split(e["resume"])[-1]
    return None


def _session_refs(e: dict) -> set[str]:
    """Every name the pane's session goes by (id, and name if known)."""
    refs = {
        r for r in (_session_ref(e), e.get("name") if e.get("agent") else None) if r
    }
    return refs


def still_running(
    e: dict,
    procs: ProcessTable,
    claude_pids: dict[str, list[int]] | None = None,
    cfg: Config | None = None,
) -> int | None:
    """Pid of a process that is still doing this pane's work, if any.

    Checks, in order: the original agent process (same pid, same command
    line); a live Claude session record for the same id or name; a process
    holding the Codex rollout open; any process whose arguments name the
    session; for programs, the same command line.
    """
    claude_pids = claude_pids or {}
    cfg = cfg or Config()
    pid = e.get("agent_pid")
    if pid and pid in procs.cmd and procs.cmd[pid] == e.get("agent_cmdline"):
        return pid
    ref = _session_ref(e)
    if ref:
        if claude_pids.get(ref):
            return claude_pids[ref][0]
        rollouts = [e["rollout"]] if e.get("rollout") else _codex_rollouts(ref, cfg)
        for rollout in rollouts:
            holders = [p for p in _holders(rollout) if p != os.getpid()]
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


def pi_in_folder(e: dict, procs: ProcessTable) -> int | None:
    """Pid of a Pi process in the folder of this pane's Pi session, if any.

    Pi hides which session it runs, so any Pi there may be this one, opened
    by hand. ``procs`` must be from before this run started anything, or a
    session it resumed in the same folder would count.
    """
    if e.get("agent") != "pi" or not e.get("session_id"):
        return None
    pids = [p for p, line in procs.cmd.items() if classify(line) == "pi"]
    real = os.path.realpath(e["agent_cwd"])
    dirs = working_dirs(pids)
    return next((p for p, d in dirs.items() if os.path.realpath(d) == real), None)


def _norm(text: str) -> str:
    """Prompt text with digits blanked (clocks, timers change) and trimmed."""
    return re.sub(r"\d", "0", text).strip()


def still_pending(typed_line: str, current: str, cmd: str) -> bool:
    """True if a block still shows exactly the line ``build`` left there.

    ``typed_line`` is the block's last line right after build typed the
    quoted command; ``current`` is its last line now. The quoted command
    must be unchanged character for character; the prompt around it may
    differ only in digits (a clock). Any edit, a ``#`` put in front, a
    submission or Ctrl-C therefore stops it from counting.
    """
    q = quote(cmd)
    if q not in typed_line or q not in current:
        return False
    t_pre, _, t_post = typed_line.rpartition(q)
    c_pre, _, c_post = current.rpartition(q)
    return _norm(t_pre) == _norm(c_pre) and _norm(t_post) == _norm(c_post)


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
    archive: Path | None = None,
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
        archive: The archive (holds what build typed where).

    Returns:
        ``{"ran": True, "started": [...], "skipped": [...]}``; each skipped
        item says why.
    """
    # rex itself falls back to $REX_SERVER, so the same rule applies to it.
    target = server or os.environ.get("REX_SERVER")
    if target and not target.startswith("unix://"):
        raise RuntimeError(
            "start checks for still-running copies on this machine only: run it on "
            "the machine whose Rex server holds the session (without --server)"
        )
    rex = Rex(server=server, rex=rex_bin)
    archive = archive or Path(".")
    record = archive / record_name(session)
    if not record.is_file():
        raise RuntimeError(
            f"{record.name} not found: run tmux2rex build with this archive"
        )
    built = json.loads(record.read_text())["panes"]
    live = set(session_blocks(rex, session))
    procs = ProcessTable.read()
    claude_pids = _claude_record_pids(cfg or Config(), procs)
    started, skipped = [], []
    launched: set[str] = set()  # sessions started by this run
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
        rec = built.get(e["key"])
        if not rec or rec["command"] != cmd or rec["block"] not in live:
            skipped.append(
                {
                    "pane": e["key"],
                    "command": cmd,
                    "why": "not queued by the last build of this archive",
                }
            )
            continue
        block = rec["block"]
        if not still_pending(rec["line"], last_line(rex, session, block), cmd):
            skipped.append(
                {
                    "pane": e["key"],
                    "command": cmd,
                    "why": "no longer waiting untouched at its prompt "
                    "(started, edited or cancelled)",
                }
            )
            continue
        where = [block]
        refs = _session_refs(e)
        if refs & launched:
            skipped.append(
                {
                    "pane": e["key"],
                    "command": cmd,
                    "why": "the same session was just started in another pane",
                }
            )
            continue
        pid = still_running(e, procs, claude_pids, cfg) or pi_in_folder(e, procs)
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
            # Ctrl-E moves to the end of the line and Ctrl-U clears all of it
            # (bash's Ctrl-U only clears what is left of the cursor).
            rex("send", "-s", session, "-b", where[0], "\x05\x15" + cmd + "\r")
        started.append({"pane": e["key"], "command": cmd, "block": where[0]})
        launched |= refs
    return {"ran": True, "dry_run": dry_run, "started": started, "skipped": skipped}
