"""Find the Pi session a pane shows.

Pi publishes no session id, holds no session file open, and hides its
arguments (it renames its process to ``pi``). The pane's screen shows the
session's messages, which are matched against the session files of the
pane's folder. Anything else is an error, never a guess: Pi's title does not
count, since a new session is not saved until its first reply and an older
one can have the same name.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from tmux2rex import codexmatch

HOME = Path.home() / ".pi" / "agent"
# A border of the input box, plain or with a label such as "↑ 3 more" in it.
_RULE = re.compile(r"^\s*─{3}(.*─{3})?─*\s*$")
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def session_info(path: Path) -> dict | None:
    """Id, folder and name of a Pi session file; None if it is not one.

    Also None for an id the user made up (``--session-id review``): it is
    not unique across folders and could be any word of a command line.
    """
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
                    if rec.get("type") != "session" or not _UUID.fullmatch(
                        str(rec.get("id"))
                    ):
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


def conversation(screen: list[str]) -> list[str]:
    """The screen without Pi's input box and footer: a draft typed there is
    not part of the session yet. Rules as wide as the pane enclose the box,
    the last two shown; a shorter one is part of the draft. Without
    both, a draft cannot be told from the session, so nothing counts."""
    rules = [i for i, row in enumerate(screen) if _RULE.match(row)]
    width = len(screen[rules[-1]].rstrip()) if rules else 0
    rules = [i for i in rules if len(screen[i].rstrip()) == width]
    return screen[: rules[-2]] if len(rules) > 1 else []


def assign_sessions(entries: list[dict], home: Path | None = None) -> None:
    """Give each Pi entry its session, or an ``error`` saying why not.

    Args:
        entries: Pane entries; Pi ones need ``pane_current_path`` and
            ``screen``.
        home: Pi's agent folder; the default one when None.
    """
    home = home or HOME
    picks = []
    for e in entries:
        if e.get("agent") != "pi" or e.get("session_id"):
            continue
        sessions = folder_sessions(e["pane_current_path"], home)
        screen = conversation(e.get("screen") or [])
        best = codexmatch.best_by_text(screen, sessions)
        if best:
            picks.append((e, best[0]))
        elif codexmatch.screen_unclear(screen, sessions):
            e["error"] = "its screen matches more than one Pi session"
        else:
            e["error"] = "no saved Pi session matches its screen"
    ids = [s["session_id"] for _, s in picks]
    for e, s in picks:
        if ids.count(s["session_id"]) > 1:
            e["error"] = "two panes show the same Pi session"
            continue
        e.update(
            session_id=s["session_id"],
            agent_home=str(home),
            agent_cwd=s["cwd"],
            name=s["name"],
            match="screen shows this session's messages",
        )
