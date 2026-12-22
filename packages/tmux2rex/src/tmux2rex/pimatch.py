"""Find the Pi session a pane shows.

Pi publishes no session id, holds no session file open, and hides its
arguments (it renames its process to ``pi``). The pane's screen shows the
session's messages, which are matched against the session files of the
pane's folder; Pi's title (``π - <name> - <folder>``) decides when the
screen says nothing. Anything else is an error, never a guess.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from tmux2rex import codexmatch

HOME = Path.home() / ".pi" / "agent"


def session_info(path: Path) -> dict | None:
    """Id, folder and name of a Pi session file; None if it is not one."""
    head: dict = {}
    name = None
    try:
        with path.open("rb") as fh:
            for raw in fh:
                if head and b'"session_info"' not in raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if not head:
                    if rec.get("type") != "session" or not rec.get("id"):
                        return None
                    head = rec
                elif rec.get("type") == "session_info":
                    name = (rec.get("name") or "").strip() or None
    except OSError:
        return None
    if not head:
        return None
    return {
        "session_id": head["id"],
        "cwd": head.get("cwd") or "",
        "name": name,
        "rollout": str(path),
    }


def folder_sessions(cwd: str, home: Path) -> list[dict]:
    """The saved Pi sessions of folder ``cwd``."""
    if not cwd:
        return []
    real = os.path.realpath(cwd)
    slug = "--" + re.sub(r"[/\\:]", "-", real.lstrip("/")) + "--"
    found = map(session_info, sorted((home / "sessions" / slug).glob("*.jsonl")))
    # Different folders can share a slug (a/b and a-b): check the header.
    return [s for s in found if s and os.path.realpath(s["cwd"]) == real]


def by_title(title: str | None, cwd: str, sessions: list[dict]) -> list[dict]:
    """The sessions whose name is the one in the pane's title."""
    want = {
        f"π - {s['name']} - {Path(p).name}": s["name"]
        for s in sessions
        if s["name"]
        for p in (cwd, s["cwd"])
    }
    name = want.get(title or "")
    return [s for s in sessions if name and s["name"] == name]


def assign_sessions(entries: list[dict], home: Path | None = None) -> None:
    """Give each Pi entry its session, or an ``error`` saying why not.

    Args:
        entries: Pane entries; Pi ones need ``pane_current_path`` and
            ``screen`` (and ``title`` if Pi set it).
        home: Pi's agent folder; the default one when None.
    """
    home = home or HOME
    picks = []
    for e in entries:
        if e.get("agent") != "pi" or e.get("session_id"):
            continue
        sessions = folder_sessions(e["pane_current_path"], home)
        screen = e.get("screen") or []
        best = codexmatch.best_by_text(screen, sessions)
        named = by_title(e.get("title"), e["pane_current_path"], sessions)
        if best:
            picks.append((e, best[0], "screen shows this session's messages"))
        elif codexmatch.screen_unclear(screen, sessions):
            e["error"] = "its screen matches more than one Pi session"
        elif len(named) == 1:
            picks.append((e, named[0], "session name in pane title"))
        else:
            e["error"] = "no saved Pi session matches its screen or title"
    ids = [s["session_id"] for _, s, _ in picks]
    for e, s, how in picks:
        if ids.count(s["session_id"]) > 1:
            e["error"] = "two panes show the same Pi session"
            continue
        e.update(
            session_id=s["session_id"],
            agent_home=str(home),
            agent_cwd=s["cwd"],
            name=s["name"],
            match=how,
        )
