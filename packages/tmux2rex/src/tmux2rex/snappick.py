"""Choosing a snapshot: a numbered list without repeats, and short names.

A scheduled save every 10 minutes writes the same snapshot again and again,
so saves in a row that record the same agents in the same panes, on the same
server run, are shown as one entry with a time range. Entries are numbered
newest first; ``resolve`` takes such a number, a piece of a snapshot's file
name (``1221-1857``), or a path.
"""

from __future__ import annotations

import json
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from tmux2rex import rexsnap
from tmux2rex.build import Rex
from tmux2rex.rexsnap import latest, server_info

SHOWN = 5  # entries the restore menu offers


@dataclass
class Entry:
    """Snapshots in a row that record the same thing.

    Attributes:
        paths: The snapshot files, oldest first.
        first: When the oldest was saved (the snapshot's ``created``).
        last: When the newest was saved.
        sessions: Rex sessions recorded.
        agents: Panes that had a Claude Code or Codex agent.
        resumable: Panes (agents or programs) whose exact command is known,
            so restore runs it.
        by_hand: Panes with a command or note that must be run by hand.
        before_restart: Saved by an earlier run of the server than this one.
        default: Holds the snapshot a plain ``rexsnap restore`` uses.
    """

    paths: list[Path] = field(default_factory=list)
    first: str = ""
    last: str = ""
    sessions: int = 0
    agents: int = 0
    resumable: int = 0
    by_hand: int = 0
    before_restart: bool = False
    default: bool = False

    @property
    def path(self) -> Path:
        """The newest snapshot of the entry (all record the same)."""
        return self.paths[-1]


def _blocks(snap: dict) -> list[dict]:
    return [b for s in snap.get("sessions", []) for b in s.get("blocks", [])]


def _fingerprint(snap: dict) -> str:
    """What a restore of ``snap`` would do, layouts included; equal ones are
    repeats."""
    return json.dumps(
        [
            snap.get("instance"),
            [
                [
                    s.get("session_id"),
                    s.get("label"),
                    s.get("windows"),
                    [
                        [b.get(k) for k in ("block_id", "window_id", "label",
                                            "pane_current_path", "command", "exact")]
                        for b in s.get("blocks", [])
                    ],
                ]
                for s in snap.get("sessions", [])
            ],
        ],
        sort_keys=True,
    )


def entries(rex: Rex) -> list[Entry]:
    """This server's snapshots, repeats merged, newest first.

    Raises:
        RuntimeError: If there are none (from ``latest``).
    """
    where, inst = server_info(rex)
    default = latest(rex)
    out: list[Entry] = []
    prev = None
    for path in sorted(rexsnap.STATE_DIR.glob("snap-*.json")):
        try:
            snap = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if snap.get("host") != socket.gethostname() or snap.get("server") != where:
            continue
        fp = _fingerprint(snap)
        if fp != prev:
            blocks = _blocks(snap)
            out.append(
                Entry(
                    first=snap.get("created", ""),
                    sessions=len(snap.get("sessions", [])),
                    agents=sum(1 for b in blocks if b.get("agent")),
                    resumable=sum(1 for b in blocks if b.get("exact")),
                    by_hand=sum(
                        1 for b in blocks if b.get("command") and not b.get("exact")
                    ),
                    before_restart=bool(snap.get("instance"))
                    and snap.get("instance") != inst,
                )
            )
            prev = fp
        e = out[-1]
        e.paths.append(path)
        e.last = snap.get("created", "")
        e.default = e.default or path == default
    return out[::-1]


def resolve(rex: Rex, ref: str) -> Path:
    """The snapshot ``ref`` names: a path, a number from ``rexsnap list``, or
    a piece of one snapshot's file name, such as ``1221-1857``.

    Raises:
        RuntimeError: If ``ref`` names no snapshot, or more than one.
    """
    if not ref.isdigit() and Path(ref).expanduser().is_file():
        return Path(ref).expanduser()
    found = entries(rex)
    if ref.isdigit():  # a number from the list, even if a file has that name
        n = int(ref)
        if not 1 <= n <= len(found):
            raise RuntimeError(
                f"no snapshot {n}: rexsnap list shows 1 to {len(found)}"
            )
        return found[n - 1].path
    hits = [p for e in found for p in e.paths if ref in p.name]
    if not hits:
        raise RuntimeError(f"no snapshot of this server matches {ref!r}")
    if len(hits) > 1:
        names = ", ".join(p.name for p in hits[:4])
        raise RuntimeError(
            f"{len(hits)} snapshots match {ref!r} ({names}...): be more exact"
        )
    return hits[0]


def _when(created: str) -> str:
    try:
        saved = time.strptime(created, "%Y-%m-%dT%H:%M:%S%z")
        return time.strftime("%b %d %H:%M", saved)
    except ValueError:
        return created or "?"


def table(rows: list[tuple[int, Entry]]) -> list[str]:
    """Numbered entries as lines; ``*`` marks what a plain restore uses."""
    head = "saved" + " " * 27 + "sessions  agents  resumable  by hand"
    out = ["    #  " + head]
    for i, e in rows:
        when = _when(e.first)
        if len(e.paths) > 1:
            end = _when(e.last)
            # The time alone when both saves fall on the same day.
            when += "-" + (end[-5:] if end[:6] == when[:6] else end)
            when += f" ({len(e.paths)} saves)"
        note = "before restart" if e.before_restart else "this server run"
        out.append(
            f"  {'*' if e.default else ' '} {i:>2}  {when:<31} {e.sessions:>8}"
            f"  {e.agents:>6}  {e.resumable:>9}  {e.by_hand:>7}  {note}"
        )
    return out


def choose(rex: Rex, inp: TextIO, out: TextIO, shown: int = SHOWN) -> Path | None:
    """Ask which of the newest ``shown`` entries to restore.

    Args:
        rex: This machine's Rex server.
        inp: Where the answer is read (the terminal).
        out: Where the menu is written.
        shown: How many entries to offer.

    Returns:
        The chosen snapshot, or None if the user quit.
    """
    # Numbered as in ``rexsnap list``; the one a plain restore uses is always
    # offered, however old.
    offer = {i: e for i, e in enumerate(entries(rex), 1) if i <= shown or e.default}
    pick = next(i for i, e in offer.items() if e.default)
    out.write("\n".join(table(list(offer.items()))) + "\n")
    out.write(f"restore which? [Enter = {pick}, q = quit] ")
    out.flush()
    answer = inp.readline().strip().lower()
    if answer in ("q", "quit"):
        return None
    if not answer:
        return offer[pick].path
    if answer.isdigit() and int(answer) in offer:
        return offer[int(answer)].path
    raise RuntimeError(f"not one of the choices: {answer!r}")
