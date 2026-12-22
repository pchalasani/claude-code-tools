"""Catch a Claude Code session record that names the wrong session.

Claude's ``sessions/<pid>.json`` can keep an old session id after a switch
inside the process (seen after a branch). Claude also puts the session's name
in the terminal title and keeps that current, so a title naming another
session means the record is stale. The title only finds the session; the
resume command still uses its id.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# Shown while a session has no name, so it says nothing about which one it is.
GENERIC = "Claude Code"
_GLYPH = re.compile(r"^[^\w\s]+\s+")  # a status mark before the name


def transcript_name(path: Path) -> tuple[str | None, bool]:
    """The name Claude shows for a session, and whether the user chose it.

    That is the transcript's last custom title, else the last title Claude
    made up.
    """
    custom = made_up = None
    try:
        with path.open("rb") as fh:
            for raw in fh:
                if b'"custom-title"' not in raw and b'"ai-title"' not in raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("type") == "custom-title":
                    custom = str(rec.get("customTitle") or "") or None
                elif rec.get("type") == "ai-title":
                    made_up = str(rec.get("aiTitle") or "") or None
    except OSError:
        return None, False
    return custom or made_up, bool(custom)


def _folder(home: Path, sid: str, cwd: str) -> Path:
    """The project folder holding the session's transcript."""
    found = next((home / "projects").glob(f"*/{sid}.jsonl"), None)
    if found:
        return found.parent
    return home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)


def _changed_since(path: Path, start: float) -> bool:
    try:
        return path.stat().st_mtime >= start
    except OSError:
        return False


def _reject(e: dict, shown: str, was: str, why: str) -> None:
    """Leave a pane to the user: its record and its title disagree."""
    e.update(
        session_id=None,
        error=f"the pane shows {shown!r} but Claude's record says {was!r}; {why}",
    )


def check_titles(entries: list[dict]) -> None:
    """Correct Claude entries whose title names another session.

    The session named by the title is looked for in the recorded session's
    project folder, among transcripts written since the process started. One
    match replaces the recorded id. When the user named the recorded session,
    the title shows another, and there is no single match, the entry becomes
    an error: resuming the recorded session could bring back the wrong one.
    A title Claude made up changes on its own, so if no session at all has
    the new one, the record stands.

    Args:
        entries: Pane entries; Claude ones with a ``title`` (set only when
            the running Claude process set it) are updated in place.
    """
    fixes: list[tuple[dict, str, str, str]] = []
    pids = {e["session_id"]: e["agent_pid"] for e in entries if e.get("session_id")}
    for e in entries:
        title = (e.get("title") or "").strip()
        if e.get("agent") != "claude" or not e.get("session_id") or not title:
            continue
        names = {title, _GLYPH.sub("", title)}
        if GENERIC in names or e.get("name") in names:
            continue
        sid = e["session_id"]
        folder = _folder(Path(e["agent_home"]), sid, e.get("agent_cwd") or "")
        recorded, chosen = transcript_name(folder / f"{sid}.jsonl")
        if recorded in names:
            e["name"] = recorded  # right session; only the record's name is old
            continue
        start = (e.get("agent_started") or 0) / 1000
        found = {
            p.stem: name
            for p in folder.glob("*.jsonl")
            if p.stem != sid
            and _changed_since(p, start)
            and (name := transcript_name(p)[0]) in names
        }
        if len(found) == 1:
            new, name = next(iter(found.items()))
            if pids.get(new) is None:
                fixes.append((e, new, name, recorded or sid))
                continue
            why = f"session {title!r} is in another pane"
        elif found:
            why = f"{len(found)} sessions are named {title!r}"
        elif chosen:
            why = f"no session here is named {title!r}"
        elif any(
            transcript_name(p)[0] in names
            for p in folder.glob("*.jsonl")
            if p.stem != sid
        ):
            why = f"an older session is named {title!r}"
        else:
            continue
        _reject(e, title, recorded or sid, why)
    claims = [new for _, new, _, _ in fixes]
    for e, new, name, was in fixes:
        if claims.count(new) > 1:
            _reject(e, name, was, "another pane shows it too")
        else:
            e.update(session_id=new, name=name, match="session name in pane title")
