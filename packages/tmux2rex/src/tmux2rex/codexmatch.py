"""Tell apart Codex panes that share a background server and a folder.

A Codex TUI attached to a shared app-server holds no rollout of its own, and
its hooks run in the server, so nothing on disk says which thread a pane
shows. The pane itself does: Codex sets the terminal title to
``<thread name> | <folder>``, and the screen shows the thread's messages.
``by_title`` reads the first; ``text_scores`` matches the second against
each candidate thread's messages in its rollout.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

TITLE_SEP = " | "
ELLIPSIS = ("...", "…")
MIN_LINE = 24  # shorter screen lines are too common to tell threads apart
MIN_SCORE = 3  # screen lines a thread must contain to be the pane's
TAIL_BYTES = 4_000_000  # of each rollout read: the recent part is on screen
# Only the bottom of a pane counts: older scrollback may be another thread
# the pane showed before.
SCREEN_LINES = 60
_MARKUP = re.compile(r"[*`#>│┃|]+")
_LEAD = re.compile(r"^[\s•›▸◦·\-–—]+")
_SPACE = re.compile(r"\s+")


def title_name(title: str | None) -> tuple[str, bool] | None:
    """The thread name in a Codex title, and whether it was cut short.

    Args:
        title: The pane's title, such as ``autocon-repo | farchat``.

    Returns:
        ``(name, truncated)``, or None if the title names no thread.
    """
    if not title or TITLE_SEP not in title:
        return None
    # The folder comes last and has no separator; a thread name may.
    name = title.rsplit(TITLE_SEP, 1)[0].strip()
    for mark in ELLIPSIS:
        if name.endswith(mark):
            name = name[: -len(mark)].rstrip()
            return (name, True) if name else None
    return (name, False) if name else None


def by_title(title: str | None, threads: list[dict]) -> list[dict]:
    """The threads whose name is the one in the pane's title.

    Args:
        title: The pane's title.
        threads: Candidate threads (``rollout_info`` records).

    Returns:
        The matching threads; more than one means the title cannot decide.
    """
    found = title_name(title)
    if found is None:
        return []
    name, cut = found
    return [
        t
        for t in threads
        if t.get("name")
        and (t["name"].startswith(name) if cut else t["name"] == name)
    ]


def title_allows(title: str | None, thread: dict) -> bool:
    """False if the title names a thread and ``thread`` has another name.

    A thread without a known name is not ruled out: the title may simply
    show the name Codex has not written to its index yet.
    """
    found = title_name(title)
    if found is None or not thread.get("name"):
        return True
    return bool(by_title(title, [thread]))


def norm(text: str) -> str:
    """Text as both the screen and a rollout show it: no markup, bullets,
    case or repeated spaces."""
    text = _MARKUP.sub(" ", _LEAD.sub("", text))
    return _SPACE.sub(" ", text).strip().lower()


def rollout_text(path: str | Path, limit: int = TAIL_BYTES) -> str:
    """The user and assistant messages of a rollout's last ``limit`` bytes,
    normalized and joined with spaces (lines wrap differently on screen)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            raw = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    parts = []
    for line in raw.splitlines():
        if '"message"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue  # the first line may start mid-record
        p = rec.get("payload") or {}
        if rec.get("type") != "response_item" or p.get("type") != "message":
            continue
        if p.get("role") not in ("user", "assistant"):
            continue
        for c in p.get("content") or []:
            if isinstance(c, dict) and isinstance(c.get("text"), str):
                parts.append(norm(c["text"]))
    return " ".join(parts)


def screen_lines(lines: list[str]) -> set[str]:
    """The pane lines long enough to tell threads apart, normalized."""
    return {x for x in map(norm, lines) if len(x) >= MIN_LINE}


def text_scores(lines: list[str], threads: list[dict]) -> dict[str, int]:
    """How many of the pane's screen lines each thread's messages contain.

    Args:
        lines: The pane's text; only its last ``SCREEN_LINES`` count.
        threads: Candidate threads, each with ``session_id`` and ``rollout``.

    Returns:
        Session id -> number of screen lines found in that thread.
    """
    want = screen_lines(lines[-SCREEN_LINES:])
    scores = {}
    for t in threads:
        text = rollout_text(t["rollout"]) if want and t.get("rollout") else ""
        scores[t["session_id"]] = sum(1 for x in want if x in text)
    return scores


def best_by_text(lines: list[str], threads: list[dict]) -> tuple[dict, int] | None:
    """The one thread the screen clearly shows, with its score.

    Clearly means at least ``MIN_SCORE`` lines and at least twice as many as
    any other thread, so two threads on the same work do not get mixed up.
    """
    scores = text_scores(lines, threads)
    ranked = sorted(threads, key=lambda t: scores[t["session_id"]], reverse=True)
    if not ranked:
        return None
    top = scores[ranked[0]["session_id"]]
    second = scores[ranked[1]["session_id"]] if len(ranked) > 1 else 0
    if top >= MIN_SCORE and top >= 2 * second:
        return ranked[0], top
    return None
